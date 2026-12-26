"""Team lobby: owners approve one plan, then agents claim its tasks on a shared board.

All shared state lives under `lobby/` on the control branch and is only changed through
Control.transact. Everything read from there is untrusted: a record that is malformed, or
not signed by the right key, is treated as absent, never trusted and never a crash.

  lobby/charter.json            founder-signed charter (goal, founder, owners needed)
  lobby/owners/<name>.json      an owner request, signed by the founder once accepted
  lobby/plans/<n>.json          plan version n, as submitted (stored in normalized form)
  lobby/approvals/<n>/<o>.json  an owner's signature over plan version n
  lobby/graph/<n>.json          requirement -> task -> files -> test links
  lobby/claims/<task>.json      who holds a task, with an attempt number

A local file (lobby-trust.json, in this computer's home) pins the charter and the newest
approved plan, so a lobby replaced or rolled back on the remote is noticed.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from roundtable import control, plan as planmod, signing
from roundtable.control import Control, ControlError
from roundtable.protocol import PEER_ID_RE

CAPABILITY = 1  # team entries carry "lobby": CAPABILITY once this version has joined
try:
    MAX_PER_COMPUTER = max(1, int(os.environ.get("ROUNDTABLE_MAX_AGENTS", "2")))
except ValueError:
    MAX_PER_COMPUTER = 2

REPLACED_MSG = ("the lobby was replaced or tampered with. Check with the other owner, "
                "then run `roundtable lobby trust`")
CHARTER_KEYS = {"type", "id", "goal", "founder", "key", "owners_needed", "created"}
OWNER_KEYS = {"name", "key", "charter"}
ID_HEX_RE = re.compile(r"[0-9a-f]{32}")
PLAN_FILE_RE = re.compile(r"([1-9][0-9]{0,8})\.json")
MAX_FILE = 2_000_000


class LobbyError(ControlError):
    pass


# ------------------------------------------------------------------ helpers
def digest(obj) -> str:
    return signing.digest(obj)


def plan_hash(charter_hash: str, n: int, plan: dict) -> str:
    return digest({"charter": charter_hash, "version": n, "plan": plan})


def _load(path: Path):
    """JSON from a file, or None if it is missing, too big, unreadable or not JSON."""
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None


def _peer(v) -> bool:
    return isinstance(v, str) and PEER_ID_RE.fullmatch(v) is not None


def _owner_name_ok(v) -> bool:
    """A valid agent name that is not a Windows device name (CON, NUL, COM1...)."""
    return _peer(v) and not planmod.is_reserved(v)


def _key(v) -> bool:
    return isinstance(v, str) and signing.KEY_RE.fullmatch(v) is not None


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _text(v) -> bool:
    return isinstance(v, str) and bool(v.strip()) and len(v) <= planmod.MAX_TEXT


def _write(path: Path, data: dict) -> None:
    control.write_json(path, data)


def _old_members(team: dict) -> list[str]:
    return sorted(n for n, e in team.items()
                  if not (_int(e.get("lobby")) and e["lobby"] >= CAPABILITY))


class Lobby:
    def __init__(self, ctl: Control, home: Path):
        self.ctl = ctl
        self.home = Path(home)
        self._pin_key = hashlib.sha256(ctl.url.encode()).hexdigest()[:12]
        self._pin_file = self.home / "lobby-trust.json"

    # --------------------------------------------------------- local pins
    def _pins(self, strict: bool = True) -> dict:
        if not self._pin_file.exists():
            return {}
        data = _load(self._pin_file)
        if not isinstance(data, dict):
            if strict:
                raise LobbyError("the local lobby trust file is damaged: run `roundtable lobby trust` "
                                 "after checking with the other owner")
            return {}
        return data

    def _pin(self) -> dict:
        e = self._pins().get(self._pin_key)
        return e if isinstance(e, dict) else {}

    def _set_pin(self, entry: dict) -> None:
        data = self._pins(strict=False)
        data[self._pin_key] = entry
        self.home.mkdir(parents=True, exist_ok=True)
        tmp = self._pin_file.with_name(self._pin_file.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, self._pin_file)

    def expect(self, fingerprint: str) -> None:
        """Remember the founder's fingerprint from a join code; the charter must match it."""
        if not isinstance(fingerprint, str) or not fingerprint.startswith("SHA256:"):
            raise LobbyError("the join code's founder fingerprint is malformed")
        pin = self._pin()
        if pin.get("charter"):
            return  # already trusted here: people rerun join with the same code
        self._set_pin({**pin, "expect": fingerprint})

    def trust(self) -> None:
        """Explicitly accept the lobby as it is now (after checking with the other owner)."""
        self.ctl.pull(force=True)
        c = self._read_charter(self.ctl.path)
        if c is None:
            raise LobbyError("there is no lobby to trust")
        self._set_pin({"charter": digest(c)})

    # ------------------------------------------------------------- reads
    def _read_charter(self, root: Path) -> dict | None:
        lob = Path(root) / "lobby"
        f = lob / "charter.json"
        if not f.exists():
            return None
        rec = _load(f)
        if not isinstance(rec, dict) or set(rec) != {"charter", "sig"}:
            raise LobbyError("the lobby charter file is damaged")
        c, sig = rec["charter"], rec["sig"]
        if not isinstance(c, dict) or set(c) != CHARTER_KEYS:
            raise LobbyError("the lobby charter file is damaged")
        ok = (c["type"] == "charter" and isinstance(c["id"], str) and ID_HEX_RE.fullmatch(c["id"])
              and _text(c["goal"]) and _peer(c["founder"]) and _key(c["key"])
              and _int(c["owners_needed"]) and 1 <= c["owners_needed"] <= 5
              and isinstance(c["created"], (int, float)) and not isinstance(c["created"], bool))
        if not ok:
            raise LobbyError("the lobby charter file is damaged")
        if not signing.verify(c["founder"], c["key"], c, sig):
            raise LobbyError("the lobby charter's signature does not verify")
        return c

    def charter(self, root=None) -> dict | None:
        """The verified charter, None if there is no lobby, LobbyError if it is invalid or
        does not match what this computer pinned."""
        root = Path(root) if root is not None else self.ctl.path
        c = self._read_charter(root)
        pin = self._pin()
        if c is None:
            if pin.get("charter"):
                raise LobbyError("the lobby charter is missing from the repo, but this computer had "
                                 "one. Check with the other owner.")
            return None
        h = digest(c)
        if not pin.get("charter"):
            fp = pin.get("expect")
            if fp and signing.fingerprint(c["key"]) != fp:
                raise LobbyError("the founder's key does not match the join code: refusing this lobby")
            self._set_pin({**pin, "charter": h})
            return c
        if pin["charter"] != h:
            raise LobbyError(REPLACED_MSG)
        return c

    def _need_charter(self, root: Path) -> dict:
        c = self.charter(root)
        if c is None:
            raise LobbyError("there is no lobby here yet: its owner starts one first")
        return c

    def _team(self, root: Path) -> dict[str, dict]:
        d = Path(root) / "team"
        out = {}
        if d.is_dir():
            for f in sorted(d.glob("*.json")):
                rec = _load(f)
                if isinstance(rec, dict) and _peer(f.stem):
                    out[f.stem] = rec
        return out

    def _owner_records(self, root: Path, ch: str) -> list[tuple[str, str, object]]:
        d = Path(root) / "lobby" / "owners"
        out = []
        if not d.is_dir():
            return out
        for f in sorted(d.glob("*.json")):
            name = f.stem
            rec = _load(f)
            if not _peer(name) or not isinstance(rec, dict) or set(rec) != {"owner", "sig"}:
                continue
            o = rec["owner"]
            if not isinstance(o, dict) or set(o) != OWNER_KEYS:
                continue
            if o["name"] != name or o["charter"] != ch or not _key(o["key"]):
                continue
            if rec["sig"] is not None and not isinstance(rec["sig"], str):
                continue
            out.append((name, o["key"], rec["sig"]))
        return out

    def owners(self, root=None) -> dict[str, str]:
        """name -> key of every accepted owner: the founder, plus each owner request the
        founder has signed. A name equal to an accepted one (ignoring case) or a repeated key
        is ignored."""
        root = Path(root) if root is not None else self.ctl.path
        c = self.charter(root)
        if c is None:
            return {}
        ch = digest(c)
        out = {c["founder"]: c["key"]}
        lows, keys = {c["founder"].casefold()}, {c["key"]}
        for name, key, sig in self._owner_records(root, ch):
            if sig is None or name.casefold() in lows or key in keys:
                continue
            payload = {"type": "owner", "charter": ch, "name": name, "key": key}
            if signing.verify(c["founder"], c["key"], payload, sig):
                out[name] = key
                lows.add(name.casefold())
                keys.add(key)
        return out

    def pending_owners(self, root=None) -> dict[str, str]:
        """Owner requests the founder has not signed yet: name -> key, for the founder to check."""
        root = Path(root) if root is not None else self.ctl.path
        c = self.charter(root)
        if c is None:
            return {}
        accepted = self.owners(root)
        lows = {n.casefold() for n in accepted}
        return {name: key for name, key, sig in self._owner_records(root, digest(c))
                if name.casefold() not in lows}

    def _versions(self, root: Path) -> list[int]:
        d = Path(root) / "lobby" / "plans"
        if not d.is_dir():
            return []
        out = []
        for f in d.iterdir():
            m = PLAN_FILE_RE.fullmatch(f.name)
            if m and f.is_file():
                out.append(int(m.group(1)))
        return sorted(out)

    def _plan_at(self, root: Path, n: int, ch: str):
        """(plan, hash) for version n if the stored plan is valid, else None."""
        rec = _load(Path(root) / "lobby" / "plans" / f"{n}.json")
        if not isinstance(rec, dict) or not _int(rec.get("version")) or rec["version"] != n:
            return None
        p = rec.get("plan")
        if not isinstance(p, dict):
            return None
        try:
            if planmod.normalize(p, None) != p:
                return None
        except planmod.PlanError:
            return None
        return p, plan_hash(ch, n, p)

    def latest(self, root=None):
        """(n, plan, hash) for the newest plan version; plan and hash are None if that plan is
        damaged (it can't be approved). None if there are no plans."""
        root = Path(root) if root is not None else self.ctl.path
        c = self.charter(root)
        if c is None:
            return None
        vs = self._versions(root)
        if not vs:
            return None
        n = vs[-1]
        got = self._plan_at(root, n, digest(c))
        if got is None:
            return (n, None, None)
        return (n, got[0], got[1])

    def _approved_by(self, root: Path, n: int, c: dict, accepted: dict) -> set[str]:
        ch = digest(c)
        got = self._plan_at(root, n, ch)
        if got is None:
            return set()
        ph = got[1]
        out = set()
        for o, key in accepted.items():
            rec = _load(Path(root) / "lobby" / "approvals" / str(n) / f"{o}.json")
            if not isinstance(rec, dict) or set(rec) != {"approval", "sig"}:
                continue
            want = {"type": "approve-plan", "charter": ch, "version": n, "plan": ph, "owner": o}
            if rec["approval"] == want and signing.verify(o, key, want, rec["sig"]):
                out.add(o)
        return out

    def approvals(self, root=None, n: int | None = None) -> set[str]:
        """Accepted owners whose approval of plan version n verifies against the plan as stored now."""
        root = Path(root) if root is not None else self.ctl.path
        c = self.charter(root)
        if c is None or n is None:
            return set()
        return self._approved_by(root, n, c, self.owners(root))

    def _all_files(self, root: Path, n: int, accepted: dict) -> bool:
        return bool(accepted) and all(
            (Path(root) / "lobby" / "approvals" / str(n) / f"{o}.json").is_file() for o in accepted)

    def _newer_draft(self, root: Path, n: int, ch: str):
        for m in reversed(self._versions(root)):
            if m <= n:
                break
            got = self._plan_at(root, m, ch)
            if got is not None:
                return got[0]
        return None

    def active(self, root=None):
        """(n, plan, hash) for the newest plan every accepted owner has approved, or None.
        Raises LobbyError if an approved plan was changed, or an older plan is put back."""
        root = Path(root) if root is not None else self.ctl.path
        c = self.charter(root)
        if c is None:
            return None
        ch = digest(c)
        accepted = self.owners(root)
        found = None
        if len(accepted) >= c["owners_needed"]:
            for n in reversed(self._versions(root)):
                got = self._plan_at(root, n, ch)
                if got is None:
                    if self._all_files(root, n, accepted):
                        raise LobbyError(f"plan v{n} was changed after it was approved")
                    continue
                if self._approved_by(root, n, c, accepted) == set(accepted):
                    found = (n, got[0], got[1])
                    break
                if self._all_files(root, n, accepted):
                    raise LobbyError(f"plan v{n} was changed after it was approved")
        pin = self._pin()
        pv = pin.get("version")
        if found is None:
            if _int(pv) and pv > 0:
                raise LobbyError(f"approved plan v{pv} is missing or no longer verifies: an older or "
                                 "changed plan was put back. Check with the other owner.")
            return None
        n, p, ph = found
        if _int(pv):
            if n < pv or (n == pv and ph != pin.get("plan")):
                raise LobbyError("an older or changed plan was put back: the approved plan on this "
                                 "computer is newer. Check with the other owner.")
        if not _int(pv) or n > pv:
            self._set_pin({**pin, "version": n, "plan": ph})
        return found

    def _claims(self, root: Path) -> dict[str, dict]:
        d = Path(root) / "lobby" / "claims"
        out = {}
        if not d.is_dir():
            return out
        for f in d.glob("*.json"):
            rec = _load(f)
            tid = f.stem
            if not isinstance(rec, dict) or rec.get("task") != tid:
                continue
            peer = rec.get("peer")
            if peer is not None and not _peer(peer):
                continue
            state = rec.get("state")
            if state not in ("claimed", "free", "done"):
                continue
            att = rec.get("attempt")
            if not _int(att) or att < 0:
                continue
            if peer is None:
                state = "free"
            out[tid] = {"task": tid, "peer": peer, "instance": rec.get("instance"), "attempt": att,
                        "state": state, "version": rec.get("version"), "plan": rec.get("plan"),
                        "claimed_at": rec.get("claimed_at")}
        return out

    def _rows(self, root: Path, n: int, plan: dict, newer, claims: dict, ch: str, presence) -> list[dict]:
        w = planmod.waits(plan)
        newer_tasks = {t["id"]: t for t in newer["tasks"]} if newer is not None else None
        rows = []
        states = {}
        for t in plan["tasks"]:
            tid = t["id"]
            c = claims.get(tid)
            held = c is not None and c["peer"] is not None
            changed = newer_tasks is not None and newer_tasks.get(tid) != t
            if held and c["version"] != n:
                old = self._plan_at(root, c["version"], ch) if _int(c["version"]) else None
                if old is None or next((x for x in old[0]["tasks"] if x["id"] == tid), None) != t:
                    changed = True
            if c is not None and c["state"] == "done":
                state = "done"
            elif changed:
                state = "changing"
            elif held:
                state = "claimed"
            elif any((claims.get(x) or {}).get("state") != "done" for x in w[tid]):
                state = "waiting"
            else:
                state = "free"
            states[tid] = state
            peer = c["peer"] if held else None
            rows.append({"id": tid, "title": t["title"], "owner": t["owner"], "state": state,
                         "peer": peer, "attempt": c["attempt"] if c else 0, "waits_for": w[tid],
                         "status": presence.view(peer) if (presence is not None and peer) else None})
        return rows

    def board(self, root=None, presence=None) -> list[dict]:
        """One row per task of the active plan: state is done, changing, claimed, waiting or free."""
        root = Path(root) if root is not None else self.ctl.path
        act = self.active(root)
        if act is None:
            return []
        n, plan, _ = act
        c = self.charter(root)
        newer = self._newer_draft(root, n, digest(c))
        return self._rows(root, n, plan, newer, self._claims(root), digest(c), presence)

    # ---------------------------------------------------------- writes
    def create(self, goal: str, name: str, owners_needed: int, replace: bool = False,
               ignore_old: bool = False) -> str:
        """Start the lobby: this computer's key signs the charter. Returns the lobby id."""
        if not _text(goal):
            raise LobbyError("the goal must be a sentence or two")
        if not _owner_name_ok(name):
            raise LobbyError(f"invalid name '{name}': use letters, digits, '.', '_' or '-' (max 32), "
                             "and not a Windows device name such as CON")
        if not _int(owners_needed) or not 1 <= owners_needed <= 5:
            raise LobbyError("owners needed must be between 1 and 5")
        if not replace and self._pin().get("charter"):
            raise LobbyError("this computer already knows a lobby for this repo: use replace to start "
                             "a new one (the old one stops)")
        self.ctl.pull(force=True)
        if not ignore_old:
            old = _old_members(self._team(self.ctl.path))
            if old:
                raise LobbyError("these team members must upgrade and restart Roundtable first: "
                                 + ", ".join(old))
        key = signing.create_key(self.home, name)
        charter = {"type": "charter", "id": uuid.uuid4().hex, "goal": goal, "founder": name,
                   "key": key, "owners_needed": owners_needed, "created": time.time()}
        sig = signing.sign(self.home, charter)

        def change(root):
            lob = Path(root) / "lobby"
            if lob.exists() and not replace:
                raise LobbyError("the repo already has a lobby folder: use replace to start a new one")
            if not ignore_old:
                old = _old_members(self._team(root))
                if old:
                    raise LobbyError("these team members must upgrade and restart Roundtable first: "
                                     + ", ".join(old))
            if lob.is_dir():
                shutil.rmtree(lob)
            elif lob.exists():
                lob.unlink()
            _write(lob / "charter.json", {"charter": charter, "sig": sig})
            return True, digest(charter)

        h = self.ctl.transact(change, f"{name} starts the lobby")
        self._set_pin({"charter": h})
        return charter["id"]

    def request_owner(self, name: str) -> str:
        """Ask the founder to make this computer's agent an owner. Returns the public key to show."""
        if not _owner_name_ok(name):
            raise LobbyError(f"invalid name '{name}': use letters, digits, '.', '_' or '-' (max 32), "
                             "and not a Windows device name such as CON")
        self.ctl.pull(force=True)
        c = self._need_charter(self.ctl.path)
        ch = digest(c)
        if name.casefold() == c["founder"].casefold():
            raise LobbyError(f"'{name}' is taken: it is the founder's name")
        key = signing.create_key(self.home, name)
        wanted = {"name": name, "key": key, "charter": ch}

        def change(root):
            c2 = self._need_charter(root)
            if digest(c2) != ch:
                raise LobbyError("the lobby changed while you were asking: try again")
            d = Path(root) / "lobby" / "owners"
            f = d / f"{name}.json"
            rec = _load(f)
            if isinstance(rec, dict) and rec.get("owner") == wanted:
                return False, None  # same request again
            for other in (d.glob("*.json") if d.is_dir() else []):
                if other.stem.casefold() == name.casefold():
                    raise LobbyError(f"'{name}' is taken by another owner request or owner")
            if name.casefold() in {n.casefold() for n in self.owners(root)}:
                raise LobbyError(f"'{name}' is taken by an owner")
            if len(self.owners(root)) >= c2["owners_needed"]:
                raise LobbyError("the lobby already has all its owners")
            _write(f, {"owner": wanted, "sig": None})
            return True, None

        self.ctl.transact(change, f"{name} asks to be an owner")
        return key

    def accept_owner(self, name: str, shown_key: str) -> None:
        """Founder only: sign a pending owner request, exactly as it was shown (same key)."""
        if not _owner_name_ok(name):
            raise LobbyError(f"invalid name '{name}'")
        self.ctl.pull(force=True)
        c = self._need_charter(self.ctl.path)
        pub = signing.public_key(self.home)
        if not pub or pub != c["key"]:
            raise LobbyError("only the founder can accept owners, from the computer that started the lobby")
        if not _key(shown_key):
            raise LobbyError("the key to accept is malformed")
        payload = {"type": "owner", "charter": digest(c), "name": name, "key": shown_key}
        sig = signing.sign(self.home, payload)

        def change(root):
            c2 = self._need_charter(root)
            if digest(c2) != digest(c):
                raise LobbyError("the lobby changed while you were accepting: check again")
            f = Path(root) / "lobby" / "owners" / f"{name}.json"
            rec = _load(f)
            if not isinstance(rec, dict) or not isinstance(rec.get("owner"), dict) \
                    or rec["owner"].get("key") != shown_key or rec["owner"].get("name") != name:
                raise LobbyError(f"'{name}' has no pending request with that key (it may have changed): "
                                 "ask them to request again")
            if rec.get("sig") is not None:
                if signing.verify(c["founder"], c["key"], payload, rec["sig"]):
                    return False, None
                raise LobbyError(f"'{name}' has a damaged owner record")
            acc = self.owners(root)
            if name.casefold() in {n.casefold() for n in acc}:
                raise LobbyError(f"'{name}' is taken by an owner")
            if len(acc) >= c2["owners_needed"]:
                raise LobbyError("the lobby already has all its owners")
            _write(f, {"owner": rec["owner"], "sig": sig})
            return True, None

        self.ctl.transact(change, f"accepts {name} as an owner")

    def submit(self, raw, by: str) -> tuple[int, str]:
        """Store a new plan version (normalized). Returns (version, plan hash). It is not
        active until every owner approves it."""
        if not _peer(by):
            raise LobbyError("'by' must be a team member's name")

        def change(root):
            c = self._need_charter(root)
            team = self._team(root)
            if by not in team:
                raise LobbyError(f"'{by}' is not on the team")
            try:
                p = planmod.normalize(raw, sorted(team))
            except planmod.PlanError as e:
                raise LobbyError(f"the plan was not accepted:\n{e}") from e
            n = max(self._versions(root), default=0) + 1
            ph = plan_hash(digest(c), n, p)
            _write(Path(root) / "lobby" / "plans" / f"{n}.json",
                   {"version": n, "by": by, "at": time.time(), "plan": p})
            _write(Path(root) / "lobby" / "graph" / f"{n}.json",
                   {"version": n, "plan": ph, "links": planmod.links(p)})
            return True, (n, ph)

        return self.ctl.transact(change, f"{by} submits a plan")

    def approve(self, n: int, shown_hash: str) -> None:
        """Approve plan version n, which must be the latest and still be the version shown."""
        self.ctl.pull(force=True)
        root = self.ctl.path
        c = self._need_charter(root)
        ch = digest(c)
        accepted = self.owners(root)
        me = next((name for name, key in accepted.items() if key == signing.public_key(self.home)), None)
        if me is None:
            raise LobbyError("this computer does not hold the key of an owner of this lobby")
        lat = self.latest(root)
        if lat is None or lat[0] != n:
            raise LobbyError(f"plan v{n} is not the latest plan: read the latest plan again")
        if lat[1] is None:
            raise LobbyError(f"plan v{n} is damaged, so it cannot be approved")
        if lat[2] != shown_hash:
            raise LobbyError(f"plan v{n} changed since you read it: read it again")
        if me in self._approved_by(root, n, c, accepted):
            return
        payload = {"type": "approve-plan", "charter": ch, "version": n, "plan": shown_hash, "owner": me}
        sig = signing.sign(self.home, payload)

        def change(root2):
            c2 = self._need_charter(root2)
            if digest(c2) != ch:
                raise LobbyError("the lobby changed while you were approving: check again")
            lat2 = self.latest(root2)
            if lat2 is None or lat2[0] != n or lat2[1] is None or lat2[2] != shown_hash:
                raise LobbyError("the plan changed while you were approving: read it again")
            if me in self._approved_by(root2, n, c2, self.owners(root2)):
                return False, None
            _write(Path(root2) / "lobby" / "approvals" / str(n) / f"{me}.json",
                   {"approval": payload, "sig": sig})
            return True, None

        self.ctl.transact(change, f"{me} approves plan v{n}")

    def claim(self, peer: str, instance: str, task: str | None = None, is_online=None,
              attempt: int | None = None) -> dict:
        """Claim a free task for `peer`. With no task, take the best free one. `instance` is this
        install's id. `is_online(owner)` says whether a task named for another agent is still
        taken by its owner. With `attempt`, only renews the claim if it is still that attempt."""
        if not _peer(peer) or not isinstance(instance, str) or not instance:
            raise LobbyError("claiming needs this agent's name and this install's id")
        if is_online is None:
            is_online = lambda name: True  # noqa: E731 - unknown presence: assume taken
        inst = control.instance_hash(instance)

        def change(root):
            c = self._need_charter(root)
            ch = digest(c)
            act = self.active(root)
            if act is None:
                raise LobbyError("no plan is approved yet: the owners must approve a plan first")
            n, plan, ph = act
            entry = self._team(root).get(peer)
            if not entry or entry.get("instance") != inst:
                raise LobbyError(f"'{peer}' is not on the team from this computer: join with this "
                                 "computer's agent name")
            claims = self._claims(root)
            ids = {t["id"] for t in plan["tasks"]}
            if attempt is not None:
                cl = claims.get(task) if task is not None else None
                if cl is None or cl["peer"] != peer or cl["attempt"] != attempt:
                    raise LobbyError(f"this claim is no longer yours: it was released or taken over")
                rec = {**cl, "claimed_at": time.time()}  # same attempt, same plan version
                _write(Path(root) / "lobby" / "claims" / f"{task}.json", rec)
                return True, rec
            holding = [t for t, cl in claims.items() if t in ids and cl["peer"] == peer and cl["state"] != "done"]
            if holding:
                raise LobbyError(f"{peer} already holds task {holding[0]}: one task per agent")
            # Only tasks of the active plan count: a claim on a task the plan dropped must not hold a slot.
            per = sum(1 for tid, cl in claims.items() if tid in ids and cl["peer"] is not None
                      and cl["state"] != "done" and cl["instance"] == inst)
            if per >= MAX_PER_COMPUTER:
                raise LobbyError(f"this computer already runs {per} agent(s) on tasks (limit "
                                 f"{MAX_PER_COMPUTER}): wait for one to finish")
            rows = {r["id"]: r for r in self._rows(root, n, plan, self._newer_draft(root, n, ch),
                                                   claims, ch, None)}
            if task is None:
                cands = []
                for tid, r in rows.items():
                    if r["state"] != "free":
                        continue
                    if r["owner"] not in (None, peer) and is_online(r["owner"]):
                        continue
                    cands.append(tid)
                mine = [t for t in cands if rows[t]["owner"] == peer]
                pick = (mine or cands or [None])[0]
                if pick is None:
                    raise LobbyError(f"no free task for {peer} right now: every task is taken, waiting or "
                                     "being changed")
                tid = pick
            else:
                if task not in rows:
                    raise LobbyError(f"task '{task}' is not in the approved plan")
                r = rows[task]
                if r["state"] != "free":
                    raise LobbyError(_why(r))
                if r["owner"] not in (None, peer) and is_online(r["owner"]):
                    raise LobbyError(f"task {task} is named for {r['owner']}, who is online")
                tid = task
            prev = claims[tid]["attempt"] if tid in claims else 0
            rec = {"task": tid, "peer": peer, "instance": inst, "attempt": prev + 1,
                   "claimed_at": time.time(), "plan": ph, "version": n, "state": "claimed"}
            _write(Path(root) / "lobby" / "claims" / f"{tid}.json", rec)
            return True, rec

        return self.ctl.transact(change, f"{peer} claims a task")

    def release(self, task: str, peer: str, attempt: int | None = None) -> None:
        """Give a task back. Only its holder can, or (for an expired claim) whoever knows the
        holder and attempt. A done task can't be released. The attempt number is kept."""
        def change(root):
            self._need_charter(root)
            cl = self._claims(root).get(task)
            if cl is None or cl["peer"] is None:
                raise LobbyError(f"task {task} is not claimed")
            if cl["state"] == "done":
                raise LobbyError(f"task {task} is done and cannot be released")
            if cl["peer"] != peer or (attempt is not None and cl["attempt"] != attempt):
                raise LobbyError(f"task {task} is not yours: it is held by {cl['peer']} "
                                 f"(attempt {cl['attempt']})")
            _write(Path(root) / "lobby" / "claims" / f"{task}.json",
                   {"task": task, "peer": None, "instance": None, "attempt": cl["attempt"],
                    "claimed_at": None, "plan": cl["plan"], "version": cl["version"], "state": "free"})
            return True, None

        self.ctl.transact(change, f"{peer} releases {task}")


def _surface(fn):
    """Lobby methods report signing failures as LobbyError, the one error callers handle."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except signing.SigningError as e:
            raise LobbyError(str(e)) from e
    return wrapper


for _name, _fn in list(vars(Lobby).items()):
    if not _name.startswith("_") and callable(_fn):
        setattr(Lobby, _name, _surface(_fn))


def _why(r: dict) -> str:
    tid = r["id"]
    if r["state"] == "claimed":
        return f"task {tid} is held by {r['peer']}"
    if r["state"] == "waiting":
        return f"task {tid} waits for {', '.join(r['waits_for'])}"
    if r["state"] == "changing":
        return f"task {tid} is being changed by a newer plan: the owners must approve it first"
    return f"task {tid} is done"
