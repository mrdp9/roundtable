#!/usr/bin/env python3
"""Invite codes: everything a teammate needs to join, in one copy-pasteable string.

An invite contains hub tokens: share it only over a private channel. A full invite
also carries the order token; a runner-only invite leaves it out, so that machine
can run an agent but cannot give orders.
"""
import base64
import json
import re

PREFIX = "rt1_"
SAFE = {
    "HUB_URL": re.compile(r"^wss?://[A-Za-z0-9.\-\[\]:]+(/[A-Za-z0-9._~/-]*)?$"),
    "HUB_SECRET": re.compile(r"^[A-Za-z0-9_\-]{16,128}$"),
    "PROJECT_REPO": re.compile(r"^[A-Za-z0-9@:/\\._~+\-]+$"),
    "HUB_BRANCH": re.compile(r"^[A-Za-z0-9._/\-]+$"),
}
OPTIONAL = {"ORDER_TOKEN": re.compile(r"^[A-Za-z0-9_\-]{16,128}$")}


def encode(hub, secret, repo, branch="roundtable/live", order_token=None) -> str:
    data = {"HUB_URL": hub, "HUB_SECRET": secret, "PROJECT_REPO": repo, "HUB_BRANCH": branch}
    if order_token:
        data["ORDER_TOKEN"] = order_token
    check(data)
    raw = json.dumps(data, separators=(",", ":")).encode()
    return PREFIX + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode(token: str) -> dict:
    token = token.strip()
    if not token.startswith(PREFIX):
        raise ValueError("not a roundtable invite code (it starts with rt1_)")
    body = token[len(PREFIX):]
    try:
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (ValueError, UnicodeDecodeError):
        raise ValueError("this invite code is damaged or incomplete (copy the whole line)")
    if not isinstance(data, dict):
        raise ValueError("this invite code is damaged or incomplete (copy the whole line)")
    check(data)
    return data


def check(data: dict):
    # Values reach git command lines and config: allow only plain characters.
    for key, rx in SAFE.items():
        if not rx.match(str(data.get(key, ""))):
            raise ValueError(f"invalid {key} in invite code")
    for key, rx in OPTIONAL.items():
        if key in data and not rx.match(str(data[key])):
            raise ValueError(f"invalid {key} in invite code")
