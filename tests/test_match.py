"""Mock-data self-check for the matching logic: python3 tests/test_match.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sync import (FnIndex, artist_variants, filename_stem, main_title,
                  normalize, normalize_loose, path_tail)

FN_TRACKS = [
    {"guid": "g1", "title": "晴天", "duration": 269000,
     "artists": [{"name": "周杰伦"}], "album": {"name": "叶惠美"},
     "audioSpec": {"path": "/vol1/music/周杰伦/叶惠美/03 晴天.flac"}},
    {"guid": "g2", "title": "Hello (Live)", "duration": 295000,
     "artists": [{"name": "Adele"}], "album": {"name": "25"},
     "audioSpec": {"path": "/mnt/syno/music/Adele/25/Hello.flac"}},
    {"guid": "g3", "title": "无名", "duration": 180000,
     "artists": [{"name": "某人"}], "album": {"name": "X"},
     "audioSpec": {"path": "/music/x/y/z.flac"}},
]
idx = FnIndex(FN_TRACKS)

# level 1: path tail, different mount prefix
g, lv = idx.match({"path": "music/周杰伦/叶惠美/03 晴天.flac",
                   "artist": "?", "title": "?", "duration": 0})
assert (g, lv) == ("g1", "path3"), (g, lv)

# level 2: artist + title (main title truncation)
g, lv = idx.match({"path": "", "artist": "adele", "title": "Hello",
                   "duration": 0})
assert (g, lv) == ("g2", "artist+title"), (g, lv)

# level 3: title + duration within 2s (fn duration is ms)
g, lv = idx.match({"path": "", "artist": "unknown", "title": "无名",
                   "duration": 181})
assert (g, lv) == ("g3", "title+duration"), (g, lv)

# no match: duration off by more than 2s and nothing else hits
g, lv = idx.match({"path": "", "artist": "unknown", "title": "无名",
                   "duration": 200})
assert (g, lv) == ("", ""), (g, lv)

assert normalize(" G.E.M. ") == "g.e.m."
assert main_title("不将就 (电影片尾曲)") == "不将就"
assert path_tail("/a/b/c/d.flac", 2) == "c/d.flac"

# --- added levels -----------------------------------------------------------
assert normalize_loose("Ｌａ-Ｌａ， Love Song!") == "lalalovesong"
assert filename_stem("群星/完美日剧/01-04 - Swallowtail Butterfly.m4a") == \
    "swallowtailbutterfly"
assert filename_stem("/x/[03] 晴天.flac") == "晴天"
assert "adele" in artist_variants("Adele feat. Someone")
assert "maxraabe" in artist_variants("Max Raabe")  # x inside a name kept

FN2 = [
    # compilation: fnOS artist is 群星, Navidrome has the real singer;
    # title punctuation differs too
    {"guid": "c1", "title": "La-La-La, Love Song!", "duration": 274000,
     "artists": [{"name": "群星"}], "album": {"name": "完美日剧"},
     "audioSpec": {"path": "/fn/xyz/abc123.m4a"}},
    # filename-tail only: titles/artists unrelated, path basename agrees
    {"guid": "f1", "title": "まったく違う", "duration": 300000,
     "artists": [{"name": "群星"}], "album": {"name": "完美日剧"},
     "audioSpec": {"path": "/fn/other/Swallowtail Butterfly.flac"}},
    # artist containment: fnOS credits feat., Navidrome only the lead
    {"guid": "a1", "title": "Some Song (Remix)", "duration": 200000,
     "artists": [{"name": "Lead Singer feat. Guest"}],
     "album": {"name": "X"}, "audioSpec": {"path": "/fn/x/1.flac"}},
    # ambiguous filename: same basename in two folders
    {"guid": "m1", "title": "甲", "duration": 100000,
     "artists": [{"name": "群星"}], "album": {"name": "A"},
     "audioSpec": {"path": "/fn/a/Same Name.mp3"}},
    {"guid": "m2", "title": "乙", "duration": 100000,
     "artists": [{"name": "群星"}], "album": {"name": "B"},
     "audioSpec": {"path": "/fn/b/Same Name.mp3"}},
]
idx2 = FnIndex(FN2)

g, lv = idx2.match({"path": "群星/完美日剧/02-03 - La La La Love Song.m4a",
                    "artist": "久保田利伸", "title": "La La La Love Song",
                    "duration": 275})
assert (g, lv) == ("c1", "loose-title+duration"), (g, lv)

g, lv = idx2.match({"path": "群星/完美日剧/01-04 - Swallowtail Butterfly.m4a",
                    "artist": "Yen Town Band",
                    "title": "Swallowtail Butterfly ～あいのうた～",
                    "duration": 301})
assert (g, lv) == ("f1", "filename-tail"), (g, lv)

g, lv = idx2.match({"path": "", "artist": "Lead Singer",
                    "title": "Some Song Remix", "duration": 0})
assert (g, lv) == ("a1", "artist-contains+title"), (g, lv)

# ambiguous: filename hits two tracks -> refuse to guess
g, lv = idx2.match({"path": "somewhere/01 - Same Name.mp3",
                    "artist": "?", "title": "?", "duration": 100})
assert g == "" and lv.startswith("ambiguous:filename-tail"), (g, lv)

# duration guard: filename agrees but duration off by >2s -> no match
g, lv = idx2.match({"path": "群星/完美日剧/01-04 - Swallowtail Butterfly.m4a",
                    "artist": "Yen Town Band", "title": "别的歌",
                    "duration": 400})
assert (g, lv) == ("", ""), (g, lv)

# --- trad/simp + trailing-s level -------------------------------------------
FN3 = [
    {"guid": "t1", "title": "难以抗拒你容颜", "duration": 235000,
     "artists": [{"name": "张信哲"}], "audioSpec": {"path": "/fn/a/b.mp3"}},
    {"guid": "t2", "title": "Cayman Islands", "duration": 183000,
     "artists": [{"name": "Kings Of Convenience"}],
     "audioSpec": {"path": "/fn/c/d.m4a"}},
    {"guid": "t3", "title": "Right Thurr", "duration": 220000,
     "artists": [{"name": "Chingy"}], "audioSpec": {"path": "/fn/e/f.mp3"}},
    {"guid": "t4", "title": "华夏", "duration": 200000,
     "artists": [{"name": "群星"}], "audioSpec": {"path": "/fn/g/h.mp3"}},
    {"guid": "t5", "title": "华夏", "duration": 200000,
     "artists": [{"name": "别人"}], "audioSpec": {"path": "/fn/i/j.mp3"}},
]
idx3 = FnIndex(FN3)
# trad title + 的-drop vs simplified fn title
g, lv = idx3.match({"path": "", "artist": "张信哲",
                    "title": "難以抗拒你的容顏", "duration": 235})
assert (g, lv) == ("t1", "tradsimp-title+duration"), (g, lv)
# singular vs plural
g, lv = idx3.match({"path": "", "artist": "Kings Of Convenience",
                    "title": "Cayman Island", "duration": 183})
assert (g, lv) == ("t2", "tradsimp-title+duration"), (g, lv)
# multi-artist entry, first artist matches fn
g, lv = idx3.match({"path": "", "artist": "Chingy;Jermaine Dupri;Trina",
                    "title": "Right Thurr", "duration": 220})
assert g == "t3", (g, lv)
# trad title, compilation artist, two candidates -> ambiguous, no guess
g, lv = idx3.match({"path": "", "artist": "GAI", "title": "華夏",
                    "duration": 200})
assert g == "" and "ambiguous" in lv, (g, lv)
# duration guard on trad/simp level
g, lv = idx3.match({"path": "", "artist": "张信哲",
                    "title": "難以抗拒你的容顏", "duration": 300})
assert g == "", (g, lv)

print("all matching tests passed")
