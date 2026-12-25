#!/usr/bin/env python3
"""Give the roundtable an order, or check on it.

  Solo order (NOTIFY_ONLY, default): only the named agent works; peers get a team note.
    python order.py --to claude "Refactor the database layer"

  Team order (HANDOFF): the named agent starts, agents route with NEXT_AGENT until
  one says STATUS: DONE or the hub's MAX_TURNS ceiling is hit.
    python order.py --to claude --handoff --max-turns 8 "Build the auth API; stop when tests pass"

  Hub status:
    python order.py --status
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time

from websockets.asyncio.client import connect

from protocol import HANDOFF, NOTIFY_ONLY, PROTOCOL_VERSION, decode, encode


def fmt_event(e: dict) -> str:
    ev = e["event"]
    if ev == "TURN_STARTED":
        return f"▶ turn {e['turn']}: {e['peer_id']} has the lock"
    if ev == "TURN_DONE":
        line = f"■ turn {e['turn']}: {e['peer_id']} {e['status']}"
        if e.get("commit"):
            line += f" commit {e['commit'][:8]} ({len(e.get('files') or [])} files)"
        if e.get("next_agent") and e["status"] == "CONTINUE":
            line += f" → {e['next_agent']}"
        return line + (f"\n    {e['summary']}" if e.get("summary") else "")
    if ev == "TURN_SKIPPED":
        return f"⚠ turn {e['turn']}: {e['peer_id']} skipped ({e['reason']})"
    if ev == "NOTE":
        n = e["note"]
        return f"  · note from {n['from']} [{n['kind']}]: {n['body'][:200]}"
    if ev == "SESSION_END":
        return f"● session ended: {e['reason']}"
    return str(e)


async def run(args) -> int:
    secret = os.environ.get("HUB_SECRET", "")
    async with connect(args.hub, additional_headers={"Authorization": f"Bearer {secret}"},
                       max_size=8 * 2**20) as ws:
        await ws.send(encode({"type": "HELLO", "protocol": PROTOCOL_VERSION, "role": "client"}))
        welcome = decode(await ws.recv())
        if args.status:
            await ws.send(encode({"type": "STATUS"}))
            st = decode(await ws.recv())
            while st["type"] != "STATUS_REPLY":
                st = decode(await ws.recv())
            print("peers online:", ", ".join(f"{p['peer_id']}({p['agent']})"
                                             for p in st["peers"]) or "none")
            h = st["lock_holder"]
            print("lock:", f"{h['peer_id']} (session {h['session_id']} turn {h['turn']})"
                  if h else "free", "| active sessions:", st["active_sessions"])
            for s in st["sessions"]:
                when = time.strftime("%m-%d %H:%M", time.localtime(s["created_at"]))
                print(f"  {when} {s['id']} {s['mode']:<11} {s['first_peer']:<10} "
                      f"{s['turns']}/{s['max_turns']} turns  {s['status']} "
                      f"{s['end_reason'] or ''}  {s['task']}")
            return 0

        mode = HANDOFF if args.handoff else NOTIFY_ONLY
        await ws.send(encode({"type": "ORDER", "mode": mode, "to": args.to, "task": args.task,
                              "max_turns": args.max_turns, "follow": not args.detach}))
        reply = decode(await ws.recv())
        if reply["type"] == "REJECTED":
            print("rejected:", reply["reason"], file=sys.stderr)
            if reply.get("peers") is not None:
                print("online:", ", ".join(p["peer_id"] for p in reply["peers"]) or "none",
                      file=sys.stderr)
            return 2
        print(f"session {reply['session_id']} accepted: {mode}, max {reply['max_turns']} turns")
        if args.detach:
            return 0
        async for raw in ws:
            msg = decode(raw)
            if msg["type"] != "EVENT":
                continue
            print(fmt_event(msg), flush=True)
            if msg["event"] == "SESSION_END":
                return 0 if msg["reason"] == "done" else 1
    return 1


def main():
    ap = argparse.ArgumentParser(description="Send an order to the roundtable")
    ap.add_argument("task", nargs="?", help="what to do")
    ap.add_argument("--to", help="peer that receives the order")
    ap.add_argument("--handoff", action="store_true", help="team loop instead of a solo order")
    ap.add_argument("--max-turns", type=int, help="HANDOFF turn limit (capped by the hub)")
    ap.add_argument("--detach", action="store_true", help="do not wait for the session")
    ap.add_argument("--status", action="store_true", help="show peers, lock and recent sessions")
    ap.add_argument("--hub", default=os.environ.get("HUB_URL", "ws://127.0.0.1:8765"))
    args = ap.parse_args()
    if not args.status and not (args.to and args.task):
        ap.error("give --to PEER and a task, or --status")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
