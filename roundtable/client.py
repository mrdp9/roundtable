"""Talk to the hub as a client: status, and giving orders."""
from __future__ import annotations

import sys
import time

from websockets.asyncio.client import connect

from roundtable.protocol import HANDOFF, NOTIFY_ONLY, PROTOCOL_VERSION, decode, encode


class HubError(Exception):
    pass


def _connect(hub_url: str, secret: str):
    return connect(hub_url, additional_headers={"Authorization": f"Bearer {secret}"},
                   max_size=8 * 2**20, open_timeout=10)


async def _hello(ws):
    await ws.send(encode({"type": "HELLO", "protocol": PROTOCOL_VERSION, "role": "client"}))
    await ws.recv()  # WELCOME


async def fetch_status(hub_url: str, secret: str) -> dict:
    async with _connect(hub_url, secret) as ws:
        await _hello(ws)
        await ws.send(encode({"type": "STATUS"}))
        while True:
            msg = decode(await ws.recv())
            if msg["type"] == "STATUS_REPLY":
                return msg


def print_status(st: dict, out=sys.stdout):
    peers = st["peers"]
    print(f"Peers online ({len(peers)}):", file=out)
    for p in peers:
        print(f"  ● {p['peer_id']:<24} {p['agent']}", file=out)
    if not peers:
        print("  (none)", file=out)
    h = st["lock_holder"]
    lock = f"held by {h['peer_id']} (session {h['session_id']}, turn {h['turn']})" if h else "free"
    print(f"\nTurn lock: {lock}    Active sessions: {st['active_sessions']}", file=out)
    if st["sessions"]:
        print("\nRecent sessions:", file=out)
        for s in st["sessions"]:
            when = time.strftime("%m-%d %H:%M", time.localtime(s["created_at"]))
            print(f"  {when}  {s['id']}  {s['mode']:<11} {s['first_peer']:<20} "
                  f"{s['turns']}/{s['max_turns']} turns  "
                  f"{s['end_reason'] or s['status']:<14} {s['task']}", file=out)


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


async def send_order(hub_url: str, secret: str, to: str, task: str, handoff: bool,
                     max_turns: int | None, detach: bool) -> int:
    mode = HANDOFF if handoff else NOTIFY_ONLY
    async with _connect(hub_url, secret) as ws:
        await _hello(ws)
        await ws.send(encode({"type": "ORDER", "mode": mode, "to": to, "task": task,
                              "max_turns": max_turns, "follow": not detach}))
        reply = decode(await ws.recv())
        if reply["type"] == "REJECTED":
            online = ", ".join(p["peer_id"] for p in reply.get("peers") or []) or "none"
            raise HubError(f"{reply['reason']} (online: {online})")
        print(f"session {reply['session_id']} accepted: {mode}, max {reply['max_turns']} turns")
        if detach:
            return 0
        async for raw in ws:
            msg = decode(raw)
            if msg["type"] != "EVENT":
                continue
            print(fmt_event(msg), flush=True)
            if msg["event"] == "SESSION_END":
                return 0 if msg["reason"] == "done" else 1
    return 1


async def cancel(hub_url: str, secret: str, session_id: str | None) -> str:
    async with _connect(hub_url, secret) as ws:
        await _hello(ws)
        await ws.send(encode({"type": "CANCEL", "session_id": session_id}))
        while True:
            msg = decode(await ws.recv())
            if msg["type"] == "CANCELLED":
                return msg["session_id"]
            if msg["type"] == "REJECTED":
                raise HubError(msg["reason"])
