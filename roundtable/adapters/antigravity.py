#!/usr/bin/env python3
"""File-mailbox adapter for agents that live inside an IDE (Google Antigravity).

The runner starts this as the "agent command" with the prompt on stdin.
It writes the prompt to .roundtable/inbox/TURN.md in the repo, then waits for
the IDE agent to write its reply to .roundtable/outbox/REPLY.md, and prints
that reply to stdout as if it were a CLI agent.

.roundtable/ is listed in .git/info/exclude by the runner, so mailbox files are
never committed.

Experimental: nothing wakes the IDE, so someone must keep Antigravity open and
watching; until it replies, the turn holds the team's lock.

Antigravity runs under your own Google login, exactly as when you use it by hand.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

# Paste into Antigravity's workspace rules (`roundtable join` prints it).
RULE = """\
When .roundtable/inbox/TURN.md appears, it is a turn from the roundtable.
Do the work it describes in this workspace, then write your final reply,
ending with the SUMMARY/STATUS/NEXT_AGENT lines it asks for, to
.roundtable/outbox/REPLY.md. Do not run git commit or git push."""


def main():
    # Windows defaults to the ANSI code page; use UTF-8 so prompts and replies survive.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", default=".roundtable", help="mailbox folder, relative to the repo")
    ap.add_argument("--poll", type=float, default=2.0)
    ap.add_argument("--settle", type=float, default=3.0,
                    help="seconds the reply must stay unchanged before it is taken")
    args = ap.parse_args()

    prompt = sys.stdin.read()
    box = Path(args.dir)
    inbox, outbox = box / "inbox", box / "outbox"
    inbox.mkdir(parents=True, exist_ok=True)
    outbox.mkdir(parents=True, exist_ok=True)
    reply = outbox / "REPLY.md"
    reply.unlink(missing_ok=True)          # never pick up last turn's reply

    turn_file = inbox / "TURN.md"
    turn_file.write_text(
        prompt + "\n\n---\nWrite your reply to .roundtable/outbox/REPLY.md when finished.\n",
        encoding="utf-8")
    print(f"[antigravity adapter] waiting for {reply}", file=sys.stderr, flush=True)

    # runner.py kills this process on its own timeout or on a hub CANCEL.
    last, stable_since = None, None
    while True:
        time.sleep(args.poll)
        if not reply.exists():
            continue
        text = reply.read_text(encoding="utf-8", errors="replace")
        if text != last:
            last, stable_since = text, time.monotonic()
            continue
        if "SUMMARY:" in text.upper() and time.monotonic() - stable_since >= args.settle:
            break

    turn_file.unlink(missing_ok=True)
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
