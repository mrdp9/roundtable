#!/usr/bin/env python3
"""Unit tests for pure logic and service command sequences. No real services are started.

    python tests/unit_test.py
"""
import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["ROUNDTABLE_HOME"] = tempfile.mkdtemp(prefix="roundtable-unit-")

from roundtable import cli, service  # noqa: E402


def completed(code=0, out="", err=""):
    return subprocess.CompletedProcess([], code, out, err)


def test_systemd_escaping():
    argv = ["/opt/a$b%c/python", "-m", "x"]
    with mock.patch.object(service, "serve_argv", return_value=argv), \
            mock.patch.dict(os.environ, {"PATH": "/p%q$r"}):
        unit = service._systemd_unit("runner")
    assert 'ExecStart="/opt/a$$b%%c/python" "-m" "x"' in unit, unit
    assert 'Environment="PATH=/p%%q$r"' in unit, unit
    assert "$$r" not in unit.split("Environment=")[1], unit
    print("ok  systemd unit escapes % and $ in ExecStart, and % (not $) in Environment\n")


def test_launchd_plist_round_trip():
    with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
        d = service._launchd_plist("runner")
    back = plistlib.loads(plistlib.dumps(d))
    assert back == d, back
    assert back["KeepAlive"] is True and back["RunAtLoad"] is True
    assert back["EnvironmentVariables"]["PATH"] == "/usr/bin:/bin"
    assert back["Label"] == "com.roundtable.runner"
    assert back["StandardErrorPath"].endswith("runner-launchd.log")
    print("ok  launchd plist survives a plistlib round trip, with KeepAlive and PATH\n")


def test_launchd_install_stop_remove_order():
    home = Path(tempfile.mkdtemp(prefix="roundtable-home-"))
    calls = []

    def fake_run(argv, **kw):
        if argv[0] != "launchctl":  # config's icacls on Windows
            return completed(0)
        calls.append(argv)
        # The first bootstrap fails (bootout is still finishing), the second succeeds.
        if argv[1] == "bootstrap" and sum(1 for c in calls if c[1] == "bootstrap") == 1:
            return completed(5, "", "Bootstrap failed: 5")
        return completed(0)

    with mock.patch("os.getuid", return_value=501, create=True), \
            mock.patch("pathlib.Path.home", return_value=home), \
            mock.patch.object(service.time, "sleep") as sleep, \
            mock.patch.object(service.subprocess, "run", side_effect=fake_run):
        service.install("runner", "launchd")
        subs = [c[1] for c in calls]
        assert subs == ["bootout", "enable", "bootstrap", "bootstrap"], subs
        assert calls[0][2] == "gui/501/com.roundtable.runner", calls[0]
        assert calls[-1][:3] == ["launchctl", "bootstrap", "gui/501"], calls[-1]
        assert sleep.call_count == 1
        plist = home / "Library" / "LaunchAgents" / "com.roundtable.runner.plist"
        assert plist.exists()
        assert plistlib.loads(plist.read_bytes())["Label"] == "com.roundtable.runner"

        # stop: unload before the pid is killed, so KeepAlive cannot restart it
        order = []
        calls.clear()
        with mock.patch.object(service, "running_pid", return_value=4242), \
                mock.patch.object(service, "_kill", side_effect=lambda pid: order.append("kill")):
            service.stop("runner")
        assert calls[0][1] == "bootout", calls
        assert order == ["kill"]

        calls.clear()
        service.remove("runner")
        assert not plist.exists()
        assert any(c[1] == "bootout" for c in calls), calls
    print("ok  launchd install retries bootstrap; stop unloads before killing; remove deletes the plist\n")


def test_name_free():
    inst = "mine"
    team = {"alice": {"instance": "other"}, "Bob": {"instance": "mine"}, "carol": {"instance": "x"}}
    cases = [
        ("dave", True, "free"),
        ("Bob", True, "same install, exact"),
        ("alice", False, "other install, exact"),
        ("bob", False, "different case, same install"),
        ("CAROL", False, "different case, other install"),
    ]
    for name, want, label in cases:
        got = cli.name_free(name, team, inst)
        assert got == want, f"{label}: {name} -> {got}"
    print("ok  name_free: free, same/other install exact, and case-only clashes\n")


def test_doctor_finds_quoted_agent_path():
    d = Path(tempfile.mkdtemp(prefix="roundtable agent dir "))
    exe = d / "my agent.exe"
    exe.write_text("")
    cmd = f'"{exe}" --flag {{prompt}}'
    found = cli.agent_exe({"cmd": cmd, "agent": "custom"})
    assert found == str(exe), found
    assert Path(found).exists()
    assert cli.agent_exe({"agent": "claude"}) == "claude"
    print("ok  doctor reads the agent program from a quoted path containing spaces\n")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    test_systemd_escaping()
    test_launchd_plist_round_trip()
    test_launchd_install_stop_remove_order()
    test_name_free()
    test_doctor_finds_quoted_agent_path()
    print("ALL PASSED")


if __name__ == "__main__":
    main()
