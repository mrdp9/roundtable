"""Run git in a working copy the agent can write to, without running the agent's code.

The agent can edit everything under .git: hooks, and config that makes git run
programs (core.fsmonitor, core.sshCommand, credential.helper, filter drivers).
Every git call Roundtable makes there goes through here, so it:
  - ignores repo hooks (empty hooks folder outside the repo) and fsmonitor;
  - first checks .git/config against a trusted copy kept outside the repo, and
    restores it if it changed.
Your global git config (~/.gitconfig) is not covered: an agent running as your
user can edit it. Use a separate OS user for that.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

from roundtable import config

# Windows: don't flash a console window for each program we start (the runner has none).
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

GIT_TIMEOUT = 600  # a push or fetch stuck on a prompt must not hold the turn lock forever


def _trusted(repo: Path) -> Path:
    key = hashlib.sha256(str(repo.resolve()).encode()).hexdigest()[:16]
    d = config.home() / "trusted-git-config"
    d.mkdir(exist_ok=True)
    return d / key


def _empty_hooks() -> str:
    d = config.home() / "no-hooks"
    d.mkdir(exist_ok=True)
    return str(d)


def trust(repo: Path):
    """Record the current .git/config as the trusted version."""
    shutil.copyfile(repo / ".git" / "config", _trusted(repo))


def differs_from_trusted(repo: Path) -> bool:
    trusted, live = _trusted(repo), repo / ".git" / "config"
    if not trusted.exists():
        return False
    return not live.exists() or live.read_bytes() != trusted.read_bytes()


def restore_if_tampered(repo: Path) -> bool:
    """Put back the trusted .git/config if it changed. Returns True if it had."""
    if not differs_from_trusted(repo):
        return False
    shutil.copyfile(_trusted(repo), repo / ".git" / "config")
    return True


def argv(repo: Path, *args: str) -> list[str]:
    return ["git", "-C", str(repo), "-c", "core.fsmonitor=false",
            "-c", f"core.hooksPath={_empty_hooks()}", *args]


def env() -> dict:
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0"}


def run(repo: Path, *args: str, timeout: float = GIT_TIMEOUT,
        input: str | None = None) -> subprocess.CompletedProcess:
    """Run git in an agent-writable repo (blocking). Restores tampered config first.
    `input` is written to git's stdin (e.g. for hash-object --stdin)."""
    restore_if_tampered(repo)
    try:
        return subprocess.run(argv(repo, *args), capture_output=True, text=True, env=env(),
                              encoding="utf-8", errors="replace", timeout=timeout,
                              creationflags=NO_WINDOW, input=input)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", f"git {args[0]} timed out after {timeout}s")
