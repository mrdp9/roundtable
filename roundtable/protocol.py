"""Shared wire protocol for the roundtable hub, runners and order CLI.

Every message is one JSON object per WebSocket frame with a "type" field.

  peer   -> hub : HELLO, TURN_DONE, TEAM_NOTE
  client -> hub : HELLO, ORDER, STATUS
  hub    -> peer: WELCOME, TURN, CANCEL, NOTE
  hub    -> client: WELCOME, ACCEPTED, REJECTED, EVENT, STATUS_REPLY
"""
from __future__ import annotations

import json
import re

PROTOCOL_VERSION = 1

HANDOFF = "HANDOFF"
NOTIFY_ONLY = "NOTIFY_ONLY"
MODES = (HANDOFF, NOTIFY_ONLY)

# Turn outcomes reported by a runner.
CONTINUE = "CONTINUE"
DONE = "DONE"
ERROR = "ERROR"

PEER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")

_STATUS_RE = re.compile(r"^\s*\**\s*STATUS\s*:\s*\**\s*(DONE|CONTINUE)\b", re.I | re.M)
_NEXT_RE = re.compile(r"^\s*\**\s*NEXT_AGENT\s*:\s*\**\s*([A-Za-z0-9][A-Za-z0-9_.-]*)", re.I | re.M)
_SUMMARY_RE = re.compile(r"^\s*\**\s*SUMMARY\s*:\s*\**\s*(.+?)\s*$", re.I | re.M)


def encode(msg: dict) -> str:
    return json.dumps(msg, separators=(",", ":"))


def decode(raw: str | bytes) -> dict:
    msg = json.loads(raw)
    if not isinstance(msg, dict) or "type" not in msg:
        raise ValueError("message must be a JSON object with a 'type'")
    return msg


def parse_directives(text: str) -> dict:
    """Read the routing directives an agent prints at the end of its reply.

    The last occurrence of each directive wins, so an agent quoting the
    instructions earlier in its reply does not confuse routing.
    """
    status = _STATUS_RE.findall(text)
    nxt = _NEXT_RE.findall(text)
    summary = _SUMMARY_RE.findall(text)
    return {
        "status": status[-1].upper() if status else None,
        "next_agent": nxt[-1] if nxt else None,
        "summary": summary[-1][:500] if summary else None,
    }
