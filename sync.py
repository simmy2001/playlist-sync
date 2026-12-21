#!/usr/bin/env python3
"""playlist-sync: mirror Navidrome playlists into fnOS Music (trim.music).

Zero third-party dependencies (Python 3.10+ standard library only).

Source of truth is Navidrome. Playlists created by this tool are recorded in
<DATA_DIR>/state.json; a same-named playlist that this tool did not create is
never taken over -- the mirror is created as "<name> (navidrome)" instead.

fnOS Music API notes (unofficial, reverse-engineered by community projects
dtapps/fnmusic-sync and javycoder/fnos_music_ext; verify against your fnOS
version, endpoints are configurable via FNOS_API_BASE):
  POST /music/api/v1/user/password-login   {username,password,deviceId}
       + "authx" signature header -> data.token, sent back as
       Cookie: music-token=<token>
  GET  /music/api/v1/track/list?page=&size=
       -> data.list[] {guid,title,duration(ms),artists[{name}],
                       album{name},audioSpec{path,duration}}
  GET  /music/api/v1/playlist/list?page=&size=  -> data.list[] {guid,name}
  POST /music/api/v1/playlist/create       {name,coverId} -> data.guid
  GET  /music/api/v1/playlist/detail?guid= -> data.trackGUIDs / tracks / list
  POST /music/api/v1/playlist/add-track    {guid,trackGUIDs[]}
  POST /music/api/v1/playlist/remove-track {guid,trackGUIDs[]}
TODO(unverified on a real device): password-login authx constants and the
exact playlist/detail track field vary between fnOS Music versions; the
parser below accepts trackGUIDs/tracks/list/trackList, and authx constants
can be overridden with FNOS_AUTHX_SALT / FNOS_AUTHX_API_KEY. Alternatively
set FNOS_TOKEN (or FNOS_TOKEN_FILE) to a music-token copied from a logged
in browser session, which skips password login entirely.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

# Public constants from javycoder/fnos_music_ext (proxy/scan_auth.py).
# They identify the official web client, not any user. Override via env if
# a future fnOS Music version rotates them.
DEFAULT_AUTHX_SALT = "NDzZTVxnRKP8Z0jXg1VAMonaG8akvh"
DEFAULT_AUTHX_API_KEY = "zIGtkOHwiUEQ4j2lwuM5h7K4a3B3h3oT"
DEFAULT_COVER_ID = "playlist_1acb445b79d5476aa2c46a58c44d3aee"


def log(msg: str) -> None:
    print(f"[{datetime.now().astimezone().isoformat(timespec='seconds')}] {msg}",
          flush=True)


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def read_secret(file_env: str, plain_env: str = "") -> str:
    """Password from plain env (preferred, e.g. filled in the fnOS Compose
    UI); otherwise read the PASS_FILE file. Empty env falls back to file."""
    plain = env(plain_env) if plain_env else ""
    if plain:
        return plain
    path = env(file_env)
    if path and Path(path).is_file():
        return Path(path).read_text(encoding="utf-8").strip()
    return ""


def http_json(method: str, url: str, headers: dict | None = None,
              body: dict | None = None, timeout: int = 30) -> dict:
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        data = json.dumps(body, ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    safe_url = url.split("?", 1)[0]  # never log query (Subsonic token/salt)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {e.code} {method} {safe_url}: {raw[:300]}") from e
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"non-JSON response {method} {safe_url}: {raw[:300]}") from e


# ---------------------------------------------------------------- matching
def normalize(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    return re.sub(r"\s+", "", s)


def main_title(title: str) -> str:
    idx = min([i for i in (title.find(c) for c in "([（［【") if i > 0],
              default=-1)
    return title[:idx].strip() if idx > 0 else title


def path_tail(path: str, parts: int = 3) -> str:
    """Last `parts` path components, normalized; tolerates mount prefixes."""
    comps = [c for c in re.split(r"[/\\]+", path or "") if c]
    return "/".join(normalize(c) for c in comps[-parts:])


def normalize_loose(s: str) -> str:
    """NFKC + casefold, then drop punctuation/symbols/spaces entirely.

    Catches full/half-width, case, and punctuation-only differences
    (e.g. "La-La-La, Love Song!" vs "La La La Love Song").
    """
    s = unicodedata.normalize("NFKC", s or "").casefold()
    return "".join(c for c in s
                   if not unicodedata.category(c).startswith(("P", "S", "Z", "C")))


def filename_stem(path: str) -> str:
    """Basename without extension or leading disc/track number prefix.

    "群星/完美日剧/01-04 - Swallowtail Butterfly.m4a" -> loose
    "swallowtailbutterfly". Also strips "03 ", "1-04.", "[04] " style
    prefixes (repeatedly, for "01 - 04 - title" layouts).
    """
    base = re.split(r"[/\\]+", path or "")[-1]
    stem = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", base)
    for _ in range(3):
        stripped = re.sub(
            r"^\s*(?:\[\d{1,3}\]|\d{1,2}\s*[-_.]\s*\d{1,3}|\d{1,3})"
            r"\s*[-_.\s]\s*", "", stem)
        if stripped == stem:
            break
        stem = stripped
    return normalize_loose(stem)


def artist_variants(artist: str) -> set[str]:
    """Loose-normalized artist plus split parts (feat/合唱/&/,/、/x)."""
    parts = re.split(r"(?i)\b(?:feat\.?|ft\.?|featuring|with)\b|\s+x\s+|[&/,、×+]",
                     artist or "")
    out = {normalize_loose(artist)}
    out.update(normalize_loose(p) for p in parts)
    return {p for p in out if p}


def _artists_related(a: str, b: str) -> bool:
    """True if artist strings share a split part or one contains the other."""
    va, vb = artist_variants(a), artist_variants(b)
    if va & vb:
        return True
    return any(len(x) >= 2 and len(y) >= 2 and (x in y or y in x)
               for x in va for y in vb)


class FnIndex:
    """fnOS library index for multi-level matching.

    Levels, in order: path tail, artist+title, title+duration (original
    three), then loose-title+duration (punctuation-insensitive, artist
    ignored -- compilation albums tagged 群星/Various Artists on one side),
    filename-tail (basename minus disc/track prefix), and
    artist-contains+loose-title (feat/合唱 splits). The added levels never
    guess: multiple distinct candidates, or a known duration differing by
    more than 2s, means no match; ambiguity is reported to the caller.
    """

    def __init__(self, tracks: list[dict]):
        self.by_path: dict[str, str] = {}
        self.by_artist_title: dict[str, str] = {}
        self.by_title_duration: dict[str, list[tuple[int, str]]] = {}
        self.by_loose_title: dict[str, list[tuple[int, str]]] = {}
        self.by_filename: dict[str, list[tuple[int, str]]] = {}
        self.by_loose_title_artist: dict[str, list[tuple[str, int, str]]] = {}
        for t in tracks:
            guid = t.get("guid") or ""
            if not guid:
                continue
            path = ((t.get("audioSpec") or {}).get("path") or "")
            if path:
                for n in (3, 2, 1):
                    self.by_path.setdefault(f"{n}:{path_tail(path, n)}", guid)
            artist = ""
            if t.get("artists"):
                artist = (t["artists"][0] or {}).get("name") or ""
            title = t.get("title") or ""
            if artist and title:
                self.by_artist_title.setdefault(
                    f"{normalize(artist)}|{normalize(title)}", guid)
                self.by_artist_title.setdefault(
                    f"{normalize(artist)}|{normalize(main_title(title))}", guid)
            dur_s = int((t.get("duration") or 0) / 1000)  # fnOS: milliseconds
            if title:
                self.by_title_duration.setdefault(normalize(title), []).append(
                    (dur_s, guid))
                self.by_title_duration.setdefault(
                    normalize(main_title(title)), []).append((dur_s, guid))
                for key in {normalize_loose(title),
                            normalize_loose(main_title(title))}:
                    if key and (dur_s, guid) not in self.by_loose_title.get(key, []):
                        self.by_loose_title.setdefault(key, []).append((dur_s, guid))
                    if key and artist:
                        cand = (artist, dur_s, guid)
                        if cand not in self.by_loose_title_artist.get(key, []):
                            self.by_loose_title_artist.setdefault(key, []).append(cand)
            if path:
                stem = filename_stem(path)
                if stem and (dur_s, guid) not in self.by_filename.get(stem, []):
                    self.by_filename.setdefault(stem, []).append((dur_s, guid))

    @staticmethod
    def _unique(cands: list[tuple[int, str]], dur: int,
                level: str) -> tuple[str, str] | None:
        """Resolve added-level candidates: duration guard + no guessing.

        Returns (guid, level), ('', 'ambiguous:<level>:<n>') when several
        distinct tracks qualify, or None when none qualify.
        """
        ok = {guid for fn_dur, guid in cands
              if not dur or not fn_dur or abs(fn_dur - dur) <= 2}
        if len(ok) == 1:
            return ok.pop(), level
        if len(ok) > 1:
            return "", f"ambiguous:{level}:{len(ok)}"
        return None

    def match(self, entry: dict) -> tuple[str, str]:
        """Return (fn_guid, level), ('', 'ambiguous:...'), or ('', '')."""
        path = entry.get("path") or ""
        if path:
            for n in (3, 2, 1):
                guid = self.by_path.get(f"{n}:{path_tail(path, n)}")
                if guid:
                    return guid, f"path{n}"
        artist, title = entry.get("artist") or "", entry.get("title") or ""
        if artist and title:
            for t in (title, main_title(title)):
                guid = self.by_artist_title.get(
                    f"{normalize(artist)}|{normalize(t)}")
                if guid:
                    return guid, "artist+title"
        dur = int(entry.get("duration") or 0)  # Subsonic: seconds
        if title and dur:
            for t in (title, main_title(title)):
                for fn_dur, guid in self.by_title_duration.get(normalize(t), []):
                    if abs(fn_dur - dur) <= 2:
                        return guid, "title+duration"
        # Added levels: an ambiguous level does not guess, but a later,
        # more specific level may still resolve it uniquely.
        ambiguous = ""
        # Loose title + duration, artist ignored (compilations).
        if title and dur:
            cands: list[tuple[int, str]] = []
            for t in {normalize_loose(title), normalize_loose(main_title(title))}:
                cands.extend(self.by_loose_title.get(t, []))
            hit = self._unique(cands, dur, "loose-title+duration")
            if hit and hit[0]:
                return hit
            ambiguous = ambiguous or (hit[1] if hit else "")
        # Filename tail (basename minus disc/track prefix).
        if path:
            stem = filename_stem(path)
            if stem:
                hit = self._unique(self.by_filename.get(stem, []), dur,
                                   "filename-tail")
                if hit and hit[0]:
                    return hit
                ambiguous = ambiguous or (hit[1] if hit else "")
        # Loose title + artist containment / feat split.
        if artist and title:
            cands = []
            for t in {normalize_loose(title), normalize_loose(main_title(title))}:
                cands.extend(
                    (fn_dur, guid)
                    for fn_artist, fn_dur, guid
                    in self.by_loose_title_artist.get(t, [])
                    if _artists_related(artist, fn_artist))
            hit = self._unique(cands, dur, "artist-contains+title")
            if hit and hit[0]:
                return hit
            ambiguous = ambiguous or (hit[1] if hit else "")
        return "", ambiguous


def _path_comps(path: str) -> list[str]:
    return [c for c in re.split(r"[/\\]+", path or "") if c]


def _ext_of(path: str) -> str:
    m = re.search(r"\.([A-Za-z0-9]{2,5})$", path or "")
    return m.group(1).lower() if m else "(none)"


def diagnose_unmatched(fn_tracks: list[dict],
                       entries: list[dict]) -> list[str]:
    """Explain unmatched entries: not indexed in fnOS vs path-form mismatch.

    Both libraries share the same files, so for each unmatched Navidrome
    entry we check whether fnOS knows *anything* from the same album
    folder, or a file with the same basename. Album folder absent from
    the fnOS index means those files were never indexed (scan problem;
    no matching algorithm can fix a missing target). Folder present but
    the track itself unmatched points at path/tag form differences --
    compare the printed fnOS path samples with the Navidrome paths.
    """
    fn_paths = [((t.get("audioSpec") or {}).get("path") or "")
                for t in fn_tracks]
    fn_paths = [p for p in fn_paths if p]
    fn_dirs: dict[str, int] = {}
    fn_basenames: set[str] = set()
    fn_exts: dict[str, int] = {}
    for p in fn_paths:
        comps = _path_comps(p)
        if len(comps) >= 2:
            key = normalize_loose(comps[-2])
            fn_dirs[key] = fn_dirs.get(key, 0) + 1
        if comps:
            fn_basenames.add(normalize_loose(comps[-1]))
        fn_exts[_ext_of(p)] = fn_exts.get(_ext_of(p), 0) + 1
    un_exts: dict[str, int] = {}
    for e in entries:
        un_exts[_ext_of(e.get("path") or "")] = \
            un_exts.get(_ext_of(e.get("path") or ""), 0) + 1
    lines = [f"diag: fnOS path samples: {fn_paths[:5]}",
             f"diag: extensions fnOS={dict(sorted(fn_exts.items()))} "
             f"unmatched={dict(sorted(un_exts.items()))}"]
    dir_present = 0
    for e in entries:
        comps = _path_comps(e.get("path") or "")
        album_dir = comps[-2] if len(comps) >= 2 else ""
        same_dir = fn_dirs.get(normalize_loose(album_dir), 0) if album_dir else 0
        same_base = bool(comps) and \
            normalize_loose(comps[-1]) in fn_basenames
        dir_present += 1 if same_dir else 0
        lines.append(
            f"diag unmatched: path={e.get('path','')!r} "
            f"fn_tracks_in_same_album_dir={same_dir} "
            f"fn_has_same_basename={same_base}")
    lines.append(
        f"diag summary: {dir_present}/{len(entries)} unmatched entries "
        "have their album folder in the fnOS index; folders absent = "
        "files not indexed (rescan / library scope), folders present = "
        "path or tag form mismatch (compare path samples above). "
        "Set DIAGNOSE_UNMATCHED=0 to silence.")
    return lines


# ---------------------------------------------------------------- Navidrome
class Navidrome:
    def __init__(self, base: str, user: str, password: str):
        self.base = base.rstrip("/")
        self.user = user
        self.password = password

    def _get(self, endpoint: str, **params) -> dict:
        salt = uuid.uuid4().hex[:12]
        token = hashlib.md5((self.password + salt).encode()).hexdigest()
        q = {"u": self.user, "t": token, "s": salt, "v": "1.16.1",
             "c": "playlist-sync", "f": "json", **params}
        url = f"{self.base}/rest/{endpoint}.view?" + urllib.parse.urlencode(q)
        resp = http_json("GET", url)
        sub = resp.get("subsonic-response") or {}
        if sub.get("status") != "ok":
            err = (sub.get("error") or {}).get("message", "unknown error")
            raise RuntimeError(f"Navidrome {endpoint}: {err}")
        return sub

    def playlists(self) -> list[dict]:
        sub = self._get("getPlaylists")
        return ((sub.get("playlists") or {}).get("playlist") or [])

    def playlist_entries(self, playlist_id: str) -> list[dict]:
        sub = self._get("getPlaylist", id=playlist_id)
        return ((sub.get("playlist") or {}).get("entry") or [])


# ---------------------------------------------------------------- fnOS Music
class FnMusic:
    def __init__(self, base: str, api_base: str = "/music/api/v1"):
        self.base = base.rstrip("/")
        self.api = api_base.rstrip("/")
        self.token = ""

    def _authx(self, path: str, body_str: str) -> str:
        nonce = str(random.randint(100000, 999999))
        ts = str(int(time.time() * 1000))
        body_hash = hashlib.md5(body_str.encode()).hexdigest()
        raw = "_".join([env("FNOS_AUTHX_SALT", DEFAULT_AUTHX_SALT), path,
                        nonce, ts, body_hash,
                        env("FNOS_AUTHX_API_KEY", DEFAULT_AUTHX_API_KEY)])
        sign = hashlib.md5(raw.encode()).hexdigest()
        return f"nonce={nonce}&timestamp={ts}&sign={sign}"

    def login(self, user: str, password: str) -> None:
        token = env("FNOS_TOKEN")
        if token:
            self.token = token
            log("fnOS: using music-token from FNOS_TOKEN")
            return
        token_file = env("FNOS_TOKEN_FILE")
        if token_file and Path(token_file).is_file():
            self.token = Path(token_file).read_text(encoding="utf-8").strip()
            if self.token:
                log("fnOS: using music-token from FNOS_TOKEN_FILE")
                return
        path = f"{self.api}/user/password-login"
        # trim.music expects the SHA-256 hex of the password, not plaintext
        # (verified by community projects qingjian-music / MusicCopilot);
        # plaintext is rejected with code 120001. Fixed deviceId so repeat
        # logins overwrite the same session instead of piling up devices.
        device_id = env("FNOS_DEVICE_ID") or hashlib.sha256(
            f"playlist-sync:{user}".encode()).hexdigest()[:32]
        body = {"username": user,
                "password": hashlib.sha256(password.encode()).hexdigest(),
                "deviceId": device_id}
        body_str = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        resp = http_json("POST", self.base + path,
                         headers={"authx": self._authx(path, body_str)},
                         body=body)
        if resp.get("code") != 0:
            raise RuntimeError(
                f"fnOS login rejected: code={resp.get('code')} "
                f"msg={resp.get('msg')} -- check FNOS_USER/FNOS_PASS "
                "(fnOS account, not Navidrome), or set FNOS_TOKEN to a "
                "music-token copied from a logged-in browser session")
        data = resp.get("data") or {}
        # Field is userToken on current trim.music; token kept as fallback.
        self.token = (data.get("userToken") or data.get("token")
                      or (data.get("user") or {}).get("token") or "")
        if not self.token:
            raise RuntimeError("fnOS login: no token in response "
                               "(TODO: check field name for this fnOS version)")
        log("fnOS: password login ok")

    def _headers(self) -> dict:
        return {"Cookie": f"music-token={self.token}"}

    def _get(self, path: str) -> dict:
        resp = http_json("GET", self.base + path, headers=self._headers())
        if resp.get("code") != 0:
            raise RuntimeError(f"fnOS GET {path}: code={resp.get('code')} "
                               f"msg={resp.get('msg')}")
        return resp.get("data") or {}

    def _post(self, path: str, body: dict) -> dict:
        resp = http_json("POST", self.base + path, headers=self._headers(),
                         body=body)
        if resp.get("code") != 0:
            raise RuntimeError(f"fnOS POST {path}: code={resp.get('code')} "
                               f"msg={resp.get('msg')}")
        return resp.get("data") or {}

    def all_tracks(self, page_size: int = 200) -> list[dict]:
        tracks, page = [], 1
        while True:
            data = self._get(f"{self.api}/track/list?page={page}&size={page_size}")
            batch = data.get("list") or []
            tracks.extend(batch)
            if len(batch) < page_size:
                return tracks
            page += 1

    def playlists(self) -> list[dict]:
        data = self._get(f"{self.api}/playlist/list?page=1&size=200")
        return data.get("list") or []

    def create_playlist(self, name: str) -> str:
        data = self._post(f"{self.api}/playlist/create",
                          {"name": name,
                           "coverId": env("FNOS_COVER_ID", DEFAULT_COVER_ID)})
        guid = data.get("guid") or ""
        if not guid:
            raise RuntimeError(f"fnOS create playlist {name!r}: no guid returned")
        return guid

    def playlist_track_guids(self, guid: str) -> list[str]:
        # Real track list endpoint (qingjian-music measured):
        # GET /track/playlist-detail/list?playlistGUID=&page=&size=
        # /playlist/detail is metadata only on current trim.music.
        guids: list[str] = []
        page, size = 1, 200
        while True:
            data = self._get(
                f"{self.api}/track/playlist-detail/list?playlistGUID="
                + urllib.parse.quote(guid) + f"&page={page}&size={size}")
            batch = data.get("list") or []
            guids.extend((i.get("guid") or "") for i in batch
                         if isinstance(i, dict))
            if len(batch) < size:
                break
            page += 1
        guids = [g for g in guids if g]
        if guids:
            return guids
        data = self._get(f"{self.api}/playlist/detail?guid="
                         + urllib.parse.quote(guid))
        guids = [g for g in (data.get("trackGUIDs") or []) if g]
        if guids:
            return guids
        for key in ("tracks", "list", "trackList"):
            items = data.get(key) or []
            guids = [(i.get("guid") or "") for i in items if isinstance(i, dict)]
            guids = [g for g in guids if g]
            if guids:
                return guids
        return []

    def add_tracks(self, guid: str, track_guids: list[str]) -> None:
        for i in range(0, len(track_guids), 50):
            self._post(f"{self.api}/playlist/add-track",
                       {"guid": guid, "trackGUIDs": track_guids[i:i + 50]})

    def remove_tracks(self, guid: str, track_guids: list[str]) -> None:
        for i in range(0, len(track_guids), 50):
            self._post(f"{self.api}/playlist/remove-track",
                       {"guid": guid, "trackGUIDs": track_guids[i:i + 50]})


# ---------------------------------------------------------------- sync core
def owned_for_account(state: dict, user: str,
                      current_guids: set[str]) -> dict[str, str]:
    """Mirror registry isolated per fnOS account.

    Legacy state (pre-account-isolation) has a flat "playlists" dict with
    no owner recorded. Adopt it for the current account only if every
    recorded guid is visible to that account; otherwise park it under
    "_unknown" so an account switch (e.g. admin -> s1m) rebuilds mirrors
    instead of writing to another account's playlist guids.
    """
    accounts = state.setdefault("accounts", {})
    legacy = state.pop("playlists", None)
    if legacy:
        owner = state.get("fnos_user") or ""
        if not owner and set(legacy.values()) <= current_guids:
            owner = user
        accounts.setdefault(owner or "_unknown", {}).update(legacy)
    state["fnos_user"] = user
    return accounts.setdefault(user, {})


def save_state(state_path: Path, state: dict, user: str,
               owned: dict[str, str]) -> None:
    state.setdefault("accounts", {})[user] = owned
    state["fnos_user"] = user
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2),
                          encoding="utf-8")

def sync_once(dry_run: bool) -> int:
    data_dir = Path(env("DATA_DIR", "/data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    state_path = data_dir / "state.json"
    state = {}
    if state_path.exists():
        state = json.loads(state_path.read_text(encoding="utf-8"))
    fnos_user = env("FNOS_USER")
    log(f"mode: {'DRY_RUN=1 (report only, NO writes to fnOS)' if dry_run else 'DRY_RUN=0 (writing to fnOS)'}"
        f" fnos_user={fnos_user!r}")
    nav = Navidrome(env("NAVIDROME_URL"), env("NAVIDROME_USER"),
                    read_secret("NAVIDROME_PASS_FILE", "NAVIDROME_PASS"))
    fn = FnMusic(env("FNOS_URL"), env("FNOS_API_BASE", "/music/api/v1"))
    fn.login(fnos_user, read_secret("FNOS_PASS_FILE", "FNOS_PASS"))

    wanted = [p.strip() for p in env("PLAYLISTS").split(",") if p.strip()]
    nav_playlists = nav.playlists()
    if wanted:
        nav_playlists = [p for p in nav_playlists if p.get("name") in wanted]
    log(f"Navidrome playlists to sync: {len(nav_playlists)}")

    tracks = fn.all_tracks()
    log(f"fnOS library tracks indexed: {len(tracks)}")
    if nav_playlists and not tracks:
        raise RuntimeError("fnOS library returned 0 tracks; aborting before "
                           "any write (library not scanned / wrong account?)")
    index = FnIndex(tracks)
    fn_playlists = fn.playlists()
    fn_by_name = {p.get("name"): p.get("guid") for p in fn_playlists}
    log(f"fnOS playlists visible to {fnos_user!r}: {len(fn_playlists)}"
        f" {sorted(n for n in fn_by_name if n)}")
    owned = owned_for_account(state, fnos_user,
                              {g for g in fn_by_name.values() if g})
    suffix = env("NAME_SUFFIX", " (navidrome)")
    mirror_order = env("MIRROR_ORDER", "0") == "1"
    unmatched: list[str] = []
    unmatched_entries: list[dict] = []

    for pl in nav_playlists:
        name = pl.get("name") or ""
        entries = nav.playlist_entries(pl.get("id") or "")
        matched: list[str] = []
        levels: dict[str, int] = {}
        unmatched_pl: list[str] = []
        for e in entries:
            guid, level = index.match(e)
            if guid:
                if guid not in matched:
                    matched.append(guid)
                levels[level] = levels.get(level, 0) + 1
            else:
                line = (f"{name}\t{e.get('artist','')} - {e.get('title','')}"
                        f"\t{e.get('path','')}")
                if level.startswith("ambiguous"):
                    line += f"\t{level}"
                unmatched.append(line)
                unmatched_pl.append(line)
                unmatched_entries.append(e)
        log(f"[{name}] entries={len(entries)} matched={len(matched)} "
            f"levels={levels} unmatched={len(unmatched_pl)}")
        for line in unmatched_pl:
            log(f"[{name}] unmatched: {line.split(chr(9), 1)[1]}")
        if dry_run:
            log(f"[{name}] dry-run: skipping writes")
            continue
        if entries and not matched:
            # Safety guard: a scan/account glitch must not wipe the mirror.
            log(f"[{name}] WARN: 0 matched, skipping writes for this playlist")
            continue

        guid = owned.get(name)
        if guid and guid not in fn_by_name.values():
            guid = None  # mirror was deleted on fnOS side; recreate below
        if not guid:
            target_name = name if name not in fn_by_name else name + suffix
            if target_name in fn_by_name and target_name != name:
                guid = fn_by_name[target_name]
            else:
                guid = fn.create_playlist(target_name)
                log(f"[{name}] created fnOS playlist {target_name!r}")
            owned[name] = guid
            fn_by_name[target_name] = guid
            # Checkpoint immediately: a crash after create must not leave an
            # unrecorded mirror that the next run duplicates with a suffix.
            save_state(state_path, state, fnos_user, owned)

        existing = fn.playlist_track_guids(guid)
        if mirror_order and existing != matched:
            if existing:
                fn.remove_tracks(guid, existing)
            if matched:
                fn.add_tracks(guid, matched)
            log(f"[{name}] order mirror: rewrote {len(matched)} tracks")
        else:
            extra = [g for g in existing if g not in matched]
            missing = [g for g in matched if g not in existing]
            if extra:
                fn.remove_tracks(guid, extra)
            if missing:
                fn.add_tracks(guid, missing)
            log(f"[{name}] added={len(missing)} removed={len(extra)}")
        after = fn.playlist_track_guids(guid)
        log(f"[{name}] verify: fnOS playlist now has {len(after)} tracks"
            f" (expected {len(matched)})")
        if len(after) != len(matched):
            log(f"[{name}] WARN: verify mismatch -- writes may not have"
                " landed; check account/permissions")

    if not dry_run:
        save_state(state_path, state, fnos_user, owned)
    unmatched_path = data_dir / "unmatched.txt"
    unmatched_path.write_text("\n".join(unmatched) + ("\n" if unmatched else ""),
                              encoding="utf-8")
    log(f"unmatched total: {len(unmatched)} (list: {unmatched_path})")
    if unmatched_entries and env("DIAGNOSE_UNMATCHED", "1") == "1":
        for line in diagnose_unmatched(tracks, unmatched_entries):
            log(line)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true",
                    help="report matching only, write nothing to fnOS")
    ap.add_argument("--once", action="store_true",
                    help="run one sync and exit (ignore INTERVAL)")
    args = ap.parse_args()
    dry_run = args.dry_run or env("DRY_RUN", "0") == "1"
    interval = int(env("INTERVAL", "0") or 0)
    while True:
        try:
            sync_once(dry_run)
        except Exception as e:  # keep the container alive across transient errors
            log(f"ERROR: {e}")
            if args.once or interval <= 0:
                return 1
        if args.once or interval <= 0:
            return 0
        log(f"sleeping {interval}s")
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
