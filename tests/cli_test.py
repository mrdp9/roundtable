#!/usr/bin/env python3
"""User-flow test of the installed `roundtable` CLI.

    python tests/cli_test.py                      # pip-installs into a temp venv, background processes
    python tests/cli_test.py --rt ~/.local/bin/roundtable --services   # an installed CLI, real services

Everything runs against a throwaway bare git repo and a private ROUNDTABLE_HOME.
"""
import argparse
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def sh(argv, check=True, **kw):
    p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", **kw)
    out = (p.stdout or "") + (p.stderr or "")
    print(f"$ {' '.join(map(str, argv[1:]))[:110]}\n{out.rstrip()}\n")
    if check and p.returncode != 0:
        raise AssertionError(f"exit {p.returncode}")
    return p.returncode, out


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--rt", help="path to an installed roundtable command")
    ap.add_argument("--services", action="store_true", help="use real systemd/Task Scheduler services")
    a = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="roundtable-cli-"))
    if a.rt:
        rt = [a.rt]
    else:
        subprocess.run([sys.executable, "-m", "venv", str(tmp / "venv")], check=True)
        vpy = tmp / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        subprocess.run([str(vpy), "-m", "pip", "install", "-q", str(ROOT)], check=True)
        rt = [str(vpy), "-m", "roundtable"]
        print("installed package into", tmp / "venv")
    os.environ["ROUNDTABLE_HOME"] = str(tmp / "home")
    os.environ["ROUNDTABLE_NO_PROMPT"] = "1"
    os.environ["ROUNDTABLE_POLL"] = "2"
    svc = [] if a.services else ["--no-service"]

    remote = tmp / "project.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    seed = tmp / "seed"
    subprocess.run(["git", "clone", "-q", str(remote), str(seed)], check=True, capture_output=True)
    (seed / "README.md").write_text("hi\n")
    for cmd in (["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
                ["push", "-q", "origin", "HEAD:main"]):
        subprocess.run(["git", *cmd], cwd=seed, check=True, capture_output=True)

    try:
        _, out = sh([*rt, "--version"])
        _, out = sh([*rt, "init", "--repo", str(remote)])
        assert "Team created" in out and "roundtable join rt2_" in out
        print("ok  init created the team and printed a join code\n")

        _, out = sh([*rt, "invite"])
        code = re.search(r"rt2_\S+", out).group(0)
        rc, out = sh([*rt, "join", "rt2_garbage"], check=False)
        assert rc != 0 and "join code" in out
        print("ok  invite prints the code again; a bad code gets a clear error\n")

        agent_cmd = (subprocess.list2cmdline if os.name == "nt" else shlex.join)(
            [sys.executable, str(ROOT / "tests" / "fake_agent.py"), "--next", "nobody", "--done-at", "1"])
        _, out = sh([*rt, "join", code, "--agent", "fake", "--cmd", agent_cmd,
                     "--dir", str(tmp / "work"), *svc])
        peer = re.search(r"Joined as (\S+)", out).group(1)
        print(f"ok  join cloned the project and started '{peer}'\n")

        _, out = sh([*rt, "status"])
        assert f"This machine: {peer} (running)" in out and f"● {peer}" in out

        _, out = sh([*rt, "order", "--to", peer, "add", "a", "file"])
        assert "session ended: done" in out
        log = subprocess.run(["git", "--git-dir", str(remote), "log", "--format=%an %s",
                              "roundtable/live"], capture_output=True, text=True).stdout
        assert log.startswith(peer), log
        print("ok  order ran on the agent and its commit reached the shared branch\n")

        # An agent plants a hook in its working copy; doctor's git checks must not run it.
        marker = (tmp / "HOOK-RAN").as_posix()
        hook = tmp / "work" / ".git" / "hooks" / "pre-push"
        hook.write_text(f"#!/bin/sh\necho ran > '{marker}'\n", newline="\n")
        hook.chmod(0o755)
        _, out = sh([*rt, "doctor"])
        assert "all good" in out
        assert not (tmp / "HOOK-RAN").exists(), "doctor ran an agent-planted git hook"
        print("ok  doctor reports all good and did not run a planted git hook\n")

        sh([*rt, "restart"])
        _, out = sh([*rt, "order", "--to", peer, "after", "restart"])
        assert "session ended: done" in out
        print("ok  after restart the runner takes orders again\n")

        _, out = sh([*rt, "stop"])
        rc, out = sh([*rt, "doctor"], check=False)
        assert rc != 0 and "roundtable start" in out
        print("ok  doctor notices a stopped runner and says how to fix it\n")
    finally:
        sh([*rt, "uninstall", "--yes", "--purge"], check=False)
    assert not (tmp / "home" / "config.json").exists()
    if a.services and sys.platform.startswith("linux"):
        left = subprocess.run(["systemctl", "--user", "list-units", "roundtable-*", "--no-legend"],
                              capture_output=True, text=True).stdout.strip()
        assert not left, left
    print("ok  uninstall removed services and config\n\nALL PASSED")


if __name__ == "__main__":
    main()
