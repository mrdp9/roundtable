"""The team's shared state, kept as files on a `roundtable/control` branch of the project repo.

There is no server. Every machine keeps a small clone of this branch, reads it, and
changes it with `transact`: fetch, change files, commit, push. If someone else pushed
first, git rejects the push and the change is redone on top of theirs, so two machines
can never both take the turn lock. Access is whatever GitHub (or your git host) allows:
only people who can push to the repo can take part.

Layout:
  roundtable.json                     team settings (live branch, turn ceiling, timeout)
  team/<peer>.json                    one file per agent: name, agent CLI, owning install
  lock.json                           the single turn lock (absent = free)
  sessions/<sid>/order.json           what was asked, by whom, to whom
  sessions/<sid>/turn-NN.json         turn NN is assigned to a peer
  sessions/<sid>/turn-NN-prompt.md    what that agent was told
  sessions/<sid>/turn-NN-reply.md     what it answered
  sessions/<sid>/turn-NN-result.json  status, summary, next agent, commit, files
  sessions/<sid>/cancel.json          someone cancelled the session
  sessions/<sid>/end.json             why the session ended
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from roundtable import gitsafe

BRANCH = "roundtable/control"
SAFE_CONFIG = ("-c", "core.symlinks=false")
SETTINGS = {"version": 1, "live_branch": "roundtable/live", "max_turns": 12, "turn_timeout": 1800}


class ControlError(RuntimeError):
    pass


@contextmanager
def _file_lock(path: Path):
    """Across processes: two `roundtable` commands must not run git in one clone at once."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as f:
        if os.name == "nt":
            import msvcrt
            while True:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)  # gives up after ~10s: retry
                    break
                except OSError:
                    continue
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)


def new_session_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + uuid.uuid4().hex[:6]


def instance_hash(instance: str) -> str:
    return hashlib.sha256(instance.encode()).hexdigest()[:32]


def turn_name(n: int, suffix: str = ".json") -> str:
    return f"turn-{n:02d}{suffix}"


def read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")


class Control:
    def __init__(self, path: Path, url: str, branch: str = BRANCH, who: str = "roundtable"):
        self.path = Path(path)
        self.url = url
        self.branch = branch
        self.who = who
        self._busy = threading.Lock()  # one git operation at a time in this clone

    # ------------------------------------------------------------ git
    def _git(self, *args, check=True):
        # core.symlinks=false: a symlink committed to the control branch would otherwise make our
        # writes land on whatever file it points to, outside the clone. As plain files they can't.
        p = gitsafe.run(self.path, "-c", f"user.name={self.who}", *SAFE_CONFIG,
                        "-c", f"user.email={self.who}@roundtable.local", *args, timeout=120)
        if check and p.returncode != 0:
            raise ControlError(f"git {args[0]} failed: {(p.stderr or p.stdout).strip()}")
        return p

    def exists_remotely(self) -> bool:
        p = gitsafe.run(Path.cwd(), "ls-remote", "--heads", self.url, self.branch, timeout=60)
        if p.returncode != 0:
            raise ControlError(f"cannot reach {self.url}: {p.stderr.strip()}")
        return bool(p.stdout.strip())

    def clone(self) -> None:
        if (self.path / ".git").is_dir():
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        p = gitsafe.run(self.path.parent, *SAFE_CONFIG, "clone", "-q", "--single-branch", "--branch", self.branch,
                        self.url, str(self.path), timeout=300)
        if p.returncode != 0:
            raise ControlError(f"cannot clone {self.url}: {p.stderr.strip()}")

    def create(self, settings: dict) -> None:
        """First-time setup: an orphan branch holding only roundtable.json."""
        self.path.mkdir(parents=True, exist_ok=True)
        self._git("init", "-q")
        self._git("checkout", "-q", "--orphan", self.branch)
        write_json(self.path / "roundtable.json", settings)
        self._git("add", "-A")
        self._git("commit", "-q", "-m", "[roundtable] start the team")
        self._git("remote", "add", "origin", self.url)
        self._git("push", "-q", "origin", f"HEAD:refs/heads/{self.branch}")
        self._git("branch", "-q", "--set-upstream-to", f"origin/{self.branch}")

    def remote_head(self) -> str:
        out = self._git("ls-remote", "origin", f"refs/heads/{self.branch}").stdout.split()
        return out[0] if out else ""

    def pull(self, force: bool = False) -> bool:
        """Bring the clone up to date; cheap (one ls-remote) when nothing changed."""
        with self._busy, _file_lock(self.path.with_name(self.path.name + ".lock")):
            return self._pull(force)

    def _pull(self, force: bool) -> bool:
        local = self._git("rev-parse", "HEAD", check=False).stdout.strip()
        if not force and self.remote_head() == local:
            return False
        self._git("fetch", "-q", "origin", self.branch)
        self._git("reset", "-q", "--hard", f"origin/{self.branch}")
        self._git("clean", "-qfdx")
        return True

    def transact(self, change, message: str, attempts: int = 12):
        """Apply change(root) on the latest state and push it, redoing it if someone
        pushed first. change returns (changed, value); nothing is pushed if not changed."""
        with self._busy, _file_lock(self.path.with_name(self.path.name + ".lock")):
            return self._transact(change, message, attempts)

    def _transact(self, change, message: str, attempts: int):
        for i in range(attempts):
            self._pull(force=True)
            changed, value = change(self.path)
            if not changed:
                return value
            self._git("add", "-A")
            self._git("commit", "-q", "-m", f"[roundtable] {message}")
            if self._git("push", "-q", "origin", f"HEAD:refs/heads/{self.branch}", check=False).returncode == 0:
                return value
            time.sleep(random.uniform(0.2, 1.0) * (i + 1))  # someone pushed first: redo
        raise ControlError(f"could not record '{message}': too many simultaneous changes")

    # ---------------------------------------------------------- reads
    def settings(self) -> dict:
        return {**SETTINGS, **(read_json(self.path / "roundtable.json") or {})}

    def team(self) -> dict[str, dict]:
        d = self.path / "team"
        return {f.stem: read_json(f) for f in sorted(d.glob("*.json"))} if d.is_dir() else {}

    def lock(self) -> dict | None:
        return read_json(self.path / "lock.json")

    def session_ids(self, limit: int | None = None) -> list[str]:
        d = self.path / "sessions"
        ids = sorted(p.name for p in d.iterdir() if p.is_dir()) if d.is_dir() else []
        return ids[-limit:] if limit else ids

    def session(self, sid: str) -> dict:
        return session_state(self.path, sid)


def session_state(root: Path, sid: str) -> dict:
    d = root / "sessions" / sid
    turns = []
    for f in sorted(d.glob("turn-[0-9][0-9].json")):
        t = read_json(f) or {}
        n = t.get("n")
        t["result"] = read_json(d / turn_name(n, "-result.json"))
        turns.append(t)
    return {"id": sid, "order": read_json(d / "order.json") or {}, "turns": turns,
            "cancel": read_json(d / "cancel.json"), "end": read_json(d / "end.json")}


def pending_turn(s: dict) -> dict | None:
    """The turn waiting to be run, if the session is still open."""
    if s["end"] or not s["turns"]:
        return None
    last = s["turns"][-1]
    return None if last["result"] else last


def lock_is_stale(lock: dict, turn_timeout: float) -> bool:
    # Generous margin: clocks on teammates' machines may disagree a little.
    return time.time() - lock.get("since", 0) > turn_timeout + 600


def default_home_clone(home: Path, url: str, role: str) -> Path:
    """The runner and the CLI keep separate clones, so a command never waits on a turn."""
    return home / "control" / f"{hashlib.sha256(url.encode()).hexdigest()[:12]}-{role}"


def poll_seconds() -> float:
    return float(os.environ.get("ROUNDTABLE_POLL", "8"))
