"""State account-isolation tests: python3 tests/test_state.py"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sync import owned_for_account

# legacy admin guids not visible to s1m -> parked, s1m starts empty
state = {"playlists": {"01_drive": "admin-guid"}}
owned = owned_for_account(state, "s1m", set())
assert owned == {}, owned
assert state["accounts"]["_unknown"] == {"01_drive": "admin-guid"}
assert state["fnos_user"] == "s1m"

# legacy guids visible to current account -> adopted
state = {"playlists": {"01_drive": "g1"}}
owned = owned_for_account(state, "admin", {"g1"})
assert owned == {"01_drive": "g1"}

# per-account isolation after migration
state = {"accounts": {"admin": {"a": "g1"}, "s1m": {"a": "g2"}},
         "fnos_user": "admin"}
assert owned_for_account(state, "s1m", {"g2"}) == {"a": "g2"}
assert state["accounts"]["admin"] == {"a": "g1"}
print("all state tests passed")
