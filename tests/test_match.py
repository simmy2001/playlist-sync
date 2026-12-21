"""Mock-data self-check for the matching logic: python3 tests/test_match.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sync import FnIndex, main_title, normalize, path_tail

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
print("all matching tests passed")
