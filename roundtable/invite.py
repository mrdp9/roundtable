"""Join codes: the one string a teammate pastes to join.

A code holds only the project repo's address: no passwords or tokens. Taking part
needs push access to that repo, which your git host (GitHub) controls.
"""
import base64
import json
import re

PREFIX = "rt2_"
REPO = re.compile(r"^[A-Za-z0-9@:/\\._~+\-]+$")  # reaches git command lines: plain characters only


def encode(repo: str) -> str:
    if not REPO.match(repo):
        raise ValueError(f"unusual characters in the repo address {repo!r}")
    raw = json.dumps({"repo": repo}, separators=(",", ":")).encode()
    return PREFIX + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode(code: str) -> str:
    """Returns the repo address."""
    code = code.strip()
    if code.startswith("rt1_"):
        raise ValueError("this is an old (hub) invite code: ask for a new one from `roundtable invite`")
    if not code.startswith(PREFIX):
        raise ValueError("not a roundtable join code (it starts with rt2_)")
    body = code[len(PREFIX):]
    try:
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        repo = data["repo"]
    except (ValueError, UnicodeDecodeError, TypeError, KeyError):
        raise ValueError("this join code is damaged or incomplete (copy the whole line)")
    if not isinstance(repo, str) or not REPO.match(repo):
        raise ValueError("invalid repo address in join code")
    return repo
