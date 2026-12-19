"""Tamper-evident audit log (JSON lines, SHA-256 hash chain).

Every record carries the hash of the previous record; changing, deleting or
reordering any line breaks the chain from that line on. `verify()` re-computes
the chain. This makes edits detectable, it does not prevent them (a real
system would also ship records off-box to a write-once store).
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

GENESIS = "0" * 64


def _digest(prev: str, body: dict) -> str:
    canon = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((prev + canon).encode()).hexdigest()


class AuditLog:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._prev = GENESIS
        self.count = 0
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                if line.strip():
                    self._prev = json.loads(line)["hash"]
                    self.count += 1

    def write(self, event: str, **fields) -> dict:
        with self._lock:
            body = {"ts": round(time.time(), 6), "seq": self.count, "event": event, **fields, "prev": self._prev}
            rec = {**body, "hash": _digest(self._prev, body)}
            with self.path.open("a") as f:
                f.write(json.dumps(rec, sort_keys=True) + "\n")
            self._prev = rec["hash"]
            self.count += 1
            return rec


def verify(path: Path | str) -> tuple[bool, int, int | None]:
    """Return (ok, records checked, first bad line number or None)."""
    prev = GENESIS
    n = 0
    for lineno, line in enumerate(Path(path).read_text().splitlines(), start=1):
        if not line.strip():
            continue
        rec = json.loads(line)
        h = rec.pop("hash", None)
        if rec.get("prev") != prev or _digest(prev, rec) != h:
            return False, n, lineno
        prev = h
        n += 1
    return True, n, None


if __name__ == "__main__":
    import sys

    ok, n, bad = verify(sys.argv[1])
    print(json.dumps({"ok": ok, "records": n, "first_bad_line": bad}))
    sys.exit(0 if ok else 1)
