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
    parts = re.split(r"(?i)\b(?:feat\.?|ft\.?|featuring|with)\b|\s+x\s+|[&/,、×+;；]",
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
        self.by_tradsimp_title: dict[str, list[tuple[str, int, str]]] = {}
        for t in tracks:
            guid = t.get("guid") or ""
            if not guid:
                continue
            path = ((t.get("audioSpec") or {}).get("path") or "")
            if path:
                for n in (3, 2, 1):
                    self.by_path.setdefault(f"{n}:{path_tail(path, n)}", guid)
            artist = ""
            artist_all = ""
            if t.get("artists"):
                artist = (t["artists"][0] or {}).get("name") or ""
                artist_all = ";".join((a or {}).get("name") or ""
                                       for a in t["artists"])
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
                        cand = (artist_all, dur_s, guid)
                        if cand not in self.by_loose_title_artist.get(key, []):
                            self.by_loose_title_artist.setdefault(key, []).append(cand)
                for key in repair_title_keys(title) | repair_title_keys(main_title(title)):
                    cand = (artist_all, dur_s, guid)
                    if cand not in self.by_tradsimp_title.get(key, []):
                        self.by_tradsimp_title.setdefault(key, []).append(cand)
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
        # Trad/simp + 的-drop + trailing-s title keys + duration.
        # Artist-related candidates win (first of multi-artist counts);
        # if none related (compilation 群星 vs singer), unique overall
        # candidate still matches. Multiple = ambiguous, never guess.
        if title and dur:
            seen: dict[str, tuple[str, int]] = {}
            for t in (title, main_title(title)):
                for key in repair_title_keys(t):
                    for fn_artist, fn_dur, guid in self.by_tradsimp_title.get(key, []):
                        seen[guid] = (fn_artist, fn_dur)
            if seen:
                related = [(d, g) for g, (a, d) in seen.items()
                           if artist and _artists_related(
                               to_simplified(artist), to_simplified(a))]
                pool = related or [(d, g) for g, (a, d) in seen.items()]
                hit = self._unique(pool, dur, "tradsimp-title+duration")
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


# ------------------------------------------------- playlist entry repair
# Library reorganised by a tag tool (music-tag-web): files moved/renamed,
# Navidrome scanned the new location as a NEW track, but playlists still
# point at the old (missing-file) entry. fnOS indexes the new title, so
# those entries never match. Repair swaps a playlist entry for the unique
# library track with the same song under its new title form.
#
# Traditional -> simplified for the characters common in song titles /
# artist names. Deliberately a small built-in table (no dependency); it
# only needs to make the two title forms compare equal, not to convert
# text correctly in general.
_TRAD_SIMP = {p[0]: p[1] for p in (
    "劍剑 嗎吗 當当 灑洒 妳你 麼么 難难 以以 抗抗 拒拒 顏颜 愛爱 戀恋 夢梦 這这 裡里 們们 個个 為为 麼么 時时 還还 過过 進进 遠远 運运 邊边 達达 選选 適适 "
    "遺遗 鄰邻 釋释 鑑鉴 針针 釘钉 錢钱 鐵铁 銀银 銅铜 銘铭 鋒锋 錄录 鏡镜 鐘钟 長长 門门 開开 關关 閉闭 間间 聞闻 閱阅 閣阁 "
    "闊阔 闖闯 劉刘 華华 張张 傑杰 倫伦 鄧邓 麗丽 君君 鳳凤 飛飞 龍龙 馬马 鳥鸟 魚鱼 風风 雲云 電电 閃闪 霧雾 靈灵 靜静 樂乐 "
    "歡欢 悲悲 傷伤 淚泪 痛痛 離离 別别 相相 思思 念念 忘忘 記记 憶忆 懷怀 舊旧 新新 歲岁 年年 語语 國国 際际 萬万 億亿 雙双 "
    "對对 錯错 誰谁 說说 話话 詩诗 歌歌 聲声 聽听 見见 觀观 視视 覺觉 觸触 響响 應应 該该 讓让 給给 帶带 來来 去去 回回 歸归 "
    "退退 翔翔 舞舞 跳跳 躍跃 奔奔 跑跑 走走 路路 橋桥 樓楼 臺台 灣湾 島岛 海海 洋洋 湖湖 河河 江江 山山 川川 林林 森森 葉叶 "
    "花花 草草 蘭兰 菊菊 梅梅 竹竹 松松 柏柏 櫻樱 桃桃 李李 杏杏 梨梨 蘋苹 果果 紅红 綠绿 藍蓝 黃黄 白白 黑黑 紫紫 粉粉 金金 "
    "玉玉 珍珍 珠珠 寶宝 貝贝 財财 富富 貴贵 賤贱 貧贫 窮穷 榮荣 辱辱 興兴 衰衰 盛盛 敗败 勝胜 負负 輸输 贏赢 戰战 爭争 和和 "
    "平平 安安 寧宁 穩稳 亂乱 動动 搖摇 擺摆 飄飘 揚扬 塵尘 土土 沙沙 石石 岩岩 峰峰 嶺岭 谷谷 洞洞 泉泉 瀑瀑 布布 溪溪 流流 "
    "浪浪 潮潮 汐汐 港港 岸岸 限限 無无 盡尽 頭头 尾尾 始始 終终 初初 末末 前前 後后 左左 右右 上上 下下 內内 外外 中中 旁旁 "
    "側侧 面面 背背 心心 魂魂 魄魄 幻幻 影影 像像 畫画 圖图 書书 寫写 讀读 講讲 論论 談谈 議议 謀谋 謝谢 請请 許许 諾诺 誓誓 "
    "願愿 望望 希希 盼盼 等等 待待 守守 護护 衛卫 保保 障障 險险 危危 易易 簡简 單单 複复 雜杂 純纯 淨净 潔洁 污污 濁浊 清清 "
    "涼凉 熱热 暖暖 冷冷 寒寒 暑暑 濕湿 乾干 燥燥 潤润 澤泽 光光 輝辉 煌煌 燦灿 爛烂 明明 亮亮 暗暗 陰阴 晴晴 雨雨 雪雪 霜霜 "
    "露露 霾霾 雷雷 氣气 壓压 溫温 度度 測测 量量 計计 算算 數数 學学 習习 練练 慣惯 常常 經经 歷历 史史 傳传 統统 續续 斷断 "
    "連连 結结 繫系 綁绑 束束 縛缚 解解 放放 自自 由由 獨独 立立 專专 業业 職职 務务 勞劳 工工 作作 產产 商商 貿贸 濟济 政政 "
    "府府 官官 員员 民民 眾众 群群 團团 體体 組组 織织 機机 構构 位位 部部 局局 處处 所所 院院 校校 園园 區区 域域 境境 界界 "
    "線线 條条 款款 規规 則则 法法 律律 制制 策策 方方 案案 劃划 略略 術术 技技 藝艺 文文 化化 教教 育育 科科 研研 究究 發发 "
    "創创 設设 製制 造造 生生 銷销 售售 購购 買买 賣卖 價价 值值 費费 用用 成成 本本 利利 損损 失失 盈盈 虧亏 賺赚 賠赔 債债 "
    "貸贷 儲储 蓄蓄 存存 取取 匯汇 兌兑 率率 幣币 種种 類类 型型 式式 樣样 品品 質质 檢检 驗验 試试 實实 證证 確确 認认 識识 "
    "分分 納纳 總总 報报 告告 演演 介介 紹绍 推推 薦荐 擇择 決决 定定 判判 評评 估估 意意 義义 目目 的的 標标 準准 原原 理理 "
    "踐践 訓训 啟启 示示 感感 想想 象象 徵征 兆兆 預预 警警 提提 醒醒 注注 事事 項项 點点 鍵键 重重 要要 緊紧 急急 迫迫 切切 "
    "必必 須须 需需 喜喜 慕慕 親亲 密密 疏疏 漠漠 情情 冰冰 爽爽 快快 幸幸 福福 美美 滿满 圓圆 缺缺 陷陷 憾憾 悔悔 愧愧 疚疚 "
    "羞羞 恥耻 譽誉 驕骄 傲傲 謙谦 虛虚 誠诚 信信 任任 忠忠 孝孝 順顺 仁仁 禮礼 智智 勇勇 敢敢 堅坚 強强 毅毅 力力 耐耐 恆恒 "
    "追追 求求 奮奋 鬥斗 努努 拚拚 搏搏 功功 挫挫 折折 困困 挑挑 會会 遇遇 命命 緣缘 禍祸 吉吉 凶凶 祥祥 瑞瑞 慶庆 賀贺 節节 "
    "日日 假假 期期 休休 息息 旅旅 遊游 娛娱 戲戏 玩玩 耍耍 笑笑 哭哭 泣泣 水水 汗汗 血血 肉肉 骨骨 皮皮 膚肤 髮发 毛毛 眼眼 "
    "睛睛 眉眉 鼻鼻 子子 嘴嘴 巴巴 牙牙 齒齿 舌舌 喉喉 嚨咙 脖脖 肩肩 膀膀 手手 臂臂 指指 甲甲 腿腿 腳脚 趾趾 臟脏 肝肝 肺肺 "
    "腎肾 胃胃 腸肠 腦脑 神神 管管 肌肌 骼骼 韌韧 軟软 髓髓 液液 細细 胞胞 器器 系系 能能 效效 反反 刺刺 激激 知知 維维 言言 "
    "字字 符符 號号 句句 段段 落落 篇篇 章章 頁页 行行 列列 表表 格格 形形 狀状 色色 音音 曲曲 旋旋 奏奏 伴伴 唱唱 蹈蹈 劇剧 "
    "紙纸 誌志 籍籍 獻献 資资 料料 檔档 筆笔 件件 郵邮 包包 裹裹 遞递 物物 交交 通通 車车 輛辆 船船 舶舶 火火 地地 公公 出出 "
    "租租 摩摩 托托 駕驾 駛驶 乘乘 客客 貨货 票票 照照 簽签 身身 份份 執执 可可 合合 同同 協协 約约 例例 辦办 範范 程程 步步 "
    "驟骤 環环 階阶 益益 特特 優优 勢势 劣劣 威威 脅胁 問问 題题 礙碍 瓶瓶 頸颈 突突 破破 改改 革革 變变 展展 升升 增增 擴扩 "
    "大大 縮缩 小小 減减 少少 加加 高高 降降 低低 持持 波波 起起 伏伏 漲涨 跌跌 "
).split()}


def to_simplified(s: str) -> str:
    return "".join(_TRAD_SIMP.get(c, c) for c in (s or ""))


def repair_title_keys(title: str) -> set[str]:
    """Title comparison keys tolerating trad/simp, 的-drop, trailing -s.

    "難以抗拒你的容顏" and "难以抗拒你容颜" share a key; so do
    "Cayman Island" / "Cayman Islands".
    """
    base = normalize_loose(to_simplified(title))
    keys = {base, base.replace("的", "")}
    for k in list(keys):
        if k.endswith("s") and len(k) > 3:
            keys.add(k[:-1])
    return {k for k in keys if k}


def _repair_candidates(entry: dict, library: list[dict]) -> list[dict]:
    keys = repair_title_keys(entry.get("title") or "")
    if not keys:
        return []
    dur = int(entry.get("duration") or 0)
    out = []
    for cand in library:
        if cand.get("id") == entry.get("id"):
            continue
        if not (keys & repair_title_keys(cand.get("title") or "")):
            continue
        if not _artists_related(to_simplified(entry.get("artist") or ""),
                                to_simplified(cand.get("artist") or "")):
            continue
        cand_dur = int(cand.get("duration") or 0)
        if dur and cand_dur and abs(cand_dur - dur) > 2:
            continue
        out.append(cand)
    return out


def plan_playlist_repair(entries: list[dict],
                         library: list[dict]) -> tuple[list[str], list[str]]:
    """Return (new song id list in original order, report lines).

    Only entries with exactly one candidate are swapped, in place, so
    order and duplicates are preserved. Ambiguous / no-candidate entries
    stay as they are and are only reported.
    """
    new_ids: list[str] = []
    reports: list[str] = []
    library_ids = {s.get("id") for s in library}
    for pos, e in enumerate(entries):
        cands = _repair_candidates(e, library)
        label = f"{e.get('artist','')} - {e.get('title','')}"
        if len(cands) == 1:
            c = cands[0]
            new_ids.append(c.get("id") or "")
            reports.append(
                f"repair[{pos}] {label!r} -> "
                f"{c.get('artist','')} - {c.get('title','')!r} "
                f"({c.get('path','')})")
        elif len(cands) > 1:
            new_ids.append(e.get("id") or "")
            reports.append(
                f"repair[{pos}] ambiguous:{len(cands)} {label!r} "
                f"candidates={[c.get('title','') for c in cands]}")
        elif e.get("id") in library_ids:
            # Healthy entry, no duplicate version: nothing to repair.
            new_ids.append(e.get("id") or "")
            reports.append(f"repair[{pos}] ok {label!r}")
        else:
            new_ids.append(e.get("id") or "")
            reports.append(f"repair[{pos}] none {label!r}")
    return new_ids, reports


def repair_playlists(nav: "Navidrome", mode: str) -> None:
    """mode: 'dry' report only, '1' execute. Runs before normal sync."""
    library = nav.all_songs()
    log(f"repair: Navidrome library songs indexed: {len(library)}")
    if not library:
        log("repair: WARN library empty, skipping (scan/account problem?)")
        return
    total_swap = total_amb = total_none = 0
    for pl in nav.playlists():
        name = pl.get("name") or ""
        if pl.get("readonly"):
            log(f"repair [{name}] readonly (smart playlist?), skipping")
            continue
        entries = nav.playlist_entries(pl.get("id") or "")
        new_ids, reports = plan_playlist_repair(entries, library)
        swaps = sum(1 for r in reports if " -> " in r)
        amb = sum(1 for r in reports if " ambiguous:" in r)
        none = sum(1 for r in reports if " none " in r)
        total_swap += swaps
        total_amb += amb
        total_none += none
        log(f"repair [{name}] entries={len(entries)} swap={swaps} "
            f"ambiguous={amb} none={none} ok={len(entries)-swaps-amb-none}")
        for r in reports:
            if " ok " not in r:  # only actionable lines, keep log short
                log(f"repair [{name}] {r}")
        if mode != "1" or not swaps:
            continue
        # createPlaylist with playlistId replaces all songs in order
        # (Navidrome Subsonic docs); updatePlaylist add/remove cannot
        # keep the replaced song at its original position.
        nav.replace_playlist_songs(pl.get("id") or "", new_ids)
        after = [e.get("id") or ""
                 for e in nav.playlist_entries(pl.get("id") or "")]
        log(f"repair [{name}] verify: order preserved={after == new_ids} "
            f"songs={len(after)} (expected {len(new_ids)})")
        if after != new_ids:
            log(f"repair [{name}] WARN verify mismatch after replace")
    log(f"repair summary: swap={total_swap} ambiguous={total_amb} "
        f"none={total_none} mode={mode}"
        + (" (dry: nothing written)" if mode == "dry" else ""))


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
        url = (f"{self.base}/rest/{endpoint}.view?"
               + urllib.parse.urlencode(q, doseq=True))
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

    def all_songs(self, page_size: int = 500) -> list[dict]:
        """Whole library via search3 empty query (missing-file tracks are
        not returned, which is exactly the repair candidate pool)."""
        songs, offset = [], 0
        while True:
            sub = self._get("search3", query="", songCount=page_size,
                            songOffset=offset, albumCount=0, artistCount=0)
            batch = ((sub.get("searchResult3") or {}).get("song") or [])
            songs.extend(batch)
            if len(batch) < page_size:
                return songs
            offset += page_size

    def replace_playlist_songs(self, playlist_id: str,
                               song_ids: list[str]) -> None:
        # Navidrome: createPlaylist with playlistId replaces all songs
        # and ignores name; order of songId params is the playlist order.
        self._get("createPlaylist", playlistId=playlist_id, songId=song_ids)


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
    repair_mode = env("REPAIR_PLAYLISTS", "0").lower()
    if repair_mode in ("dry", "1"):
        repair_playlists(nav, repair_mode)
    elif repair_mode not in ("0", "off", ""):
        log(f"repair: WARN unknown REPAIR_PLAYLISTS={repair_mode!r}, "
            "expected 0/dry/1; skipping")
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
