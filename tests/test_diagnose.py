"""Mock-data self-check for unmatched diagnosis: python3 tests/test_diagnose.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sync

FN = [
    {"guid": "1", "audioSpec": {"path": "/mnt/syno/Music/群星/完美日剧/01 - A.flac"}},
    {"guid": "2", "audioSpec": {"path": "/mnt/syno/Music/群星/完美日剧/02 - B.flac"}},
    {"guid": "3", "audioSpec": {"path": "/mnt/syno/Music/Jazz/Kind of Blue/01 - So What.m4a"}},
]

# Album folder absent from fnOS index -> not indexed
lines = sync.diagnose_unmatched(FN, [
    {"path": "OST/Ghost in the Shell/01 - Uta I.m4a"}])
assert any("fn_tracks_in_same_album_dir=0" in l for l in lines), lines
assert any("0/1 unmatched" in l for l in lines), lines

# Album folder present, track itself unmatched -> path/tag form
lines = sync.diagnose_unmatched(FN, [
    {"path": "群星/完美日剧/03 - C.m4a"}])
assert any("fn_tracks_in_same_album_dir=2" in l for l in lines), lines
assert any("1/1 unmatched" in l for l in lines), lines

# Same basename known to fnOS, extension stats printed
lines = sync.diagnose_unmatched(FN, [
    {"path": "Elsewhere/01 - So What.m4a"}])
assert any("fn_has_same_basename=True" in l for l in lines), lines
assert any("extensions" in l and "'m4a': 1" in l for l in lines), lines
assert any("path samples" in l for l in lines), lines

print("test_diagnose OK")
