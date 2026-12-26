"""Who is online: one tiny git ref per agent, on the project repo.

Each agent force-pushes a one-commit "beat" to refs/roundtable/presence/<name>. The
control branch's history is never touched. Clocks on other computers may be wrong, so an
observer only trusts its own clock: it records when it first saw each beat change
(`since`), and a task is released only when a holder's beat has not changed for LEASE
seconds by this computer's clock.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path

from roundtable import control, gitsafe
from roundtable.protocol import PEER_ID_RE

BEAT = float(os.environ.get("ROUNDTABLE_BEAT", "60"))
ONLINE = 3 * BEAT
LEASE = float(os.environ.get("ROUNDTABLE_LEASE", "900"))

PREFIX = "refs/roundtable/presence/"
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_MAX_SUBJECT = 500
_EMPTY_TREE_INPUT = ""


class PresenceError(RuntimeError):
    pass


def _parse_beat(subject: str):
    """(state, t) from a beat message, or None if it is malformed."""
    if len(subject) > _MAX_SUBJECT:
        return None
    try:
        msg = json.loads(subject)
    except ValueError:
        return None
    if not isinstance(msg, dict) or msg.get("state") not in ("busy", "idle"):
        return None
    t = msg.get("t")
    if not isinstance(t, (int, float)) or isinstance(t, bool):
        return None
    return msg["state"], float(t)


class Presence:
    """This computer's view of who is online. `role` separates the CLI and the runner, which
    keep their own local copies."""

    def __init__(self, url: str, home: Path, role: str = "cli"):
        self.url = url
        digest = hashlib.sha256(url.encode()).hexdigest()[:12]
        self.dir = Path(home) / "presence" / f"{digest}-{role}.git"
        self._lock = self.dir.with_name(self.dir.name + ".lock")

    # ------------------------------------------------------------ internals
    def _git(self, *args, input: str | None = None, check: bool = True, timeout: float = 60):
        p = gitsafe.run(self.dir, *args, input=input, timeout=timeout)
        if check and p.returncode != 0:
            raise PresenceError(f"git {args[0]} failed: {(p.stderr or p.stdout).strip()}")
        return p

    def _init(self) -> None:
        if (self.dir / "HEAD").is_file():
            return
        self.dir.parent.mkdir(parents=True, exist_ok=True)
        gitsafe.run(self.dir.parent, "init", "--bare", "-q", str(self.dir))

    def _locked(self):
        return control._file_lock(self._lock)

    def _seen(self) -> dict:
        try:
            data = json.loads((self.dir / "seen.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_seen(self, seen: dict) -> None:
        control.write_json(self.dir / "seen.json", seen)

    # --------------------------------------------------------------- public
    def beat(self, peer: str, state: str, t: float | None = None) -> None:
        """Announce `peer` as busy or idle. `t` is for tests; normally this computer's clock."""
        if not (isinstance(peer, str) and PEER_ID_RE.fullmatch(peer)) or state not in ("busy", "idle"):
            raise ValueError("beat needs a valid agent name and state busy or idle")
        with self._locked():
            self._init()
            tree = self._git("hash-object", "-t", "tree", "-w", "--stdin",
                             input=_EMPTY_TREE_INPUT).stdout.strip()
            msg = json.dumps({"state": state, "t": time.time() if t is None else t,
                              "r": secrets.token_hex(8)}, separators=(",", ":"))
            sha = self._git("-c", "user.name=roundtable", "-c", "user.email=presence@roundtable.local",
                            "commit-tree", tree, "-m", msg).stdout.strip()
            self._git("push", "--force", "-q", self.url, f"{sha}:{PREFIX}{peer}", timeout=120)
            # Old beats are unreachable once replaced: drop them now so they don't pile up.
            self._git("-c", "gc.auto=300", "-c", "gc.pruneExpire=now", "-c", "gc.autoDetach=false",
                      "gc", "--auto", "-q", check=False)

    def refresh(self, track=()) -> bool:
        """Fetch every beat and update what this computer has seen. `track` names extra agents
        (such as task holders) whose absence should be timed too. False if the remote can't be
        reached: then nothing is updated."""
        with self._locked():
            self._init()
            p = self._git("fetch", "-q", "--prune", self.url, f"+{PREFIX}*:{PREFIX}*",
                          check=False, timeout=120)
            if p.returncode != 0:
                return False
            out = self._git("for-each-ref", "--format=%(refname) %(objectname) %(contents:subject)",
                            PREFIX).stdout
            now = time.time()
            cur = {}
            for line in out.splitlines():
                parts = line.split(" ", 2)
                if len(parts) != 3 or not parts[0].startswith(PREFIX):
                    continue
                peer, sha, subject = parts[0][len(PREFIX):], parts[1], parts[2]
                if not PEER_ID_RE.fullmatch(peer) or not _SHA_RE.fullmatch(sha):
                    continue
                beat = _parse_beat(subject)
                if beat:
                    cur[peer] = (sha, beat[0], beat[1])
            seen = self._seen()
            names = set(seen) | set(cur) | {x for x in track if isinstance(x, str) and PEER_ID_RE.fullmatch(x)}
            new = {}
            for peer in names:
                old = seen.get(peer) if isinstance(seen.get(peer), dict) else None
                if peer in cur:
                    sha, state, bt = cur[peer]
                    t = min(now, bt)
                else:
                    sha, state, t = None, None, None
                if old is not None and old.get("sha") == sha and isinstance(old.get("since"), (int, float)):
                    new[peer] = {"sha": sha, "state": state, "t": t, "since": old["since"],
                                 "first": bool(old.get("first", False))}
                else:
                    new[peer] = {"sha": sha, "state": state, "t": t, "since": now,
                                 "first": old is None}
            self._save_seen(new)
            return True

    def view(self, peer: str) -> str:
        """'busy', 'idle' or 'offline', judged by this computer's clock. Call refresh first."""
        e = self._seen().get(peer)
        if not isinstance(e, dict) or e.get("sha") is None:
            return "offline"
        t = e.get("t")
        since = e.get("since")
        if not isinstance(t, (int, float)) or not isinstance(since, (int, float)):
            return "offline"
        # The first sighting only has the beat's own time; later, the time we saw it change
        # is the freshest evidence, so a wrong clock elsewhere can't make it look old.
        ref = t if e.get("first") else max(t, since)
        if time.time() - ref > ONLINE:
            return "offline"
        return e.get("state") if e.get("state") in ("busy", "idle") else "offline"

    def expired(self, peer: str) -> bool:
        """True if this computer has seen the same beat (or no beat) for LEASE seconds. Only
        this computer's clock is used. Call refresh first."""
        e = self._seen().get(peer)
        if not isinstance(e, dict) or not isinstance(e.get("since"), (int, float)):
            return False
        return time.time() - e["since"] > LEASE

    def leave(self, peer: str) -> None:
        """Remove this agent's beat on a clean stop. Failures are ignored: the beat times out."""
        try:
            with self._locked():
                self._init()
                self._git("push", "-q", "--force", self.url, f":{PREFIX}{peer}", check=False, timeout=60)
                self._git("update-ref", "-d", f"{PREFIX}{peer}", check=False)
        except (OSError, PresenceError):
            pass
