"""Mock-data self-check for playlist repair: python3 tests/test_repair.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sync import plan_playlist_repair, repair_playlists, to_simplified

assert to_simplified("難以抗拒你的容顏") == "难以抗拒你的容颜"
assert to_simplified("劉德華") == "刘德华"

LIBRARY = [
    {"id": "new-zhang", "title": "难以抗拒你容颜", "artist": "张信哲",
     "duration": 235, "path": "张信哲/张信哲 - 难以抗拒你容颜.mp3"},
    {"id": "new-cayman", "title": "Cayman Islands",
     "artist": "Kings Of Convenience", "duration": 183,
     "path": "Kings Of Convenience/Cayman Islands.m4a"},
    {"id": "keep", "title": "晴天", "artist": "周杰伦", "duration": 269,
     "path": "周杰伦/晴天.flac"},
    {"id": "amb1", "title": "同名歌", "artist": "某人", "duration": 200,
     "path": "某人/a.mp3"},
    {"id": "amb2", "title": "同名歌", "artist": "某人", "duration": 201,
     "path": "某人/b.mp3"},
]

ENTRIES = [
    {"id": "keep", "title": "晴天", "artist": "周杰伦", "duration": 269},
    {"id": "old-zhang", "title": "難以抗拒你的容顏", "artist": "张信哲",
     "duration": 235, "path": "张信哲/醉心/01-06 - 難以抗拒你的容顏.m4a"},
    {"id": "old-cayman", "title": "Cayman Island",
     "artist": "Kings Of Convenience", "duration": 183},
    {"id": "old-amb", "title": "同名歌", "artist": "某人", "duration": 200},
    {"id": "old-none", "title": "不存在的歌", "artist": "某人",
     "duration": 100},
    # duplicate position of a swapped entry keeps both positions
    {"id": "old-zhang", "title": "難以抗拒你的容顏", "artist": "张信哲",
     "duration": 235},
]

new_ids, reports = plan_playlist_repair(ENTRIES, LIBRARY)
# order preserved, swaps in place, ambiguous/none untouched
assert new_ids == ["keep", "new-zhang", "new-cayman", "old-amb",
                   "old-none", "new-zhang"], new_ids
assert sum(" -> " in r for r in reports) == 3, reports
assert any("ambiguous:2" in r for r in reports), reports
assert any(" none " in r for r in reports), reports

# duration guard: same title/artist but 30s off is not a candidate
ids, reps = plan_playlist_repair(
    [{"id": "x", "title": "晴天", "artist": "周杰伦", "duration": 299}],
    LIBRARY)
assert ids == ["x"] and " none " in reps[0], (ids, reps)


class FakeNav:
    def __init__(self):
        self.replaced = None
        self.entries = list(ENTRIES)

    def all_songs(self):
        return LIBRARY

    def playlists(self):
        return [{"id": "pl1", "name": "02_bgm"},
                {"id": "pl2", "name": "smart", "readonly": True}]

    def playlist_entries(self, playlist_id):
        if self.replaced is not None:
            by_id = {s["id"]: s for s in LIBRARY}
            return [by_id.get(i, {"id": i}) for i in self.replaced]
        return self.entries

    def replace_playlist_songs(self, playlist_id, song_ids):
        assert playlist_id == "pl1"
        self.replaced = list(song_ids)


fake = FakeNav()
repair_playlists(fake, "dry")
assert fake.replaced is None  # dry writes nothing

fake = FakeNav()
repair_playlists(fake, "1")
assert fake.replaced == new_ids, fake.replaced

print("test_repair ok")
