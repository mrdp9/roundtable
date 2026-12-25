"""Giving orders and reading team state: all through the control branch (control.py)."""
from __future__ import annotations

import sys
import time

from roundtable.control import (Control, ControlError, new_session_id, pending_turn, read_json,
                                session_state, turn_name, write_json)
from roundtable.protocol import HANDOFF, NOTIFY_ONLY


def place_order(ctl: Control, to: str, task: str, handoff: bool, max_turns: int | None,
                by: str) -> dict:
    ceiling = ctl.settings()["max_turns"]
    turns = min(max_turns or ceiling, ceiling) if handoff else 1

    def change(root):
        team = ctl.team()
        if to not in team:
            raise ControlError(f"no agent named {to!r} on the team (team: {', '.join(team) or 'nobody yet'})")
        sid = new_session_id()
        d = root / "sessions" / sid
        order = {"id": sid, "to": to, "task": task, "mode": HANDOFF if handoff else NOTIFY_ONLY,
                 "max_turns": turns, "by": by, "created": time.time()}
        write_json(d / "order.json", order)
        write_json(d / turn_name(1), {"n": 1, "peer": to, "assigned": time.time(), "by": by})
        return True, order
    return ctl.transact(change, f"{by} orders {to}: {task.splitlines()[0][:60] if task else ''}")


def cancel(ctl: Control, sid: str | None, by: str) -> str:
    def change(root):
        lock = read_json(root / "lock.json")
        target = sid or (lock or {}).get("session") or next(
            (x for x in reversed(ctl.session_ids()) if not session_state(root, x)["end"]), None)
        if not target or not (root / "sessions" / target).is_dir():
            raise ControlError("no running session to cancel" if not sid else f"no session {sid!r}")
        s = session_state(root, target)
        if s["end"]:
            raise ControlError(f"session {target} already ended ({s['end']['reason']})")
        d = root / "sessions" / target
        write_json(d / "cancel.json", {"by": by, "at": time.time()})
        if (lock or {}).get("session") != target:
            # No agent is working on it: end it now. Otherwise its runner stops the agent and ends it.
            write_json(d / "end.json", {"reason": "cancelled", "at": time.time()})
        return True, target
    return ctl.transact(change, f"{by} cancels {sid or 'the running session'}")


def describe_turn(t: dict) -> str:
    r = t["result"]
    line = f"■ turn {t['n']}: {r['peer']} {r['status']}"
    if r.get("commit"):
        line += f" commit {r['commit'][:8]} ({len(r.get('files') or [])} files)"
    if r.get("next_agent") and r["status"] == "CONTINUE":
        line += f" → {r['next_agent']}"
    return line + (f"\n    {r['summary']}" if r.get("summary") else "")


def follow(ctl: Control, sid: str, poll: float) -> int:
    """Print the session's turns as they are recorded; exit 0 if it ends done."""
    shown, waiting = set(), None
    while True:
        ctl.pull()
        s = ctl.session(sid)
        lock = ctl.lock() or {}
        for t in s["turns"]:
            if t["result"] and t["n"] not in shown:
                shown.add(t["n"])
                print(describe_turn(t), flush=True)
        t = pending_turn(s)
        if t:
            now = (f"▶ turn {t['n']}: {t['peer']} is working" if lock.get("session") == sid
                   else f"… turn {t['n']}: waiting for {t['peer']}"
                        + (f" (lock held by {lock['peer']})" if lock else " to pick it up"))
            if now != waiting:
                print(now, flush=True)
                waiting = now
        if s["end"]:
            print(f"● session ended: {s['end']['reason']}  (conversation: sessions/{sid} "
                  f"on branch {ctl.branch})", flush=True)
            return 0 if s["end"]["reason"] == "done" else 1
        time.sleep(poll)


def print_status(ctl: Control, out=sys.stdout):
    team = ctl.team()
    recent = [ctl.session(x) for x in ctl.session_ids(limit=10)]
    last = {}
    for s in recent:
        for t in s["turns"]:
            if t["result"]:
                last[t["result"]["peer"]] = t["result"]["finished"]
    print(f"Team ({len(team)}):", file=out)
    for p, v in team.items():
        seen = time.strftime("%m-%d %H:%M", time.localtime(last[p])) if p in last else "-"
        print(f"  ● {p:<24} {(v or {}).get('agent', '?'):<12} last turn {seen}", file=out)
    if not team:
        print("  (nobody yet: roundtable join <code>)", file=out)
    lock = ctl.lock()
    held = f"held by {lock['peer']} (session {lock['session']}, turn {lock['turn']})" if lock else "free"
    print(f"\nTurn lock: {held}", file=out)
    if recent:
        print("\nRecent sessions:", file=out)
        for s in reversed(recent):
            o = s["order"]
            t = pending_turn(s)
            state = s["end"]["reason"] if s["end"] else (f"waiting for {t['peer']}" if t else "running")
            when = time.strftime("%m-%d %H:%M", time.localtime(o.get("created", 0)))
            print(f"  {when}  {s['id']}  {o.get('mode', '?'):<11} {o.get('to', '?'):<20} "
                  f"{len(s['turns'])}/{o.get('max_turns', '?')} turns  {state:<22} "
                  f"{(o.get('task') or '')[:60]}", file=out)
