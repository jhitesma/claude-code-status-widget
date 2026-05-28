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


def context_tokens(transcript_path):
    """Return (tokens, model) for the most recent assistant turn in the
    transcript, where tokens is the size of that request's prompt:
    input + cache_creation + cache_read. That's the "context window used"
    figure. Returns (None, None) if we can't read it."""
    if not transcript_path:
        return None, None
    try:
        p = pathlib.Path(os.path.expanduser(str(transcript_path)))
        if not p.exists():
            return None, None
        # Only scan the tail of large transcripts — the latest usage is at the
        # end, and full files can be many MB.
        size = p.stat().st_size
        with p.open("rb") as f:
            if size > 1_000_000:
                f.seek(-1_000_000, os.SEEK_END)
                f.readline()  # drop the partial first line
            blob = f.read()

        last, model = None, None
        for raw in blob.splitlines():
            if b'"usage"' not in raw:
                continue
            try:
                obj = json.loads(raw.decode("utf-8", "ignore"))
            except Exception:
                continue
            if obj.get("type") != "assistant":
                continue
            msg = obj.get("message") or {}
            u = msg.get("usage")
            if isinstance(u, dict):
                last = u
                model = msg.get("model") or model
        if not last:
            return None, model
        tok = ((last.get("input_tokens") or 0)
               + (last.get("cache_creation_input_tokens") or 0)
               + (last.get("cache_read_input_tokens") or 0))
        return tok, model
    except Exception:
        return None, None


CONFIG = pathlib.Path(os.path.expanduser("~/.claude/cc_status_config.json"))


def configured_limit():
    """User-set context window, in order of precedence:
      1. CC_CONTEXT_LIMIT env var
      2. "context_limit" in ~/.claude/cc_status_config.json
    The model string in transcripts never carries the [1m] suffix and the
    window size isn't persisted anywhere a hook can read, so it can't be
    auto-detected — this knob is how you tell it you're on the 1M window."""
    try:
        env = os.environ.get("CC_CONTEXT_LIMIT")
        if env:
            return int(env)
    except Exception:
        pass
    try:
        cfg = json.loads(CONFIG.read_text())
        v = cfg.get("context_limit")
        if v:
            return int(v)
    except Exception:
        pass
    return None


def default_limit_for_model(model):
    """Best-guess window from the model name. Opus 4.8 is offered only as a
    1M-context model (no 200k variant in the picker), so default it to 1M.
    Sonnet ships both a 200k default and a separate 1M variant that the
    transcript can't distinguish, so it stays at 200k unless configured."""
    m = (model or "").lower()
    if "[1m]" in m or "opus-4-8" in m:
        return 1_000_000
    return 200_000


def context_limit(model, tokens):
    """Context window size in tokens. Uses the user-configured limit if set,
    else a per-model default, bumped to 1M whenever observed tokens exceed the
    assumed limit (a safety net so the bar never pins at 100%)."""
    limit = configured_limit() or default_limit_for_model(model)
    if tokens and tokens > limit:
        limit = 1_000_000
    return limit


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
            # Not every hook event carries a transcript (e.g. notifications),
            # so carry the last known token count forward instead of blanking
            # the bar between turns.
            if isinstance(record, dict) and record.get("tokens") is None:
                prev = state.get(sid)
                if isinstance(prev, dict):
                    record["tokens"] = prev.get("tokens")
                    record["context_limit"] = prev.get("context_limit")
                    record["model"] = record.get("model") or prev.get("model")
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

    tokens, model = context_tokens(data.get("transcript_path"))

    record = {
        "project": project,
        "cwd": str(cwd),
        "status": display_status,
        "message": data.get("message", ""),
        "updated": time.time(),
        "tokens": tokens,
        "context_limit": context_limit(model, tokens) if tokens else None,
        "model": model,
    }
    update_state(sid, record)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
