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
import socket
import subprocess
import sys
import tempfile
import time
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
    svc = [] if a.services else ["--no-service"]

    remote = tmp / "project.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    seed = tmp / "seed"
    subprocess.run(["git", "clone", "-q", str(remote), str(seed)], check=True, capture_output=True)
    (seed / "README.md").write_text("hi\n")
    for cmd in (["add", "."], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
                ["push", "-q", "origin", "HEAD:main"]):
        subprocess.run(["git", *cmd], cwd=seed, check=True, capture_output=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    try:
        _, out = sh([*rt, "--version"])
        _, out = sh([*rt, "hub", "init", "--repo", str(remote), "--bind", "127.0.0.1",
                     "--port", str(port), *svc])
        assert "Hub running" in out and "roundtable join rt1_" in out
        print("ok  hub init started the hub and printed an invite\n")

        _, out = sh([*rt, "hub", "invite"])
        code = re.search(r"rt1_\S+", out).group(0)

        _, out = sh([*rt, "hub", "invite", "--runner-only"])
        sys.path.insert(0, str(ROOT))
        from roundtable import invite
        assert "ORDER_TOKEN" in invite.decode(code)
        assert "ORDER_TOKEN" not in invite.decode(re.search(r"rt1_\S+", out).group(0))
        print("ok  full invite carries the order token; runner-only invite does not\n")

        rc, out = sh([*rt, "join", "rt1_garbage"], check=False)
        assert rc != 0 and "invite" in out
        print("ok  a bad invite code gets a clear error\n")

        agent_cmd = (subprocess.list2cmdline if os.name == "nt" else shlex.join)(
            [sys.executable, str(ROOT / "tests" / "fake_agent.py"), "--next", "nobody", "--done-at", "1"])
        _, out = sh([*rt, "join", code, "--agent", "fake", "--cmd", agent_cmd,
                     "--dir", str(tmp / "work"), *svc])
        peer = re.search(r"Joined as (\S+)", out).group(1)
        print(f"ok  join cloned the project and brought '{peer}' online\n")

        _, out = sh([*rt, "status"])
        assert "hub (running)" in out and f"runner {peer} (running)" in out and peer in out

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
        deadline = time.time() + 30
        while time.time() < deadline:
            rc, out = sh([*rt, "status"], check=False)
            if rc == 0 and f"● {peer}" in out:
                break
            time.sleep(2)
        else:
            raise AssertionError("runner did not come back after restart")
        print("ok  restart brought hub and runner back\n")

        _, out = sh([*rt, "stop"])
        rc, out = sh([*rt, "doctor"], check=False)
        assert rc != 0 and "roundtable start" in out
        print("ok  doctor notices stopped services and says how to fix it\n")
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
