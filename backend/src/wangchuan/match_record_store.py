"""Atomic local snapshot persistence for G27; no application database writes."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile


@contextmanager
def _lock(path):
    with path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            if not handle.read(1):
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def save_snapshot(path: Path, snapshot: dict) -> bool:
    """True if changed; same input is a no-op. Reject rollback or same-revision forks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock(path.with_suffix(path.suffix + ".lock")):
        previous = json.loads(path.read_bytes()) if path.exists() else None
        history = []
        if previous:
            if (previous.get("kind"), previous.get("schema_version"), previous.get("batch_id")) != (
                    "match-records", 1, snapshot["batch_id"]):
                raise ValueError("output contains another batch or format")
            if previous["revision"] > snapshot["revision"]:
                raise ValueError("refusing an older review revision")
            if (previous["revision"] == snapshot["revision"] and
                    previous["inputs"]["review_sha256"] != snapshot["inputs"]["review_sha256"]):
                raise ValueError("same review revision has different source bytes")
            if previous["fingerprint"] == snapshot["fingerprint"]:
                return False
            history = list(previous.get("revisions", []))
            old = {k: previous[k] for k in ("revision", "fingerprint", "inputs")}
            history.append(old)
        value = {**snapshot, "revisions": history}
        name = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                             prefix=".match-records-", delete=False) as handle:
                name = handle.name
                json.dump(value, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, path)
            name = None
        finally:
            if name:
                Path(name).unlink(missing_ok=True)
        return True
