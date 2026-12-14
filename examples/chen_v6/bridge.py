"""Use the existing offline V4 node loop in this repository."""
from pathlib import Path
import sys

SDK = Path(__file__).resolve().parents[1] / "chen_room_recursive" / "planner"
sys.path.insert(0, str(SDK))
try:
    from sgtp import room_recursive as v4
finally:
    sys.path.pop(0)
if not Path(v4.__file__).resolve().is_relative_to(SDK):
    raise ImportError("An unrelated sgtp module was loaded before the repository's V4 planner")
