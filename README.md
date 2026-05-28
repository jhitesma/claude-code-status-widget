# Claude Code Session Status Widget (macOS)

A small always-on-top panel that shows one color-coded row per open Claude Code
session, so when you have 3–4 sessions running you can tell at a glance which
ones are blocked waiting for you versus which are still working or already done.
No sound — purely visual, and it stays put until a session changes state.

```
┌──────────────────────────────┐
│ Claude Code   ● 1 waiting   ✕ │
├──────────────────────────────┤
│ 🔴 api-server                 │  NEEDS APPROVAL   (pulsing)
│    NEEDS APPROVAL          4s │
│    ███████████████░  178k/200k│  ← context bar (red, nearly full)
│ 🟢 web-frontend               │  DONE — your turn
│    DONE — your turn       40s │
│    ████████████░░░░░  132k/200k│
│ 🔵 data-pipeline              │  working…
│    working…                8s │
│    ████░░░░░░░░░░░░░   46k/200k│
└──────────────────────────────┘
```

| Color | Status | Meaning |
|-------|--------|---------|
| 🔴 red (pulsing) | NEEDS APPROVAL | Blocked on a permission prompt — act now |
| 🟢 green | DONE — your turn | Finished a task, waiting for your next prompt |
| 🟡 amber | idle | Sat idle waiting for input |
| 🔵 blue | working… | Actively running — leave it alone |

Rows that need you sort to the top, and red rows pulse to catch your eye.

Each row also carries a **context-fullness bar** showing how full that session's
context window is (prompt tokens vs. the model's limit). The bar is blue under
60%, amber past 60%, and red past 85% — a glance tells you which session is
heading toward a compaction. The token count comes straight from the session
transcript, so there are no extra dependencies or network calls.

### Window size (1M vs 200k)

The limit is guessed from the model the transcript records:

- **Opus 4.8** → 1M (it's offered only as a 1M-context model)
- **Sonnet / Haiku** → 200k (Sonnet's separate 1M variant can't be told apart
  from the 200k default in the transcript, so it assumes 200k)

If a guess is wrong for you — e.g. you run Sonnet on its 1M variant — set an
explicit override that wins over the guess:

```bash
echo '{"context_limit": 1000000}' > ~/.claude/cc_status_config.json
```

Both the hook and the widget read this file live, so it takes effect with **no
settings change and no agent restart** — just relaunch the widget. (`CC_CONTEXT_LIMIT`
in the hook environment works too and takes precedence.) As a final safety net,
any session whose tokens exceed the assumed limit is bumped to 1M automatically,
so the bar never falsely pins at 100%.

## How it works

Claude Code fires **hooks** at lifecycle points. `cc_status_hook.py` runs on each
hook, writes that session's status into a shared file (`~/.claude/session-status.json`),
and `cc_status_widget.py` polls that file once a second and redraws the panel.

## Requirements

- macOS
- Python 3 with Tk. Check with: `python3 -c "import tkinter"`
  - If that errors and you use Homebrew Python: `brew install python-tk`
  - Or install Python from python.org (its build includes Tk).

## Setup

1. **Copy both scripts into your Claude config folder:**

   ```bash
   cp cc_status_hook.py cc_status_widget.py ~/.claude/
   ```

2. **Add the hooks to `~/.claude/settings.json`.**
   Merge the contents of `settings-hooks.json` into your existing settings. If you
   have no `settings.json` yet, you can use the snippet as-is. If you already have a
   `"hooks"` block, add these entries into it rather than overwriting.

   Verify inside any Claude Code session by running `/hooks` — you should see the
   commands listed under each event.

3. **Try the widget without wiring anything (recommended first step):**

   ```bash
   python3 ~/.claude/cc_status_widget.py --demo
   ```

   This shows scripted sample sessions, including a row that cycles into the
   pulsing red NEEDS APPROVAL state, so you can confirm it looks right and drag
   it where you want.

4. **Run it for real:**

   ```bash
   python3 ~/.claude/cc_status_widget.py &
   ```

   Now start a Claude Code session in any project. As it works, hits permission
   prompts, or finishes, its row updates live.

- **Move it:** drag the header. It remembers its position in
  `~/.claude/cc_status_widget_pos.json`.
- **Quit:** click the ✕.

## Launch automatically at login (optional)

Create `~/Library/LaunchAgents/com.user.ccstatus.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.user.ccstatus</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>REPLACE_WITH_HOME/.claude/cc_status_widget.py</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
</dict>
</plist>
```

Replace `REPLACE_WITH_HOME` with the output of `echo $HOME`, point the first
`<string>` at your actual `python3` (`which python3`), then load it:

```bash
launchctl load ~/Library/LaunchAgents/com.user.ccstatus.plist
```

## Customizing

Open `cc_status_widget.py` — the constants near the top control everything:

- `WIDTH`, `ROW_H`, `MARGIN` — size and where it first appears.
- `COLORS`, `LABELS` — the palette and the text shown for each status.
- `PULSE_MS` — pulse speed (raise it to slow the blink, or set the
  waiting/working colors equal in `COLORS`+`PULSE_DIM` to disable pulsing).
- `POLL_MS` — how often it re-reads the status file.
- `STALE_SECONDS` — sessions with no update for this long are hidden (covers
  sessions that crash without firing `SessionEnd`).

## Notes & limitations

- The `permission_prompt` / `idle_prompt` matchers are how Claude Code tags
  Notification events. If your version routes them differently, the hook script
  still self-classifies from the notification message text, so statuses stay
  correct either way.
- One known gap in Claude Code itself: the interactive `AskUserQuestion`
  multiple-choice picker may not fire a hookable event the way permission
  prompts do, so an in-flight clarifying-question picker might not light up a
  row instantly. Tool-approval prompts — your main case — are covered.
- The status file is shared across all sessions and updated under a file lock,
  so concurrent sessions won't corrupt it.

## Alternative: menu bar version

If you'd rather have this live in the macOS menu bar (e.g. a `🔴2 🟢1` badge
with a dropdown listing sessions) instead of a floating panel, that's a small
rewrite using the `rumps` library (`pip install rumps`) reading the same status
file. Ask and it can be built.
