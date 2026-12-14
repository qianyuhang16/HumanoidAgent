"""Text-only inputs. Offline fixtures, read-only cache or explicitly enabled HTTPS."""
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import time

from .long_task import proposals as api
from .storage import write_json
from .supervisor import DecisionError


def packed(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      allow_nan=False, separators=(",", ":")).encode("utf-8")


def post(body, key):
    client = http.client.HTTPSConnection("dashscope.aliyuncs.com", timeout=150)
    try:
        client.request("POST", "/compatible-mode/v1/chat/completions", body=packed(body),
                       headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
        response = client.getresponse()
        content = response.read(2_000_001)
        if len(content) > 2_000_000:
            raise DecisionError("Oversized provider reply")
        return response.status, content
    finally:
        client.close()


class TextSource:
    """One directory per paid request. An interrupted request cannot be auto-retried."""

    def __init__(self, mode="fixtures", cache=None, *, acknowledge=False, send=post):
        if mode not in ("fixtures", "cached", "online"):
            raise DecisionError("Unknown text source")
        if mode == "online" and not acknowledge:
            raise DecisionError("Paid requests require --acknowledge-live-api")
        if (mode == "fixtures") != (cache is None):
            raise DecisionError("Use --cache only with cached or online requests")
        self.mode = mode
        self.fixtures = api.fixture_cases() if mode == "fixtures" else None
        self.cache = Path(cache) if cache else None
        self.send = send
        self.sent = 0

    def obtain(self, index, stage, request):
        if stage not in ("direct", "policy", "guided") or not 1 <= index <= 5:
            raise DecisionError("Unexpected study request")
        if self.fixtures is not None:
            record = self.fixtures[index - 1][stage]
            # This is the digest of the normalized payload, not a provider request ID.
            return dict(record, response_sha256=sha256(packed(record["draft"])).hexdigest(),
                        model=api.MODEL, source="normalized_fixture")
        folder = self.cache / f"{index:02}" / stage
        if not folder.exists() and self.mode == "online":
            self._reserve_and_send(folder, request)
        meta = folder / "receipt.json"
        if not meta.is_file():
            raise DecisionError(f"Missing or interrupted {index:02}/{stage}. No automatic retry.")
        try:
            receipt = api.decode(meta.read_bytes())
            if not isinstance(receipt, dict) or receipt.get("http") != 200:
                raise DecisionError(f"Unsuccessful {index:02}/{stage}. Inspect its receipt before retrying.")
            rec = api._read(folder, request["messages"][1]["content"], request, receipt)
            if type(rec["tokens"]) is not int or rec["tokens"] < 0:
                raise DecisionError("Invalid token count")
            if type(rec["seconds"]) not in (float, int) or not 0 <= rec["seconds"] < float("inf"):
                raise DecisionError("Invalid request time")
        except (AttributeError, KeyError, IndexError, TypeError, RecursionError,
                json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise DecisionError(f"Malformed receipt for {index:02}/{stage}. No automatic retry.") from exc
        rec.pop("instruction")
        return dict(rec, source="verified_receipt")

    def _reserve_and_send(self, folder, request):
        key = os.environ.get("DASHSCOPE_API_KEY", "").strip()
        if not 12 <= len(key) <= 512 or not key.isascii() or not all(33 <= ord(c) <= 126 for c in key):
            raise DecisionError("Set a valid DASHSCOPE_API_KEY in the calling environment")
        folder.mkdir(parents=True, exist_ok=False)
        write_json(folder / "request.json", request)
        meta = dict(request_sha256=sha256(packed(request)).hexdigest())
        write_json(folder / "started.json", meta)
        start = time.monotonic()
        self.sent += 1
        try:
            code, raw = self.send(request, key)
        except (OSError, http.client.HTTPException, ValueError):
            raise DecisionError("Transport failed. The request remains reserved.") from None
        raw = raw.replace(key.encode(), b"[redacted]")
        with (folder / "response.raw").open("xb") as f:
            f.write(raw)
        meta.update(http=code, response_sha256=sha256(raw).hexdigest(),
                    seconds=round(time.monotonic() - start, 3))
        write_json(folder / "receipt.json", meta)
