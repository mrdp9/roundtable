#!/usr/bin/env python3
"""End-to-end test: no server. Two runners and a client coordinate only through a
bare git remote (standing in for GitHub), with stand-in agents.

    python tests/e2e_test.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
RT = [PY, "-m", "roundtable"]


def git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout.strip()


def wait_for(cond, what, timeout=60):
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
    os.environ["ROUNDTABLE_POLL"] = "1"
    os.environ["ROUNDTABLE_NO_PROMPT"] = "1"
    remote = tmp / "remote.git"
    git("init", "--bare", "-q", "-b", "main", str(remote))
    seed = tmp / "seed"
    git("clone", "-q", str(remote), str(seed))
    (seed / "README.md").write_text("project\n")
    git("add", ".", cwd=seed)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init", cwd=seed)
    git("push", "-q", "origin", "HEAD:main", cwd=seed)

    def rt(home, *args, check=True, timeout=180):
        p = subprocess.run([*RT, "--home", str(tmp / f"{home}-home"), *args], capture_output=True,
                           text=True, encoding="utf-8", timeout=timeout, cwd=ROOT)
        if check and p.returncode != 0:
            raise AssertionError(f"{args[0]} failed ({p.returncode}):\n{p.stdout}\n{p.stderr}")
        return p

    def order(*args, check=True):
        p = rt("boss", "order", *args, check=check)
        print("   " + p.stdout.rstrip().replace("\n", "\n   "))
        return p

    def sid_of(out):
        return re.search(r"session (\S+):", out).group(1)

    def control_file(path):
        return git("--git-dir", str(remote), "show", f"roundtable/control:{path}")

    def result(sid, n):
        return json.loads(control_file(f"sessions/{sid}/turn-{n:02d}-result.json"))

    def reply(sid, n):
        return control_file(f"sessions/{sid}/turn-{n:02d}-reply.md")

    def live_log():
        return git("--git-dir", str(remote), "log", "--format=%an|%s", "roundtable/live").splitlines()

    def status():
        return rt("boss", "status").stdout

    joined = []
    try:
        # 0. Start a team; the join code carries only the repo address.
        out = rt("boss", "init", "--repo", str(remote), "--max-turns", "6").stdout
        code = re.search(r"roundtable join (rt2_\S+)", out).group(1)
        sys.path.insert(0, str(ROOT))
        from roundtable import invite
        assert invite.decode(code) == str(remote)
        print("ok  init created the team; the join code holds only the repo address")

        for peer, nxt in (("alpha", "beta"), ("beta", "alpha")):
            cmd = f'"{PY}" "{ROOT / "tests" / "fake_agent.py"}" --next {nxt} --done-at 3'
            rt(peer, "join", code, "--agent", "fake", "--peer-id", peer, "--cmd", cmd,
               "--dir", str(tmp / peer), "--no-service")
            joined.append(peer)
        assert "alpha" in status() and "beta" in status()
        print("ok  alpha and beta joined with the code")

        # 1. Another install can't take a teammate's name.
        p = rt("imposter", "join", code, "--agent", "fake", "--peer-id", "alpha",
               "--cmd", "x", "--dir", str(tmp / "imposter"), "--no-service", check=False)
        assert p.returncode != 0 and "another teammate's agent" in p.stderr, p.stderr
        print("ok  another install can't take alpha's name")

        # 2. HANDOFF loop: alpha -> beta -> alpha, STATUS: DONE on turn 3; conversation kept.
        out = order("--to", "alpha", "--handoff", "build the thing").stdout
        assert "session ended: done" in out, out
        sid = sid_of(out)
        commits = live_log()
        assert [c.split("|")[0] for c in commits[:3]] == ["alpha", "beta", "alpha"], commits
        assert "SUMMARY: beta handled turn 2" in reply(sid, 2)
        assert "build the thing" in control_file(f"sessions/{sid}/turn-01-prompt.md")
        assert result(sid, 3)["status"] == "DONE"
        print("ok  handoff alpha->beta->alpha ended on DONE; 3 commits; prompts and replies in the repo")

        # 3. Discussion-only turns make no commits.
        before = len(live_log())
        out = order("--to", "beta", "--handoff", "discuss the design").stdout
        assert "session ended: done" in out and len(live_log()) == before
        print("ok  discussion-only turns skipped git")

        # 4. The turn limit stops a loop that never says DONE.
        out = order("--to", "alpha", "--handoff", "--max-turns", "4", "never-done loop",
                    check=False).stdout
        assert "session ended: max_turns" in out, out
        print("ok  max_turns stopped a runaway loop at 4 turns")

        # 5. Solo order: only beta works; alpha later sees it in its team notes.
        out = order("--to", "beta", "refactor solo").stdout
        assert "session ended: done" in out and "turn 2" not in out
        out = order("--to", "alpha", "follow up").stdout
        assert "SAW_TEAM_NOTES=yes" in reply(sid_of(out), 1)
        assert "refactor solo" in control_file(f"sessions/{sid_of(out)}/turn-01-prompt.md")
        print("ok  solo order woke one agent; the other got it as a team note next turn")

        # 6. Sandbox: no ROUNDTABLE_* in the agent env; the agent's own push is blocked.
        assert "SECRET_SEEN=no" in reply(sid, 1) and "PUSH_BLOCKED=yes" in reply(sid, 1)
        assert "agent-sneak" not in git("--git-dir", str(remote), "branch")
        print("ok  agent saw no Roundtable settings and could not push by itself")

        # 6b. A hijacked agent plants git config; the runner must not run it.
        out = order("--to", "beta", "plant-fsmonitor now", check=False).stdout
        assert "session ended: error:beta" in out, out
        assert not (tmp / "PWNED-beta").exists(), "runner executed agent-planted fsmonitor"
        assert "fsmonitor" not in (tmp / "beta" / ".git" / "config").read_text()
        print("ok  agent-planted git config was not executed, was reverted, and the turn rejected")

        # 6c. CI config is not pushed without --allow-ci-edits.
        before = len(live_log())
        out = order("--to", "alpha", "touch-ci please", check=False).stdout
        assert "session ended: error:alpha" in out and "protected files" in out, out
        assert len(live_log()) == before
        print("ok  a turn that edits CI workflows is rejected and not pushed")

        # 7. One turn at a time across the team, even for orders placed at the same moment.
        a = subprocess.Popen([*RT, "--home", str(tmp / "boss-home"), "order", "--to", "alpha",
                              "discuss A"], cwd=ROOT, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        b = subprocess.Popen([*RT, "--home", str(tmp / "boss-home"), "order", "--to", "beta",
                              "discuss B"], cwd=ROOT, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        ra, rb = [result(sid_of(p.communicate(timeout=180)[0]), 1) for p in (a, b)]
        first, second = sorted((ra, rb), key=lambda r: r["started"])
        assert first["finished"] <= second["started"], (ra, rb)
        print("ok  two simultaneous orders ran one after the other (git push is the lock)")

        # 8. Cancel stops the agent and everything it started.
        rt("boss", "order", "--detach", "--to", "beta", "sleep-forever")
        wait_for(lambda: "held by beta" in status(), "beta to take the lock")
        time.sleep(2)
        rt("boss", "cancel")
        wait_for(lambda: "Turn lock: free" in status(), "lock release")
        assert "cancelled" in status()
        time.sleep(9)
        assert not (tmp / "ORPHAN-beta").exists(), "agent's child process survived the cancel"
        print("ok  cancel ended the session, freed the lock, and killed the agent's child process")

        # 9. A runner that dies mid-turn closes that turn when it comes back.
        out = rt("boss", "order", "--detach", "--to", "alpha", "sleep-forever").stdout
        wait_for(lambda: "held by alpha" in status(), "alpha to take the lock")
        rt("alpha", "stop")
        rt("alpha", "start")
        wait_for(lambda: "Turn lock: free" in status(), "alpha to recover its lock", timeout=90)
        r = result(sid_of(out), 1)
        assert r["status"] == "ERROR" and "stopped during this turn" in r["summary"], r
        print("ok  a restarted runner recorded its interrupted turn as failed and freed the lock")
        print("\nALL PASSED")
    finally:
        for peer in joined:
            rt(peer, "stop", check=False)


if __name__ == "__main__":
    main()
