#!/usr/bin/env python3
"""Invite codes: everything a teammate needs to join, in one copy-pasteable string.

An invite contains the hub secret: share it only over a private channel.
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


def encode(hub, secret, repo, branch="roundtable/live") -> str:
    data = {"HUB_URL": hub, "HUB_SECRET": secret, "PROJECT_REPO": repo, "HUB_BRANCH": branch}
    check(data)
    raw = json.dumps(data, separators=(",", ":")).encode()
    return PREFIX + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode(token: str) -> dict:
    token = token.strip()
    if not token.startswith(PREFIX):
        raise ValueError("not a roundtable join token (should start with rt1_)")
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
    # Values end up in env files and shell scripts: allow only plain characters.
    for key, rx in SAFE.items():
        if not rx.match(str(data.get(key, ""))):
            raise ValueError(f"invalid {key} in join token")
