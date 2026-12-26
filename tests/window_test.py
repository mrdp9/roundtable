#!/usr/bin/env python3
"""Tests for roundtable/window.py. No real terminal is opened: Popen, which and the platform are mocked.

    python tests/window_test.py
"""
import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["ROUNDTABLE_HOME"] = tempfile.mkdtemp(prefix="round table it's ")

from roundtable import control, window  # noqa: E402
from roundtable.runner import SESSION_ENV  # noqa: E402

HEX = "0123456789abcdef"
FLAGS_KEYS = ("ROUNDTABLE_NO_PROMPT", "SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "SSH_CONNECTION",
              "DISPLAY", "WAYLAND_DISPLAY", "ROUNDTABLE_TEST_NO_WINDOW", *SESSION_ENV)
LINUX_TERMINALS = [("gnome-terminal", ["--"]), ("ptyxis", ["--"]), ("kgx", ["--"]), ("konsole", ["-e"]),
                   ("xfce4-terminal", ["-x"]), ("kitty", []), ("alacritty", ["-e"]), ("foot", []),
                   ("x-terminal-emulator", ["-e"]), ("xterm", ["-e"])]


@contextlib.contextmanager
def isolated(**env):
    """Restore os.environ and window.in_window when the check ends."""
    saved_env, saved_flag = dict(os.environ), window.in_window
    try:
        for k in FLAGS_KEYS:
            os.environ.pop(k, None)
        os.environ.update(env)
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
        window.in_window = saved_flag


def platform(name):
    return mock.patch.object(sys, "platform", name)


def proc(rc=0):
    p = mock.MagicMock()
    p.wait.return_value = rc
    return p


def which_only(*names):
    return lambda n: f"/usr/bin/{n}" if n in names else None


def stream(tty):
    s = mock.MagicMock()
    s.isatty.return_value = tty
    return s


def write_raw(rid, text):
    d = window._window_dir()
    d.mkdir(mode=0o700, exist_ok=True)
    (d / f"{rid}.json").write_text(text, encoding="utf-8")
    return d / f"{rid}.json"


def test_windows_argv():
    with isolated(ROUNDTABLE_NO_PROMPT="1"), platform("win32"), \
            mock.patch.object(sys, "executable", "C:\\Program Files\\Python\\pythonw.exe"), \
            mock.patch.object(window.subprocess, "Popen", return_value=proc()) as popen:
        assert window.open_window(HEX) is True
        assert popen.call_count == 1, popen.call_args_list
        argv = popen.call_args.args[0]
        home = str(window.config.home())
        assert argv == ["C:\\Program Files\\Python\\python.exe", "-m", "roundtable", "--home", home,
                        "lobby", "window", HEX], argv
        kw = popen.call_args.kwargs
        assert kw["creationflags"] == 0x10 | 0x01000000, kw
        assert not {"stdin", "stdout", "stderr"} & set(kw), kw
        assert "ROUNDTABLE_NO_PROMPT" not in kw["env"]
    print("ok  Windows opens a console with python.exe (not pythonw), breakaway flag, no redirected stdio\n")


def test_windows_retry_without_breakaway():
    with isolated(), platform("win32"), \
            mock.patch.object(window.subprocess, "Popen", side_effect=[OSError("job"), proc()]) as popen:
        assert window.open_window(HEX) is True
        assert popen.call_count == 2, popen.call_args_list
        assert popen.call_args_list[0].kwargs["creationflags"] == 0x10 | 0x01000000
        assert popen.call_args_list[1].kwargs["creationflags"] == 0x10
    with isolated(), platform("win32"), \
            mock.patch.object(window.subprocess, "Popen", side_effect=OSError("no")) as popen:
        assert window.open_window(HEX) is False
        assert popen.call_count == 2
    print("ok  Windows retries without breakaway after OSError, and gives False if both fail\n")


def test_windows_and_mac_refuse_ssh():
    for name in ("win32", "darwin"):
        with isolated(SSH_CONNECTION="1.2.3.4 5 6.7.8.9 22"), platform(name), \
                mock.patch.object(window.subprocess, "Popen") as popen:
            assert window.open_window(HEX) is False
            assert popen.call_count == 0
    print("ok  SSH_CONNECTION on Windows and macOS: no window, nothing started\n")


def test_mac_argv():
    # A home path with spaces, a double quote and a backslash, given directly as the argv.
    argv = ["/usr/bin/python3", "-m", "roundtable", "--home", '/Users/me/My "Round" \\dir', "lobby", "window", HEX]
    shell_line = "/usr/bin/python3 -m roundtable --home '/Users/me/My \"Round\" \\dir' lobby window " + HEX
    assert shlex.join(argv) == shell_line
    applescript = r'''do script "/usr/bin/python3 -m roundtable --home '/Users/me/My \"Round\" \\dir' lobby window 0123456789abcdef"'''
    with isolated(), platform("darwin"), mock.patch.object(window, "command", return_value=argv), \
            mock.patch.object(window.subprocess, "Popen", return_value=proc(0)) as popen:
        assert window.open_window(HEX) is True
        assert popen.call_args.args[0] == ["osascript", "-e", 'tell application "Terminal"', "-e", applescript,
                                           "-e", "activate", "-e", "end tell"], popen.call_args.args[0]
        assert "ROUNDTABLE_NO_PROMPT" not in popen.call_args.kwargs["env"]
    with isolated(), platform("darwin"), mock.patch.object(window, "command", return_value=argv), \
            mock.patch.object(window.subprocess, "Popen", return_value=proc(1)):
        assert window.open_window(HEX) is False, "osascript that fails means no window"
    print("ok  macOS: osascript argv escapes backslash and double quote for AppleScript; failure gives False\n")


def test_linux_each_terminal():
    cmd = window.command(HEX)
    for name, flags in LINUX_TERMINALS:
        with isolated(DISPLAY=":0"), platform("linux"), \
                mock.patch.object(window.shutil, "which", side_effect=which_only(name)), \
                mock.patch.object(window.subprocess, "Popen", return_value=proc(0)) as popen:
            assert window.open_window(HEX) is True, name
            assert popen.call_count == 1, name
            assert popen.call_args.args[0] == [name, *flags, *cmd], (name, popen.call_args.args[0])
            assert popen.call_args.kwargs["start_new_session"] is True
            assert popen.call_args.kwargs["stdout"] == subprocess.DEVNULL
    with isolated(WAYLAND_DISPLAY="wayland-0"), platform("linux"), \
            mock.patch.object(window.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}"), \
            mock.patch.object(window.subprocess, "Popen", return_value=proc(0)) as popen:
        assert window.open_window(HEX) is True
        assert popen.call_args.args[0][0] == "gnome-terminal", "first installed terminal wins"
    print("ok  Linux: every terminal gets its exact argv, in its own session; Wayland counts as a display\n")


def test_linux_falls_through():
    cmd = window.command(HEX)
    with isolated(DISPLAY=":0"), platform("linux"), \
            mock.patch.object(window.shutil, "which", side_effect=which_only("gnome-terminal", "xterm")), \
            mock.patch.object(window.subprocess, "Popen", side_effect=[proc(1), proc(0)]) as popen:
        assert window.open_window(HEX) is True
        assert [c.args[0] for c in popen.call_args_list] == [["gnome-terminal", "--", *cmd], ["xterm", "-e", *cmd]]
    with isolated(DISPLAY=":0"), platform("linux"), \
            mock.patch.object(window.shutil, "which", side_effect=which_only("gnome-terminal", "xterm")), \
            mock.patch.object(window.subprocess, "Popen", side_effect=[OSError("gone"), proc(0)]) as popen:
        assert window.open_window(HEX) is True
        assert popen.call_count == 2
    with isolated(DISPLAY=":0"), platform("linux"), \
            mock.patch.object(window.shutil, "which", side_effect=which_only("gnome-terminal", "xterm")), \
            mock.patch.object(window.subprocess, "Popen", side_effect=[proc(1), proc(2)]) as popen:
        assert window.open_window(HEX) is False
        assert popen.call_count == 2
    still_running = proc()
    still_running.wait.side_effect = subprocess.TimeoutExpired("xterm", 1)
    with isolated(DISPLAY=":0"), platform("linux"), \
            mock.patch.object(window.shutil, "which", side_effect=which_only("xterm")), \
            mock.patch.object(window.subprocess, "Popen", return_value=still_running):
        assert window.open_window(HEX) is True, "a terminal still running after 1 second counts as open"
    print("ok  Linux: a terminal that fails at once is skipped for the next one; all failing gives False\n")


def test_linux_no_display():
    old = window._window_dir() / f"{'f' * 16}.json"
    old.parent.mkdir(mode=0o700, exist_ok=True)
    old.write_text("{}", encoding="utf-8")
    os.utime(old, (time.time() - window.MAX_AGE - 60,) * 2)
    with isolated(), platform("linux"), \
            mock.patch.object(window.shutil, "which", side_effect=lambda n: f"/usr/bin/{n}"), \
            mock.patch.object(window.subprocess, "Popen") as popen:
        assert window.open_window(HEX) is False
        assert popen.call_count == 0
    assert not old.exists(), "open_window drops requests older than an hour"
    print("ok  Linux with no DISPLAY or WAYLAND_DISPLAY: no window, nothing started; old requests dropped\n")


def test_test_flag_blocks_every_system():
    for name in ("linux", "win32", "darwin"):
        with isolated(ROUNDTABLE_TEST_NO_WINDOW="1", DISPLAY=":0"), platform(name), \
                mock.patch.object(window.subprocess, "Popen") as popen:
            assert window.open_window(HEX) is False
            assert popen.call_count == 0
    print("ok  ROUNDTABLE_TEST_NO_WINDOW: open_window returns False on every system\n")


def test_command_python_and_argv():
    with isolated(), platform("win32"), \
            mock.patch.object(sys, "executable", "C:\\Program Files\\Python\\pythonw.exe"):
        assert window.command(HEX)[0] == "C:\\Program Files\\Python\\python.exe"
    with isolated(), platform("linux"), mock.patch.object(sys, "executable", "/usr/bin/python3"):
        assert window.command(HEX) == ["/usr/bin/python3", "-m", "roundtable", "--home",
                                       str(window.config.home()), "lobby", "window", HEX]
    print("ok  command(): python.exe on Windows even under pythonw, and the exact module argv\n")


def test_can_ask_truth_table():
    def check(expect, tty=(True, True, True), **env):
        with isolated(**env), mock.patch.object(sys, "stdin", stream(tty[0])), \
                mock.patch.object(sys, "stdout", stream(tty[1])), mock.patch.object(sys, "stderr", stream(tty[2])):
            assert window.can_ask() is expect, (expect, tty, env)

    check(True)
    check(False, tty=(True, False, True))  # stdout piped
    check(False, tty=(True, True, False))
    check(False, tty=(False, True, True))
    check(False, ROUNDTABLE_NO_PROMPT="")
    check(False, CLAUDECODE="1")
    check(True, SSH_ASKPASS="/bin/askpass", SSH_ASKPASS_REQUIRE="force", tty=(False, False, False))
    check(False, SSH_ASKPASS_REQUIRE="force", tty=(False, False, False))
    check(False, SSH_ASKPASS="/bin/askpass", tty=(False, False, False))
    print("ok  can_ask: all three streams must be terminals, env opt-outs and session variables refuse\n")


def test_typed():
    with isolated(), mock.patch.object(sys, "stdin", stream(True)), mock.patch.object(sys, "stdout", stream(True)), \
            mock.patch.object(sys, "stderr", stream(True)):
        with mock.patch("builtins.input", return_value=" yes "):
            assert window.typed("yes", "p") is True
        with mock.patch("builtins.input", return_value="Yes"):
            assert window.typed("yes", "p") is False
        with mock.patch("builtins.input", return_value="yesno"):
            assert window.typed("yes", "p") is False
        with mock.patch("builtins.input", side_effect=EOFError):
            assert window.typed("yes", "p") is False
    with isolated(), mock.patch.object(sys, "stdin", stream(False)), mock.patch.object(sys, "stdout", stream(True)), \
            mock.patch.object(sys, "stderr", stream(True)), mock.patch("builtins.input", return_value="yes") as inp:
        assert window.typed("yes", "p") is False
        assert inp.call_count == 0, "no input is read without a person"
    print("ok  typed: only the exact word (spaces stripped); EOF and no person refuse\n")


def test_paste_text_quoting():
    home = str(window.config.home())
    with isolated(), platform("linux"), mock.patch.object(sys, "executable", "/usr/bin/python3"):
        text = window.paste_text(HEX)
    line = f"  /usr/bin/python3 -m roundtable --home {shlex.quote(home)} lobby window {HEX}"
    assert text.splitlines()[-1] == line, text
    assert "it'\"'\"'s" in text, text
    with isolated(), platform("win32"), mock.patch.object(sys, "executable", "C:\\Program Files\\Python\\pythonw.exe"):
        text = window.paste_text(HEX)
    ps = ("  PowerShell:     & 'C:\\Program Files\\Python\\python.exe' '-m' 'roundtable' '--home' '"
          + home.replace("'", "''") + "' 'lobby' 'window' '" + HEX + "'")
    cmd = ('  Command Prompt: "C:\\Program Files\\Python\\python.exe" -m roundtable --home "' + home
           + '" lobby window ' + HEX)
    assert ps in text.splitlines(), text
    assert cmd in text.splitlines(), text
    print("ok  paste_text quotes a path with spaces and a single quote, for shells on Unix and on Windows\n")


def test_create_request():
    ids = [window.create_request(["lobby", "start", "--goal", "x"]), window.create_request(["lobby", "own"])]
    assert ids[0] != ids[1]
    for rid in ids:
        assert window.REQUEST_ID.fullmatch(rid), rid
        p = window._window_dir() / f"{rid}.json"
        assert set(json.loads(p.read_text(encoding="utf-8"))) == {"args"}, p
        if os.name != "nt":
            assert p.stat().st_mode & 0o777 == 0o600, oct(p.stat().st_mode)
    assert json.loads((window._window_dir() / f"{ids[0]}.json").read_text(encoding="utf-8"))["args"] == \
        ["lobby", "start", "--goal", "x"]
    for bad in (["lobby", "release", "T1"], ["status"], ["lobby"], ["lobby", "start", 1], []):
        try:
            window.create_request(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted {bad}")
    old = write_raw("f" * 16, "{}")
    os.utime(old, (time.time() - window.MAX_AGE - 60,) * 2)
    window.create_request(["lobby", "own"])
    assert not old.exists(), "old requests are removed when a new one is made"
    print("ok  create_request: two ids differ, 0600 files, disallowed args refused, old requests removed\n")


def run_with(rid, run, answer=EOFError):
    out = io.StringIO()
    with mock.patch("builtins.input", side_effect=answer) as inp, contextlib.redirect_stdout(out):
        code = window.run_request(rid, run)
    return code, out.getvalue(), inp


def test_run_request_success():
    rid = window.create_request(["lobby", "approve"])
    path = window._window_dir() / f"{rid}.json"
    seen = {}

    def run(args):
        seen["args"] = args
        seen["file_exists"] = path.exists()
        seen["env_left"] = [k for k in ("ROUNDTABLE_NO_PROMPT", "SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", *SESSION_ENV)
                            if k in os.environ]
        seen["flag"] = window.in_window

    with isolated(ROUNDTABLE_NO_PROMPT="1", SSH_ASKPASS="/bin/x", SSH_ASKPASS_REQUIRE="force", CLAUDECODE="1"):
        code, out, inp = run_with(rid, run)
    assert code == 0, code
    assert seen == {"args": ["lobby", "approve"], "file_exists": False, "env_left": [], "flag": True}, seen
    assert inp.call_count == 1, "waits for Enter, and EOF there is fine"
    assert "Running: roundtable lobby approve" in out, out
    print("ok  run_request: env cleared, flag set, file deleted before running, EOF at Enter survived\n")


def test_run_request_exit_codes():
    cases = [(None, 0), (3, 3), (0, 0)]
    for code_in, want in cases:
        with isolated():
            rid = window.create_request(["lobby", "own"])

            def run(args, c=code_in):
                raise SystemExit(c)

            code, _, _ = run_with(rid, run)
        assert code == want, (code_in, code)
    with isolated():
        rid = window.create_request(["lobby", "own"])

        def run(args):
            raise SystemExit("the owner already exists")

        code, out, _ = run_with(rid, run)
    assert code == 1 and "the owner already exists" in out, (code, out)
    for err in (control.ControlError("lock is busy"), OSError("disk full")):
        with isolated():
            rid = window.create_request(["lobby", "own"])

            def run(args, e=err):
                raise e

            code, out, inp = run_with(rid, run)
        assert code == 1 and str(err) in out and inp.call_count == 1, (code, out)
    print("ok  run_request: SystemExit None/int/str, ControlError and OSError all give the right code and wait for Enter\n")


def test_run_request_refusals():
    def refused(rid, label):
        called = []
        with isolated():
            code, out, inp = run_with(rid, lambda args: called.append(args))
        assert code == 1, (label, code)
        assert not called, (label, called)
        assert inp.call_count == 1, f"{label}: still waits for Enter"
        assert "Traceback" not in out, out
        print(f"    refused {label}: {out.splitlines()[0]}")

    refused(HEX, "missing request")
    for bad in ("ABCDEF0123456789", "short", "../../../etc/passwd", HEX + "\n", "0123456789abcdeg", HEX + "0"):
        refused(bad, f"malformed id {bad!r}")

    rid = window.create_request(["lobby", "own"])
    path = window._window_dir() / f"{rid}.json"
    os.utime(path, (time.time() - window.MAX_AGE - 60,) * 2)
    refused(rid, "request older than an hour")

    for n, text in enumerate(['{"args": ["lobby", "release", "T1"]}', '{"args": ["status"]}',
                              '{"args": "lobby start"}', '{"args": ["lobby", "start", 5]}',
                              "not json", "[]"]):
        rid = f"{n:016x}"
        write_raw(rid, text)
        refused(rid, f"request {text}")
    print("ok  run_request refuses missing, malformed, old, and disallowed requests, and still waits for Enter\n")


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    test_windows_argv()
    test_windows_retry_without_breakaway()
    test_windows_and_mac_refuse_ssh()
    test_mac_argv()
    test_linux_each_terminal()
    test_linux_falls_through()
    test_linux_no_display()
    test_test_flag_blocks_every_system()
    test_command_python_and_argv()
    test_can_ask_truth_table()
    test_typed()
    test_paste_text_quoting()
    test_create_request()
    test_run_request_success()
    test_run_request_exit_codes()
    test_run_request_refusals()
    print("ALL PASSED")


if __name__ == "__main__":
    main()
