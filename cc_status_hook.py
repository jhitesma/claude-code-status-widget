#!/usr/bin/env python3
"""
Claude Code status-hook dispatcher.

Reads the hook payload Claude Code sends on stdin, then updates a shared
status file (~/.claude/session-status.json) that the status widget polls.

Wire it up from ~/.claude/settings.json — see README.md. It is called like:

    python3 cc_status_hook.py <label>

<label> is a hint from the hook event:
    working | waiting_approval | idle | done | session_start | session_end

The script also self-classifies from the stdin payload, so even if your
Claude Code version routes the Notification matcher differently, it will
still figure out the right status from the message text.

It always exits 0 and never prints to stdout, so it can't disrupt Claude.
"""

import sys
import os
import json
import time
import fcntl
import pathlib

STATE = pathlib.Path(os.path.expanduser("~/.claude/session-status.json"))

VALID = {"working", "waiting_approval", "idle", "done", "session_start", "session_end"}


def read_stdin_json():
    try:
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except Exception:
        return {}


def classify(label, data):
    """Decide the status. An explicit, valid label always wins; otherwise
    infer from the hook event name and (for notifications) the message."""
    if label in VALID:
        return label

    event = (data.get("hook_event_name") or "").lower()
    msg = (data.get("message") or "").lower()

    if event == "stop":
        return "done"
    if event == "userpromptsubmit":
        return "working"
    if event == "sessionstart":
        return "session_start"
    if event == "sessionend":
        return "session_end"
    if event == "notification":
        if any(k in msg for k in ("permission", "wants to", "approve", "allow")):
            return "waiting_approval"
        if "waiting for your input" in msg or "idle" in msg:
            return "idle"
        # Unknown notification — treat as "your turn"
        return "idle"
    return "working"


def update_state(sid, record, remove=False):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    if not STATE.exists():
        try:
            STATE.write_text("{}")
        except Exception:
            pass

    with open(STATE, "r+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            content = f.read()
            state = json.loads(content) if content.strip() else {}
            if not isinstance(state, dict):
                state = {}
        except Exception:
            state = {}

        if remove:
            state.pop(sid, None)
        else:
            state[sid] = record

        f.seek(0)
        f.truncate()
        f.write(json.dumps(state))
        f.flush()
        os.fsync(f.fileno())
        fcntl.flock(f, fcntl.LOCK_UN)


def main():
    label = sys.argv[1] if len(sys.argv) > 1 else ""
    data = read_stdin_json()

    sid = data.get("session_id") or data.get("sessionId") or "unknown"
    cwd = data.get("cwd") or data.get("workdir") or os.getcwd()
    project = os.path.basename(str(cwd).rstrip("/")) or str(cwd)

    status = classify(label, data)

    if status == "session_end":
        update_state(sid, None, remove=True)
        return

    # session_start is shown the same as "working"
    display_status = "working" if status == "session_start" else status

    record = {
        "project": project,
        "cwd": str(cwd),
        "status": display_status,
        "message": data.get("message", ""),
        "updated": time.time(),
    }
    update_state(sid, record)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
