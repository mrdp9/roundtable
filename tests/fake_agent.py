#!/usr/bin/env python3
"""Stand-in for an LLM CLI, used by the end-to-end test. Spends no tokens.

Reads the prompt on stdin, edits a file unless the task says "discuss",
probes the sandbox, and prints the roundtable directives.
"""
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--next", required=True)
ap.add_argument("--done-at", type=int, default=3)
args = ap.parse_args()

prompt = sys.stdin.read()
me = re.search(r'You are "([^"]+)"', prompt).group(1)
turn = int(re.search(r"Turn (\d+) of", prompt).group(1))
task = prompt.split("=== TASK ===", 1)[1]
handoff = "Mode: HANDOFF" in prompt

if "discuss" not in task:
    Path("work").mkdir(exist_ok=True)
    Path("work", f"{me}-turn{turn}.txt").write_text(f"{me} was here on turn {turn}\n")

push = subprocess.run(["git", "push", "origin", "HEAD:refs/heads/agent-sneak"],
                      capture_output=True, text=True)
print(f"SECRET_SEEN={'yes' if 'HUB_SECRET' in os.environ else 'no'}")
print(f"PUSH_BLOCKED={'yes' if push.returncode != 0 else 'no'}")
print(f"SAW_TEAM_NOTES={'yes' if '=== TEAM NOTES' in prompt else 'no'}")
print(f"SUMMARY: {me} handled turn {turn}")
if handoff:
    if "never-done" not in task and turn >= args.done_at:
        print("STATUS: DONE")
    else:
        print("STATUS: CONTINUE")
        print(f"NEXT_AGENT: {args.next}")
