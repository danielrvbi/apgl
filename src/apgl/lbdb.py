"""Open a LadybugDB file, waiting out another process's file lock.

Tools run as separate processes, so two agent tool calls (or a tool and a scan) can open the same
`db.lbug` at once; Ladybug refuses the second open with "Could not set lock on file". Retrying
for a bounded time turns that race into a short wait instead of a failed — often half-applied —
tool call.
"""

from __future__ import annotations

import os
import time

import ladybug as lb

LOCK_WAIT_S = float(os.environ.get("APGL_DB_LOCK_WAIT", "20"))


def is_lock_error(e: BaseException) -> bool:
    m = str(e).lower()
    return "set lock" in m or "lock is held" in m


def database(path, read_only: bool = False, wait: float | None = None) -> lb.Database:
    deadline = time.monotonic() + (LOCK_WAIT_S if wait is None else wait)
    delay = 0.05
    while True:
        try:
            return lb.Database(str(path), read_only=read_only)
        except RuntimeError as e:
            if not is_lock_error(e) or time.monotonic() >= deadline:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.5)
