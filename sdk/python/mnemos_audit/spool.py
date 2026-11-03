"""Durable local JSONL spool: fsync'd appends, size-capped, offset-committed drain.

Single process per (dir, name). ponytail: one append file + offset file; add segment
rotation if multi-process hosts share a spool.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path


class Spool:
    def __init__(self, directory, name="spool", max_bytes=50_000_000, fsync=True):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / f"{name}.jsonl"
        self.off_path = self.dir / f"{name}.offset"
        self.max_bytes = max_bytes
        self.fsync = fsync
        self.lock = threading.Lock()
        self.dropped = 0
        self.corrupt = 0
        self._repair_torn_tail()

    def _repair_torn_tail(self):
        """A crash mid-write leaves a line without '\\n'; isolate it so the next append is clean."""
        try:
            if self.path.exists() and self.path.stat().st_size:
                with open(self.path, "rb+") as f:
                    f.seek(-1, os.SEEK_END)
                    if f.read(1) != b"\n":
                        f.write(b"\n")
        except OSError:
            pass

    def size(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0

    def _offset(self) -> int:
        try:
            off = int(self.off_path.read_text())
        except (OSError, ValueError):
            return 0
        return off if off <= self.size() else 0

    def append(self, rec: dict) -> bool:
        """Never raises. False => record dropped (counted)."""
        try:
            line = (json.dumps(rec, separators=(",", ":"), default=str) + "\n").encode()
            with self.lock:
                if self.size() + len(line) > self.max_bytes:
                    self.dropped += 1
                    return False
                with open(self.path, "ab") as f:
                    f.write(line)
                    f.flush()
                    if self.fsync:
                        os.fsync(f.fileno())
            return True
        except Exception:
            self.dropped += 1
            return False

    def read_batch(self, limit: int) -> tuple[list[dict], int]:
        """Pending records after the committed offset, plus the offset to commit once delivered."""
        with self.lock:
            off = self._offset()
            recs: list[dict] = []
            try:
                f = open(self.path, "rb")
            except OSError:
                return recs, off
            with f:
                f.seek(off)
                while len(recs) < limit:
                    line = f.readline()
                    if not line:
                        break
                    try:
                        recs.append(json.loads(line))
                    except ValueError:
                        self.corrupt += 1
                return recs, f.tell()

    def commit(self, end: int) -> None:
        with self.lock:
            try:
                if end >= self.size():
                    # offset first, then truncate: a crash in between re-delivers (idempotent)
                    self._write_offset(0)
                    open(self.path, "wb").close()
                else:
                    self._write_offset(end)
            except OSError:
                pass  # offset stays behind => at-least-once redelivery

    def _write_offset(self, n: int):
        tmp = self.off_path.with_suffix(".tmp")
        tmp.write_text(str(n))
        os.replace(tmp, self.off_path)
