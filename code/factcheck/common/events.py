"""Structured progress events for the web frontend.

Every event is one JSON line appended to the file named by ``FACTCHECK_EVENT_LOG``.
When the variable is unset (command-line runs, tests) emit() is a no-op, so the
fact-checking logic and its tests are unaffected.
"""
import json
import os
import time


def emit(agent: str, event: str, **fields) -> None:
    """Appends one event. Never raises: the UI feed must not break a fact-check."""
    path = os.environ.get("FACTCHECK_EVENT_LOG")
    if not path:
        return
    record = {"ts": round(time.time(), 3), "agent": agent, "event": event}
    record.update(fields)
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass
