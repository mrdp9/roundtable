"""Modes, turn outcomes and the directives agents end their replies with."""
from __future__ import annotations

import re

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
