"""Create a new immutable output tree for each experiment."""
from hashlib import sha256
import json


def write_json(path, obj):
    with path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, allow_nan=False, indent=2)
        f.write("\n")


def seal(out):
    hashes = {p.relative_to(out).as_posix(): sha256(p.read_bytes()).hexdigest()
              for p in sorted(out.rglob("*")) if p.is_file()}
    write_json(out / "checksums.json", hashes)
