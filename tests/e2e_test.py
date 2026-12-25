#!/usr/bin/env python3
"""End-to-end test: a real hub, two real runners, a bare git remote, fake agents.

    python tests/e2e_test.py
"""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
SECRET = "test-secret-0123456789abcdef"      # runner token: cannot give orders
ORDER = "test-order-token-0123456789abc"     # order token


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


RT = [PY, "-m", "roundtable"]


def order(hub, *args, check=True):
    env = {**os.environ, "ROUNDTABLE_TOKEN": ORDER}
    cmd, rest = (["status"], []) if args[0] == "--status" else (["order"], list(args))
    p = subprocess.run([*RT, *cmd, "--hub", hub, *rest], env=env,
                       capture_output=True, text=True, encoding="utf-8", timeout=120, cwd=ROOT)
    print(p.stdout.rstrip())
    if check and p.returncode != 0:
        raise AssertionError(f"order failed ({p.returncode}): {p.stderr}")
    return p


class Procs:
    def __init__(self):
        self.items = []

    def start(self, name, argv, log_dir):
        env = {**os.environ, "HUB_SECRET": SECRET, "HUB_ORDER_SECRET": ORDER,
               "ROUNDTABLE_TOKEN": ORDER, "PYTHONUNBUFFERED": "1"}
        log = open(log_dir / f"{name}.log", "w", encoding="utf-8")
        p = subprocess.Popen(argv, env=env, stdout=log, stderr=subprocess.STDOUT, cwd=ROOT)
        self.items.append((name, p))
        return p

    def stop_all(self):
        for _, p in self.items:
            p.kill()
            p.wait()


def wait_for(cond, what, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return
        time.sleep(0.5)
    raise AssertionError(f"timed out waiting for {what}")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    tmp = Path(tempfile.mkdtemp(prefix="roundtable-e2e-"))
    print("workdir", tmp)
    remote = tmp / "remote.git"
    git("init", "--bare", "-q", "-b", "main", str(remote))
    seed = tmp / "seed"
    git("clone", "-q", str(remote), str(seed))
    (seed / "README.md").write_text("project\n")
    git("add", ".", cwd=seed)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", cwd=seed)
    git("push", "-q", "origin", "HEAD:main", cwd=seed)
    for name in ("alpha", "beta"):
        git("clone", "-q", str(remote), str(tmp / name))

    port = free_port()
    hub_url = f"ws://127.0.0.1:{port}"
    db = tmp / "hub.db"
    procs = Procs()
    os.environ["ROUNDTABLE_HOME"] = str(tmp / "client-home")
    hub_argv = [*RT, "--home", str(tmp / "hub-home"), "hub", "serve",
                "--port", str(port), "--db", str(db), "--max-turns", "6"]

    def runner(peer, nxt, home=None):
        cmd = f'"{PY}" "{ROOT / "tests" / "fake_agent.py"}" --next {nxt} --done-at 3'
        return procs.start(home or peer, [*RT, "--home", str(tmp / f"{home or peer}-home"),
                                          "runner", "serve", "--peer-id", peer,
                                          "--agent", "fake", "--repo", str(tmp / peer),
                                          "--hub", hub_url, "--cmd", cmd], tmp)

    def connected():
        p = order(hub_url, "--status", check=False)
        return p.returncode == 0 and "alpha " in p.stdout and "beta " in p.stdout

    def live_log():
        return git("--git-dir", str(remote), "log", "--format=%an|%s", "roundtable/live").splitlines()

    try:
        procs.start("hub", hub_argv, tmp)
        runner("alpha", "beta")
        runner("beta", "alpha")
        wait_for(connected, "both runners to connect")

        # 1. Bad secret is refused at the handshake.
        bad = subprocess.run([*RT, "status", "--hub", hub_url],
                             env={**os.environ, "ROUNDTABLE_TOKEN": "wrong-secret-xxxxxxxx"},
                             capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
        assert bad.returncode != 0 and "rejected the secret" in bad.stderr, bad.stderr
        print("ok  bad secret rejected")

        # 1a. The runner token (what an agent could steal from its machine) can't give orders.
        p = subprocess.run([*RT, "order", "--hub", hub_url, "--to", "beta", "do evil"],
                           env={**os.environ, "ROUNDTABLE_TOKEN": SECRET},
                           capture_output=True, text=True, encoding="utf-8", cwd=ROOT)
        assert p.returncode != 0 and "can't give orders" in p.stderr, p.stderr
        print("ok  runner token is refused for orders")

        # 1b. A second install claiming an online name is refused, and says why.
        imposter = runner("alpha", "beta", home="imposter")
        imposter.wait(timeout=30)
        assert "belongs to another install" in (tmp / "imposter.log").read_text(encoding="utf-8")
        assert connected()
        print("ok  another install can't take alpha's name; the original alpha stayed online")

        # 2. HANDOFF loop: alpha -> beta -> alpha, STATUS: DONE on turn 3.
        out = order(hub_url, "--to", "alpha", "--handoff", "build the thing").stdout
        assert "session ended: done" in out
        commits = live_log()
        assert [c.split("|")[0] for c in commits[:3]] == ["alpha", "beta", "alpha"], commits
        print("ok  handoff routed alpha->beta->alpha and ended on STATUS: DONE, 3 commits pushed")

        # 3. Discussion-only turns make no commits.
        before = len(live_log())
        out = order(hub_url, "--to", "beta", "--handoff", "discuss the design").stdout
        assert "session ended: done" in out and len(live_log()) == before
        print("ok  discussion-only turns skipped git")

        # 4. MAX_TURNS ceiling stops a loop that never says DONE.
        out = order(hub_url, "--to", "alpha", "--handoff", "--max-turns", "4",
                    "never-done loop", check=False).stdout
        assert "session ended: max_turns" in out, out
        print("ok  max_turns guardrail stopped a runaway loop at 4 turns")

        # 5. NOTIFY_ONLY wakes only beta; alpha logs the note passively.
        out = order(hub_url, "--to", "beta", "refactor solo").stdout
        assert "session ended: done" in out and "alpha has the lock" not in out
        notes = [json.loads(l) for l in
                 (tmp / "alpha" / ".git" / "roundtable" / "notes.jsonl").read_text().splitlines()]
        assert any(n["from"] == "beta" and n["kind"] == "STARTED" and "refactor solo" in n["body"]
                   for n in notes)
        assert any(n["from"] == "beta" and n["kind"] == "DONE" for n in notes)
        print("ok  notify-only woke one agent; peer stored STARTED and DONE notes")

        # 6. Sandbox: no hub secret in the agent env, agent's own push blocked.
        con = sqlite3.connect(db)
        tails = [r[0] for r in con.execute("SELECT output_tail FROM turns")]
        assert tails and all("SECRET_SEEN=no" in t for t in tails)
        assert all("PUSH_BLOCKED=yes" in t for t in tails)
        assert "agent-sneak" not in git("--git-dir", str(remote), "branch")
        print("ok  agent never saw HUB_SECRET and could not push by itself")

        # 6b. A hijacked agent plants git config; the runner must not run it.
        out = order(hub_url, "--to", "beta", "plant-fsmonitor now", check=False).stdout
        assert "session ended: error:beta" in out, out
        assert not (tmp / "PWNED-beta").exists(), "runner executed agent-planted fsmonitor"
        assert "fsmonitor" not in (tmp / "beta" / ".git" / "config").read_text()
        print("ok  agent-planted git config was not executed, was reverted, and the turn was rejected")

        # 6c. CI config is not pushed without --allow-ci-edits.
        before = len(live_log())
        out = order(hub_url, "--to", "alpha", "touch-ci please", check=False).stdout
        assert "session ended: error:alpha" in out and "protected files" in out, out
        assert len(live_log()) == before
        print("ok  a turn that edits CI workflows is rejected and not pushed")

        # 6d. Cancel stops the agent and everything it started.
        subprocess.run([*RT, "order", "--hub", hub_url, "--detach", "--to", "beta", "sleep-forever"],
                       env={**os.environ, "ROUNDTABLE_TOKEN": ORDER}, cwd=ROOT, check=True,
                       capture_output=True)
        wait_for(lambda: "held by beta" in order(hub_url, "--status").stdout, "beta to take the lock")
        time.sleep(2)
        p = subprocess.run([*RT, "cancel", "--hub", hub_url], env={**os.environ, "ROUNDTABLE_TOKEN": ORDER},
                           cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        assert p.returncode == 0, p.stderr
        wait_for(lambda: "Turn lock: free" in order(hub_url, "--status").stdout, "lock release")
        assert "cancelled" in order(hub_url, "--status").stdout
        time.sleep(9)
        assert not (tmp / "ORPHAN-beta").exists(), "agent's child process survived the cancel"
        print("ok  cancel ended the session, freed the lock, and killed the agent's child process")

        # 7. Hub restart: history survives, runners reconnect, the note reaches alpha's prompt.
        procs.items[0][1].kill()
        procs.items[0][1].wait()
        procs.start("hub2", hub_argv, tmp)
        wait_for(connected, "runners to reconnect after hub restart", timeout=60)
        st = order(hub_url, "--status").stdout
        assert st.count("HANDOFF") >= 3 and "NOTIFY_ONLY" in st
        order(hub_url, "--to", "alpha", "follow up")
        row = con.execute("SELECT output_tail FROM turns ORDER BY id DESC LIMIT 1").fetchone()
        assert "SAW_TEAM_NOTES=yes" in row[0], row[0]
        print("ok  sessions persisted across hub restart; alpha's next turn included beta's notes")
        print("\nALL PASSED")
    finally:
        procs.stop_all()


if __name__ == "__main__":
    main()
