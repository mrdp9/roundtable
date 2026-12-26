#!/usr/bin/env python3
"""Lobby tests: plans, owner signatures, the task board, presence and malformed state.

Real git and real ssh-keygen; no mocks. A bare repo stands in for GitHub, and every simulated
computer has its own home folder and its own clone of the control branch.

    python tests/lobby_test.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Short presence times, so the lease and online checks run in a few seconds.
os.environ["ROUNDTABLE_BEAT"] = "1"
os.environ["ROUNDTABLE_LEASE"] = "4"
os.environ["ROUNDTABLE_MAX_AGENTS"] = "2"

TMP = Path(tempfile.mkdtemp(prefix="rt-lobby-"))
os.environ["ROUNDTABLE_HOME"] = str(TMP / "process-home")
assert " " not in str(TMP), "the askpass program needs a path without spaces"

from roundtable import control, lobby, plan as planmod, presence, signing  # noqa: E402
from roundtable.control import Control, ControlError  # noqa: E402
from roundtable.lobby import CAPABILITY, Lobby, LobbyError  # noqa: E402


def setup_askpass() -> None:
    """ssh-keygen reads passphrases through this program when SSH_ASKPASS is set."""
    d = TMP / "askpass"
    d.mkdir(exist_ok=True)
    if os.name == "nt":
        prog = d / "askpass.cmd"
        # Prints RT_PASS with a newline; an empty RT_PASS prints just the newline (empty passphrase).
        prog.write_text("@echo off\r\n<nul set /p =%RT_PASS%\r\necho.\r\n", encoding="ascii")
    else:
        prog = d / "askpass.sh"
        prog.write_text('#!/bin/sh\nprintf %s "$RT_PASS"\n', encoding="utf-8")
        prog.chmod(0o700)
    os.environ.update(SSH_ASKPASS=str(prog), SSH_ASKPASS_REQUIRE="force", DISPLAY="x", RT_PASS="pw-test")


def git(*args, cwd=None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout.strip()


def raises(exc, fn, *args, **kw):
    try:
        fn(*args, **kw)
    except exc as e:
        return str(e)
    raise AssertionError(f"expected {exc.__name__}, got no error")


class World:
    """One lobby: a bare remote and its control branch, created the way `roundtable init` does."""

    def __init__(self, label: str):
        self.dir = TMP / label
        self.dir.mkdir()
        self.url = (self.dir / "remote.git").as_posix()
        git("init", "--bare", "-q", str(self.dir / "remote.git"))
        Control(self.dir / "setup", self.url, who="setup").create(dict(control.SETTINGS))


class Computer:
    """A simulated computer: its own home (keys, pins) and its own clone of the control branch."""

    def __init__(self, world: World, peer: str):
        self.world = world
        self.peer = peer
        self.instance = uuid.uuid4().hex
        self.home = world.dir / f"home-{peer}"
        self.ctl = Control(world.dir / f"clone-{peer}", world.url, who=peer)
        self.ctl.clone()
        self.lobby = Lobby(self.ctl, self.home)

    def sync(self) -> None:
        self.ctl.pull(force=True)

    def join(self) -> None:
        """Write this computer's team entry the way `roundtable join` does (with the capability)."""
        inst = control.instance_hash(self.instance)

        def reg(root):
            control.write_json(root / "team" / f"{self.peer}.json",
                               {"peer": self.peer, "agent": "claude", "instance": inst,
                                "joined": time.time(), "lobby": CAPABILITY})
            return True, None
        self.ctl.transact(reg, f"{self.peer} joins")


def task(tid, files, owner=None, after=(), covers=("R1",), title=None):
    return {"id": tid, "title": title or f"title {tid}", "details": "", "owner": owner,
            "files": list(files), "after": list(after), "covers": list(covers),
            "done": "tests pass", "test": "python -m pytest -q"}


def plan_doc(tasks, reqs=("R1",), goal="Ship login"):
    return {"goal": goal, "requirements": [{"id": r, "text": f"requirement {r}"} for r in reqs],
            "tasks": tasks}


def start_lobby(world: World, founder: Computer, owners_needed: int, joined=()) -> None:
    for c in (founder, *joined):
        c.join()
    founder.sync()
    founder.lobby.create("Ship login", founder.peer, owners_needed)


def add_owner(founder: Computer, owner: Computer) -> None:
    key = owner.lobby.request_owner(owner.peer)
    founder.sync()
    founder.lobby.accept_owner(owner.peer, key)
    owner.sync()


def publish(comp: Computer, raw) -> int:
    comp.sync()
    n, _ = comp.lobby.submit(raw, comp.peer)
    return n


def approve(comp: Computer, n: int | None = None) -> None:
    comp.sync()
    lat = comp.lobby.latest()
    assert lat and lat[1] is not None, lat
    if n is not None:
        assert lat[0] == n, (lat[0], n)
    comp.lobby.approve(lat[0], lat[2])


def raw_edit(world: World, edit) -> None:
    """Change the control branch directly on the remote, as someone with push access could."""
    d = world.dir / f"raw-{uuid.uuid4().hex[:6]}"
    git("clone", "-q", "--single-branch", "--branch", control.BRANCH, world.url, str(d))
    edit(d)
    git("add", "-A", cwd=d)
    git("-c", "user.name=intruder", "-c", "user.email=i@x.invalid", "commit", "-q", "-m", "edit", cwd=d)
    git("push", "-q", "origin", f"HEAD:refs/heads/{control.BRANCH}", cwd=d)


def t1_normalize():
    good = plan_doc([task("T1", ["src/auth/", "README.md"]),
                     task("T2", ["src/auth/login.py"], after=["T1"], covers=["R1"])])
    p = planmod.normalize(good, ["alice"])
    assert set(p) == {"goal", "requirements", "tasks", "unclear", "risks", "not_achievable"}, set(p)
    assert p["tasks"][0]["owner"] is None and p["tasks"][0]["test"] == "python -m pytest -q"
    assert p["tasks"][1]["after"] == ["T1"]
    assert planmod.normalize(p, None) == p, "a normalized plan must normalize to itself"

    bad = {"goal": "", "requirements": [{"id": "R1", "text": "x"}, {"id": "r1", "text": "dup"}],
           "tasks": [{"id": "T1", "title": "", "files": ["../x", "/abs", "a\\b", "*.py"],
                      "covers": ["R9"], "done": "d", "owner": "mallory"},
                     {"id": "T1", "title": "t", "files": ["ok/"], "covers": ["R1"], "done": "d"}]}
    msg = raises(planmod.PlanError, planmod.normalize, bad, ["alice"])
    lines = [ln for ln in msg.splitlines() if ln.startswith("- ")]
    assert len(lines) >= 8, msg
    for word in ("goal", "title", "../x", "/abs", "backslash", "wildcard", "R9", "mallory", "used by another"):
        assert word in msg, (word, msg)

    for bad_path in ("../x", "src/../x", "/etc/passwd", "C:/x", "a\\b", "src/*.py", "src/?",
                     "x/[a]", ".git/config", "src/.GIT/x", "", "./", ".", "src//a", "a/./b/"):
        one = plan_doc([task("T1", [bad_path])])
        raises(planmod.PlanError, planmod.normalize, one, None)
    for good_path in ("src/", "README.md", "src/auth/login.py", "docs/a b/c.md", "Src/x/"):
        planmod.normalize(plan_doc([task("T1", [good_path])]), None)

    loop = plan_doc([task("T1", ["a/"], after=["T2"]), task("T2", ["b/"], after=["T1"]),
                     task("T3", ["c/"])], reqs=("R1",))
    msg = raises(planmod.PlanError, planmod.normalize, loop, None)
    assert "loop" in msg and "T1" in msg and "T2" in msg and "T3" not in msg.split("loop")[1], msg
    print("ok  plan.normalize: valid plan, many problems at once, path rules, cycles named\n")


def t2_overlaps_and_waits():
    assert planmod.overlaps("src/", "SRC/auth.py")
    assert planmod.overlaps("src/a", "src/a/")
    assert planmod.overlaps("src/a/", "src/a/b/c.py")
    assert not planmod.overlaps("src/a/", "src/ab")
    assert not planmod.overlaps("src/a.py", "src/a.pyc")
    p = planmod.normalize(plan_doc([
        task("T1", ["src/A/"]),
        task("T2", ["src/a/x.py"]),
        task("T3", ["docs/"]),
        task("T4", ["DOCS/guide.md"], after=["T2"]),
        task("T5", ["src/a/x.py", "docs/"], after=["T4"]),
    ]), None)
    w = planmod.waits(p)
    assert w["T1"] == [] and w["T3"] == []
    assert w["T2"] == ["T1"], w  # src/A/ and src/a/x.py overlap: later waits for earlier
    assert w["T4"] == ["T2", "T3"], w  # explicit after T2, plus docs/ overlap with T3
    assert w["T5"][0] == "T4" and set(w["T5"]) == {"T1", "T2", "T3", "T4"}, w
    for tid in w:  # never a loop
        seen, todo = set(), list(w[tid])
        while todo:
            x = todo.pop()
            assert x != tid, f"{tid} waits for itself through {w}"
            if x not in seen:
                seen.add(x)
                todo.extend(w[x])
    lk = planmod.links(p)
    assert lk["tasks"]["T2"]["after"] == ["T1"] and lk["requirements"]["R1"] == ["T1", "T2", "T3", "T4", "T5"]
    print("ok  plan overlaps are case-insensitive, folder/file aware; automatic waits never loop\n")


def t3_clean():
    dirty = "\x1b[31mRED\x1b[0m ok\x1b]0;title\x07 \u202eevil\u2066 \x00bell\x07 line\nnext\tTAB"
    out = planmod.clean(dirty)
    for bad in ("\x1b", "\x07", "\u202e", "\u2066", "\x00", "\t"):
        assert bad not in out, (repr(bad), repr(out))
    assert "RED" in out and "line\nnext" in out and "evil" in out, repr(out)
    print("ok  clean() removes ANSI escapes, control and bidi characters, keeps newlines\n")


def t4_passphrase():
    home = TMP / "pass-home"
    os.environ["RT_PASS"] = ""
    msg = raises(signing.SigningError, signing.create_key, home, "pat")
    assert "passphrase is required" in msg, msg
    assert not (home / "owner_key").exists() and not (home / "owner_key.pub").exists()
    os.environ["RT_PASS"] = "right-pass"
    pub = signing.create_key(home, "pat")
    assert signing.KEY_RE.fullmatch(pub), pub
    payload = {"type": "t", "n": 1}
    os.environ["RT_PASS"] = "wrong-pass"
    raises(signing.SigningError, signing.sign, home, payload)
    os.environ["RT_PASS"] = "right-pass"
    sig = signing.sign(home, payload)
    assert signing.verify("pat", pub, payload, sig)
    assert not signing.verify("pat", pub, {"type": "t", "n": 2}, sig)
    other = pub[:-4] + ("AAAA" if not pub.endswith("AAAA") else "BBBB")  # same shape, different key
    assert not signing.verify("pat", other, payload, sig)
    assert not signing.verify("pat", "not a key", payload, sig)
    os.environ["RT_PASS"] = "pw-test"
    print("ok  an empty passphrase is refused and leaves no key; a wrong passphrase can't sign\n")


def t5_two_owners():
    w = World("t5")
    alice, bob, carol = Computer(w, "alice"), Computer(w, "bob"), Computer(w, "carol")
    start_lobby(w, alice, 2, joined=(bob,))
    add_owner(alice, bob)
    alice.sync()
    owners = alice.lobby.owners()
    assert set(owners) == {"alice", "bob"}, owners
    publish(alice, plan_doc([task("T1", ["src/"])]))
    approve(alice, 1)
    alice.sync()
    assert alice.lobby.active() is None, "one approval of two owners must not activate"
    bob.join()
    bob.sync()
    msg = raises(LobbyError, bob.lobby.claim, "bob", bob.instance)
    assert "no plan is approved" in msg, msg

    # A third person writes an owner file signed with their own key: it must not count.
    carol.sync()
    ch = carol.lobby.charter()
    ch_hash = lobby.digest(ch)
    fake_key = signing.create_key(carol.home, "carol")
    fake_sig = signing.sign(carol.home, {"type": "owner", "charter": ch_hash, "name": "carol", "key": fake_key})

    def forge_owner(root):
        control.write_json(root / "lobby" / "owners" / "carol.json",
                           {"owner": {"name": "carol", "key": fake_key, "charter": ch_hash}, "sig": fake_sig})
        return True, None
    carol.ctl.transact(forge_owner, "carol forges an owner")
    alice.sync()
    assert "carol" not in alice.lobby.owners(), alice.lobby.owners()

    # Carol also forges bob's approval of v1, signed with carol's own key.
    lat = alice.lobby.latest()
    want = {"type": "approve-plan", "charter": ch_hash, "version": lat[0], "plan": lat[2], "owner": "bob"}
    forged = signing.sign(carol.home, want)

    def forge_approval(root):
        control.write_json(root / "lobby" / "approvals" / str(lat[0]) / "bob.json",
                           {"approval": want, "sig": forged})
        return True, None
    carol.ctl.transact(forge_approval, "carol forges an approval")
    alice.sync()
    try:
        act = alice.lobby.active()
        assert act is None, f"a forged approval activated a plan: {act}"
    except LobbyError as e:
        assert "changed after it was approved" in str(e), e
    bob.sync()
    try:
        bob.lobby.claim("bob", bob.instance)
        raise AssertionError("a claim went through with a forged approval")
    except LobbyError:
        pass

    # Remove the forged approval (it is not bob's real one); bob approves for real.
    def drop_forgery(root):
        f = root / "lobby" / "approvals" / str(lat[0]) / "bob.json"
        f.unlink()
        return True, None
    carol.ctl.transact(drop_forgery, "carol removes her forgery")
    bob.sync()
    approve(bob, lat[0])
    alice.sync()
    act = alice.lobby.active()
    assert act and act[0] == lat[0], act
    bob.sync()
    row = bob.lobby.claim("bob", bob.instance)
    assert row["task"] == "T1" and row["peer"] == "bob" and row["attempt"] == 1, row
    print("ok  two owners: one approval activates nothing; forged owner and approval don't count\n")


def t6_edited_plan():
    w = World("t6")
    alice, bob = Computer(w, "alice"), Computer(w, "bob")
    start_lobby(w, alice, 2, joined=(bob,))
    add_owner(alice, bob)
    n = publish(alice, plan_doc([task("T1", ["src/"])]))
    approve(alice, n)
    approve(bob, n)
    bob.sync()
    assert bob.lobby.active()[0] == n
    def tamper(d):
        f = d / "lobby" / "plans" / f"{n}.json"
        f.write_text(f.read_text(encoding="utf-8").replace("Ship login", "Ship logout"), encoding="utf-8")
    raw_edit(w, tamper)
    bob.sync()
    msg = raises(LobbyError, bob.lobby.active)
    assert "changed after it was approved" in msg, msg
    raises(LobbyError, bob.lobby.claim, "bob", bob.instance)
    print("ok  editing an approved plan by hand on the remote loses the approval; no claims\n")


def t7_pins():
    w = World("t7")
    alice, bob = Computer(w, "alice"), Computer(w, "bob")
    start_lobby(w, alice, 1, joined=(bob,))
    n1 = publish(alice, plan_doc([task("T1", ["a/"])]))
    approve(alice, n1)
    n2 = publish(alice, plan_doc([task("T1", ["a/"]), task("T2", ["b/"])]))
    approve(alice, n2)
    bob.sync()
    assert bob.lobby.active()[0] == n2
    raw_edit(w, lambda d: (d / "lobby" / "plans" / f"{n2}.json").unlink())
    bob.sync()
    msg = raises(LobbyError, bob.lobby.active)
    assert "older or changed plan was put back" in msg, msg

    # A replaced charter (a new lobby started with replace) must be refused by a pinned computer.
    w2 = World("t7b")
    founder, pinned = Computer(w2, "alice"), Computer(w2, "bob")
    start_lobby(w2, founder, 1, joined=(pinned,))
    pinned.sync()
    assert pinned.lobby.charter() is not None
    founder.sync()
    founder.lobby.create("A different goal", "alice", 1, replace=True)
    pinned.sync()
    msg = raises(LobbyError, pinned.lobby.charter)
    assert "replaced or tampered with" in msg, msg
    print("ok  a deleted newer approved plan can't bring back an older one; a replaced charter is refused\n")


def t8_drafts():
    w = World("t8")
    alice, bob = Computer(w, "alice"), Computer(w, "bob")
    start_lobby(w, alice, 2, joined=(bob,))
    add_owner(alice, bob)
    v1 = plan_doc([task("T1", ["src/a/"]), task("T2", ["docs/"]), task("T3", ["tests/"], after=["T1"])])
    n1 = publish(alice, v1)
    approve(alice, n1)
    approve(bob, n1)
    v2 = plan_doc([task("T1", ["src/a/"], title="changed title"), task("T2", ["docs/"]),
                   task("T3", ["tests/"], after=["T1"])])
    n2 = publish(alice, v2)
    bob.sync()
    rows = {r["id"]: r for r in bob.lobby.board()}
    assert rows["T1"]["state"] == "changing", rows
    assert rows["T2"]["state"] == "free", rows
    assert rows["T3"]["state"] == "waiting", rows
    raises(LobbyError, bob.lobby.claim, "bob", bob.instance, "T1")
    got = bob.lobby.claim("bob", bob.instance, "T2")
    assert got["task"] == "T2"
    approve(alice, n2)
    approve(bob, n2)
    bob.sync()
    rows = {r["id"]: r for r in bob.lobby.board()}
    assert rows["T1"]["state"] == "free" and rows["T2"]["state"] == "claimed", rows
    assert rows["T3"]["state"] == "waiting" and rows["T3"]["waits_for"] == ["T1"], rows
    print("ok  a new draft leaves unchanged tasks free, marks changed ones changing until both approve\n")


def t9_concurrent_claims():
    w = World("t9")
    founder = Computer(w, "alice")
    agents = [Computer(w, f"p{i}") for i in range(10)]
    start_lobby(w, founder, 1, joined=agents)
    tasks = [task(f"T{i}", [f"m{i}/"]) for i in range(6)]
    n = publish(founder, plan_doc(tasks))
    approve(founder, n)
    for a in agents:
        a.sync()
    barrier = threading.Barrier(len(agents))
    results = {}

    def run(a):
        barrier.wait()
        try:
            results[a.peer] = ("ok", a.lobby.claim(a.peer, a.instance)["task"])
        except ControlError as e:  # LobbyError refusals, and "too many simultaneous changes"
            results[a.peer] = ("refused", str(e))

    threads = [threading.Thread(target=run, args=(a,)) for a in agents]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=600)
    won = {p: r[1] for p, r in results.items() if r[0] == "ok"}
    assert len(results) == 10, results
    assert len(set(won.values())) == len(won), f"a task has two holders: {won}"
    for p, r in results.items():
        if r[0] == "refused":
            assert "no free task" in r[1] or "already holds" in r[1], (p, r)
    assert len(won) == 6, f"expected all 6 tasks claimed, got {len(won)}: {results}"
    founder.sync()
    board = {r["id"]: r for r in founder.lobby.board()}
    for p, tid in won.items():
        assert board[tid]["peer"] == p and board[tid]["state"] == "claimed", (tid, board[tid])
    assert sum(1 for r in board.values() if r["state"] == "free") == 0
    print("ok  ten computers claiming at once: each task has one holder, and the board agrees\n")


def t10_claim_rules():
    w = World("t10")
    alice = Computer(w, "alice")
    p1 = Computer(w, "p1")
    p2 = Computer(w, "p2")
    p3 = Computer(w, "p3")
    p4 = Computer(w, "p4")
    p5 = Computer(w, "p5")
    # p1, p2 and p4 share one computer's install; p3 and p5 are on their own.
    p2.instance = p1.instance
    p4.instance = p1.instance
    start_lobby(w, alice, 1, joined=(p1, p2, p3, p4, p5))
    n = publish(alice, plan_doc([
        task("T1", ["a/"], owner="p3"),
        task("T2", ["b/"], after=["T1"]),
        task("T3", ["c/"]),
        task("T4", ["d/"]),
        task("T5", ["e/"]),
    ]))
    approve(alice, n)
    for c in (p1, p2, p3, p4, p5):
        c.sync()
    first = p1.lobby.claim("p1", p1.instance)
    assert first["task"] == "T3", first  # T1 is named for p3 (online), T2 waits for T1
    msg = raises(LobbyError, p1.lobby.claim, "p1", p1.instance, "T4")
    assert "already holds" in msg, msg
    msg = raises(LobbyError, p2.lobby.claim, "p2", p2.instance, "T2")
    assert "waits for T1" in msg, msg
    msg = raises(LobbyError, p2.lobby.claim, "p2", p2.instance, "T1")
    assert "named for p3" in msg, msg
    p2.lobby.claim("p2", p2.instance, "T4")  # second agent on this computer: allowed
    msg = raises(LobbyError, p4.lobby.claim, "p4", p4.instance, "T5")
    assert "limit" in msg, msg
    p5.lobby.claim("p5", p5.instance, "T1", is_online=lambda name: False)  # p3 is offline: allowed
    p3.sync()
    assert p3.lobby.claim("p3", p3.instance, "T5")["task"] == "T5"  # p3 has no task yet
    board = {r["id"]: r for r in p3.lobby.board()}
    assert board["T1"]["peer"] == "p5" and board["T2"]["state"] == "waiting", board
    assert board["T5"]["peer"] == "p3" and board["T3"]["peer"] == "p1", board
    print("ok  one claim per agent; a per-computer limit; waiting and named-for-another tasks refused\n")


def t11_presence_and_leases():
    w = World("t11")
    alice, pa, pc = Computer(w, "alice"), Computer(w, "pa"), Computer(w, "pc")
    start_lobby(w, alice, 1, joined=(pa, pc))
    n = publish(alice, plan_doc([task("T1", ["a/"]), task("T2", ["b/"])]))
    approve(alice, n)
    pa.sync()
    pc.sync()

    holder = presence.Presence(w.url, pa.home)
    holder.beat("pa", "busy")
    obs = presence.Presence(w.url, pc.home)
    assert obs.refresh(track=["pa"])
    assert obs.view("pa") == "busy", obs.view("pa")
    holder.beat("pa", "idle")
    obs.refresh(track=["pa"])
    assert obs.view("pa") == "idle"

    # A beat with a wrong clock (an hour in the past) must not expire a task for a new observer.
    holder.beat("pb", "busy", t=time.time() - 3600)
    fresh = presence.Presence(w.url, TMP / "fresh-observer")
    fresh.refresh(track=["pb"])
    assert fresh.expired("pb") is False
    assert fresh.view("pb") == "offline"

    # The holder pa claims T1 as attempt 1, then stops beating.
    claim_old = pa.lobby.claim("pa", pa.instance, "T1")
    assert claim_old["attempt"] == 1
    time.sleep(1.2)
    obs.refresh(track=["pa"])
    assert obs.expired("pa") is False
    time.sleep(presence.LEASE + 1)
    obs.refresh(track=["pa"])
    assert obs.expired("pa") is True
    assert obs.view("pa") == "offline"

    pc.sync()
    pc.lobby.release("T1", "pa", 1)  # expiry: holder and attempt still match
    row = pc.lobby.claim("pc", pc.instance, "T1")
    assert row["attempt"] == 2, row
    pc.sync()
    before = (w.dir / "clone-pc" / "lobby" / "claims" / "T1.json").read_text(encoding="utf-8")
    pa.sync()
    raises(LobbyError, pa.lobby.release, "T1", "pa", 1)  # late release by the old holder
    raises(LobbyError, pa.lobby.claim, "pa", pa.instance, "T1", attempt=1)  # late claim, old attempt
    pa.sync()
    after = (w.dir / "clone-pa" / "lobby" / "claims" / "T1.json").read_text(encoding="utf-8")
    assert before == after, "a late release or claim by the old holder changed the task"
    assert json.loads(after)["peer"] == "pc" and json.loads(after)["attempt"] == 2, after

    # Malformed presence: a ref whose message is not a beat is ignored (not a crash, offline).
    repo = w.dir / "bad-beat-repo"
    git("init", "-q", str(repo))
    empty = subprocess.run(["git", "hash-object", "-t", "tree", "-w", "--stdin"], cwd=repo,
                           input="", capture_output=True, text=True, check=True).stdout.strip()
    sha = git("-c", "user.name=x", "-c", "user.email=x@x", "commit-tree", empty, "-m", "not json", cwd=repo)
    git("push", "-q", w.url, f"{sha}:refs/roundtable/presence/pbad", cwd=repo)
    obs.refresh(track=["pbad"])
    assert obs.view("pbad") == "offline"
    print("ok  presence: busy/idle/offline, wrong clocks don't expire, a lease releases, old holders change nothing\n")


def t12_malformed():
    w = World("t12")
    alice, bob = Computer(w, "alice"), Computer(w, "bob")
    start_lobby(w, alice, 1, joined=(bob,))
    n = publish(alice, plan_doc([task("T1", ["a/"]), task("T2", ["b/"])]))
    approve(alice, n)

    def junk(d):
        lob = d / "lobby"
        for sub in ("owners", "plans", "claims", "graph"):
            (lob / sub).mkdir(parents=True, exist_ok=True)
        (lob / "owners" / "bad.json").write_text("[]", encoding="utf-8")
        (lob / "owners" / "weird.json").write_text('{"owner": "x", "sig": 5}', encoding="utf-8")
        (lob / "owners" / "a b.json").write_text("{}", encoding="utf-8")
        (lob / "owners" / "broken.json").write_text("{not json", encoding="utf-8")
        (lob / "plans" / "2.json").write_text("{not json", encoding="utf-8")
        (lob / "plans" / "3.json").write_text("[1, 2]", encoding="utf-8")
        (lob / "plans" / "4.json").write_text(json.dumps({"version": "4", "plan": []}), encoding="utf-8")
        (lob / "approvals" / str(n)).mkdir(parents=True, exist_ok=True)
        (lob / "approvals" / str(n) / "bob.json").write_text("garbage", encoding="utf-8")
        (lob / "approvals" / str(n) / "x y.json").write_text("{}", encoding="utf-8")
        (lob / "claims" / "T1.json").write_text("[]", encoding="utf-8")
        (lob / "claims" / "T2.json").write_text(json.dumps({"task": "T2", "peer": 5, "state": "claimed",
                                                             "attempt": "x"}), encoding="utf-8")
        (lob / "graph" / "9.json").write_text("x", encoding="utf-8")
    raw_edit(w, junk)
    alice.sync()
    bob.sync()
    assert alice.lobby.charter() is not None
    assert set(alice.lobby.owners()) == {"alice"}, alice.lobby.owners()  # junk owners ignored
    lat = alice.lobby.latest()
    assert lat[0] == 4 and lat[1] is None, lat
    rows = {r["id"]: r for r in alice.lobby.board()}
    assert rows["T1"]["state"] == "free" and rows["T2"]["state"] == "free", rows
    assert alice.lobby.pending_owners() == {}
    got = bob.lobby.claim("bob", bob.instance)
    assert got["task"] in ("T1", "T2"), got
    print("ok  malformed files under lobby/ never crash charter, owners, latest or board\n")

    w2 = World("t12b")
    f = Computer(w2, "alice")
    start_lobby(w2, f, 1)
    raw_edit(w2, lambda d: (d / "lobby" / "charter.json").write_text("[]", encoding="utf-8"))
    f.sync()
    msg = raises(LobbyError, f.lobby.charter)
    assert "damaged" in msg or "charter" in msg, msg
    print("ok  a damaged charter is a clear LobbyError, not a crash\n")


def t16_path_rules_and_reserved():
    bad = ["a:b", "src/x:stream", "src/a.", "src/a ", "git~1/x", "CON", "src/nul.txt", "AUX/x", "lpt9.log/x"]
    for bad_path in bad:
        raises(planmod.PlanError, planmod.normalize, plan_doc([task("T1", [bad_path])]), None)
    for good_path in ("src/con_x.py", "src/console.py", "docs/v1.2/guide.md"):
        planmod.normalize(plan_doc([task("T1", [good_path])]), None)
    msg = raises(planmod.PlanError, planmod.normalize, plan_doc([task("nul", ["a/"])]), None)
    assert "reserved" in msg, msg
    msg = raises(planmod.PlanError, planmod.normalize,
                 {"goal": "g", "requirements": [{"id": "CON", "text": "x"}],
                  "tasks": [task("T1", ["a/"], covers=["CON"])]}, None)
    assert "reserved" in msg, msg
    assert planmod.overlaps("cafe\u0301/", "caf\u00e9/x"), "NFC: the same name in two forms must overlap"
    ok_plan = plan_doc([task(f"T{i}", ["f/"] * 0 + [f"d{i}/"] + [f"d{i}/e{k}.txt" for k in range(4)])
                        for i in range(199)] + [task("T199", ["z/"] + [f"z/{k}.txt" for k in range(4)])])
    planmod.normalize(ok_plan, None)  # exactly 1000 entries
    over = plan_doc([task(f"T{i}", [f"d{i}/"] + [f"d{i}/e{k}.txt" for k in range(4)]) for i in range(200)])
    over["tasks"][0]["files"].append("extra.txt")  # 1001 entries
    msg = raises(planmod.PlanError, planmod.normalize, over, None)
    assert "1001" in msg and "1000" in msg, msg
    print("ok  paths: colon, trailing space or dot, git~1, reserved device names, NFC, 1000-file cap\n")


def t17_signing_flags_and_errors():
    home = TMP / "flags-home"
    os.environ["RT_PASS"] = "pw-test"
    real_run = subprocess.run
    calls = []

    def spy(argv, **kw):
        calls.append((list(argv), kw))
        return real_run(argv, **kw)

    payload = {"type": "flag-test", "n": uuid.uuid4().hex}
    with mock.patch.object(signing.subprocess, "run", side_effect=spy):
        pub = signing.create_key(home, "flagger")
        sig = signing.sign(home, payload)
        assert signing.verify("flagger", pub, payload, sig)
    gen = [kw for argv, kw in calls if "-t" in argv]
    sign_calls = [kw for argv, kw in calls if "-Y" in argv and "sign" in argv]
    verify_calls = [kw for argv, kw in calls if "-Y" in argv and "verify" in argv]
    assert gen and sign_calls and verify_calls, [a for a, _ in calls]
    for kw in gen + sign_calls:  # the passphrase prompt must stay visible on Windows
        assert not kw.get("creationflags"), kw
    assert verify_calls[0].get("creationflags", 0) == signing.NO_WINDOW

    w = World("t17")
    alice = Computer(w, "alice")
    start_lobby(w, alice, 1)
    n = publish(alice, plan_doc([task("T1", ["a/"])]))
    os.environ["RT_PASS"] = "wrong-pass"
    try:
        msg = raises(LobbyError, approve, alice, n)  # SigningError must surface as LobbyError
    finally:
        os.environ["RT_PASS"] = "pw-test"
    assert "wrong passphrase" in msg, msg

    x = Computer(w, "carol")
    msg = raises(LobbyError, x.lobby.create, "goal", "CON", 1)
    assert "Windows device name" in msg, msg
    msg = raises(LobbyError, alice.lobby.accept_owner, "..\\evil", "ssh-ed25519 AAAAC3")
    assert "invalid name" in msg, msg
    y = Computer(w, "dan")
    raises(LobbyError, y.lobby.request_owner, "NUL")
    alice.lobby.expect("SHA256:whatever")  # already pinned: a no-op, not an error
    print("ok  signing: no console-hiding flags on keygen and sign; signing failures are LobbyError\n")


def t18_symlink_on_control_branch():
    w = World("t18")
    alice, p1 = Computer(w, "alice"), Computer(w, "p1")
    start_lobby(w, alice, 1, joined=(p1,))
    n = publish(alice, plan_doc([task("T1", ["a/"]), task("T2", ["b/"])]))
    approve(alice, n)
    victim = w.dir / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    raw = w.dir / "raw-link"
    git("clone", "-q", "--single-branch", "--branch", control.BRANCH, w.url, str(raw))
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=raw, input=victim.as_posix(),
                          capture_output=True, text=True, check=True).stdout.strip()
    git("update-index", "--add", "--cacheinfo", f"120000,{blob},lobby/claims/T1.json", cwd=raw)
    git("-c", "user.name=intruder", "-c", "user.email=i@x.invalid", "commit", "-q", "-m", "link", cwd=raw)
    git("push", "-q", "origin", f"HEAD:refs/heads/{control.BRANCH}", cwd=raw)

    p1.sync()
    link = w.dir / "clone-p1" / "lobby" / "claims" / "T1.json"
    assert not link.is_symlink(), "a committed symlink was checked out as a symlink"
    row = p1.lobby.claim("p1", p1.instance, "T1")
    assert row["task"] == "T1" and row["peer"] == "p1", row
    assert victim.read_text(encoding="utf-8") == "keep me", "a claim wrote through the symlink"
    assert not link.is_symlink()
    print("ok  a symlink committed to the control branch is never followed: the claim leaves its target alone\n")


def t19_dropped_task_does_not_use_limit():
    w = World("t19")
    alice, p1, p2, p4 = Computer(w, "alice"), Computer(w, "p1"), Computer(w, "p2"), Computer(w, "p4")
    p2.instance = p1.instance
    p4.instance = p1.instance
    start_lobby(w, alice, 1, joined=(p1, p2, p4))
    n1 = publish(alice, plan_doc([task("T1", ["a/"]), task("T2", ["b/"]), task("T3", ["c/"])]))
    approve(alice, n1)
    for c in (p1, p2, p4):
        c.sync()
    assert p1.lobby.claim("p1", p1.instance, "T1")["task"] == "T1"
    n2 = publish(alice, plan_doc([task("T2", ["b/"]), task("T3", ["c/"]), task("T4", ["d/"])]))
    approve(alice, n2)  # T1 is dropped from the plan; p1's claim on it must not use a slot
    for c in (p1, p2, p4):
        c.sync()
    assert p1.lobby.claim("p1", p1.instance, "T2")["task"] == "T2"
    assert p2.lobby.claim("p2", p2.instance, "T3")["task"] == "T3"  # 1 counted for this computer so far
    msg = raises(LobbyError, p4.lobby.claim, "p4", p4.instance, "T4")
    assert "limit" in msg, msg
    print("ok  the per-computer limit counts only tasks of the active plan\n")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    setup_askpass()
    t1_normalize()
    t2_overlaps_and_waits()
    t3_clean()
    t4_passphrase()
    t5_two_owners()
    t6_edited_plan()
    t7_pins()
    t8_drafts()
    t9_concurrent_claims()
    t10_claim_rules()
    t11_presence_and_leases()
    t12_malformed()
    t16_path_rules_and_reserved()
    t17_signing_flags_and_errors()
    t18_symlink_on_control_branch()
    t19_dropped_task_does_not_use_limit()
    shutil.rmtree(TMP, ignore_errors=True)
    print("ALL PASSED")


if __name__ == "__main__":
    main()
