"""Terminal window for commands that need a passphrase typed by a person.

The agent that starts a signing command has no terminal. The command is saved as a request
file, and a new terminal runs it again with `lobby window <id>`. Only the person in that
window can type the passphrase. See docs/lobby/stage1-cli-spec.md, "Terminal window for passphrases".
"""
from __future__ import annotations

import json
import ntpath
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from roundtable import config, plan
from roundtable.control import ControlError

ALLOWED = ("start", "own", "accept", "approve", "trust")
MAX_AGE = 3600  # seconds a request stays usable
in_window = False  # True inside `lobby window`: a signing command there must not open another window

REQUEST_ID = re.compile(r"[0-9a-f]{16}")
# Tried in this order. Each entry: the program, and the flag that comes before the command.
LINUX_TERMINALS = (
    ("gnome-terminal", ["--"]), ("ptyxis", ["--"]), ("kgx", ["--"]), ("konsole", ["-e"]),
    ("xfce4-terminal", ["-x"]), ("kitty", []), ("alacritty", ["-e"]), ("foot", []),
    ("x-terminal-emulator", ["-e"]), ("xterm", ["-e"]),
)


def can_ask() -> bool:
    """True when a person can type a passphrase here (or a test answers through SSH_ASKPASS)."""
    from roundtable.runner import SESSION_ENV  # lazy: runner imports modules that import this one
    if os.environ.get("SSH_ASKPASS_REQUIRE") == "force" and os.environ.get("SSH_ASKPASS"):
        return True
    if "ROUNDTABLE_NO_PROMPT" in os.environ or any(k in os.environ for k in SESSION_ENV):
        return False
    return all(s is not None and s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr))


def typed(word: str, prompt: str) -> bool:
    """True only if a person typed exactly `word`. No person, or EOF, is a no."""
    if not can_ask():
        return False
    try:
        return input(prompt).strip() == word
    except (EOFError, KeyboardInterrupt):
        return False


def _allowed(args) -> bool:
    return (isinstance(args, list) and all(isinstance(a, str) for a in args)
            and len(args) >= 2 and args[0] == "lobby" and args[1] in ALLOWED)


def _window_dir() -> Path:
    return config.home() / "window"


def _drop_old(d: Path):
    now = time.time()
    for p in d.glob("*.json"):
        try:
            if now - p.stat().st_mtime > MAX_AGE:
                p.unlink()
        except OSError:
            pass


def create_request(args: list[str]) -> str:
    """Save the command for a window and return its id."""
    if not _allowed(args):
        raise ValueError("only lobby start, own, accept, approve and trust can run in a window")
    d = _window_dir()
    d.mkdir(mode=0o700, exist_ok=True)
    _drop_old(d)
    rid = secrets.token_hex(8)
    fd = os.open(d / f"{rid}.json", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"args": args}, f)
    return rid


def _python() -> str:
    exe = sys.executable
    if sys.platform == "win32" and ntpath.basename(exe).lower() == "pythonw.exe":
        return ntpath.join(ntpath.dirname(exe), "python.exe")  # pythonw has no console
    return exe


def command(rid: str) -> list[str]:
    return [_python(), "-m", "roundtable", "--home", str(config.home()), "lobby", "window", rid]


def _child_env() -> dict:
    return {k: v for k, v in os.environ.items() if k != "ROUNDTABLE_NO_PROMPT"}


def _started(argv: list[str], env: dict, wait: float, **kw) -> bool:
    """False if the program can't start or exits with an error within `wait` seconds."""
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, env=env, **kw)
    except OSError:
        return False
    try:
        return proc.wait(timeout=wait) == 0
    except subprocess.TimeoutExpired:
        return True  # still running, so the window is up


def _open_windows(argv: list[str], env: dict) -> bool:
    if os.environ.get("SSH_CONNECTION"):
        return False
    console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10)
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    # The job may forbid breakaway, so retry without it.
    for flags in (console | breakaway, console):
        try:
            subprocess.Popen(argv, env=env, creationflags=flags)
            return True
        except OSError:
            continue
    return False


def _open_mac(argv: list[str], env: dict) -> bool:
    if os.environ.get("SSH_CONNECTION"):
        return False
    line = shlex.join(argv).replace("\\", "\\\\").replace('"', '\\"')  # AppleScript string escaping
    script = ['tell application "Terminal"', f'do script "{line}"', "activate", "end tell"]
    args = ["osascript"]
    for s in script:
        args += ["-e", s]
    return _started(args, env, 10)


def _open_linux(argv: list[str], env: dict) -> bool:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False  # servers, SSH and containers have no window: normal there
    for name, flags in LINUX_TERMINALS:
        if shutil.which(name) and _started([name, *flags, *argv], env, 1, start_new_session=True):
            return True
    return False


def open_window(rid: str) -> bool:
    """Open a new terminal that runs the request. False if no terminal could be opened."""
    if os.environ.get("ROUNDTABLE_TEST_NO_WINDOW"):
        return False
    _drop_old(_window_dir())
    argv, env = command(rid), _child_env()
    if sys.platform == "win32":
        return _open_windows(argv, env)
    if sys.platform == "darwin":
        return _open_mac(argv, env)
    if sys.platform.startswith("linux"):
        return _open_linux(argv, env)
    return False


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def paste_text(rid: str) -> str:
    """What to show when no window can open: a line the person can paste into a terminal."""
    argv = command(rid)
    if sys.platform == "win32":
        ps = "& " + " ".join(_ps_quote(a) for a in argv)
        return ("Open PowerShell and paste the first line, or Command Prompt and paste the second. "
                "It works once, for one hour.\n"
                f"  PowerShell:     {ps}\n"
                f"  Command Prompt: {subprocess.list2cmdline(argv)}")
    return ("Open a terminal, paste this line and press Enter. It works once, for one hour.\n"
            f"  {shlex.join(argv)}")


def _take_request(rid: str):
    """Read and delete the request. Prints why it is refused and returns None."""
    if not REQUEST_ID.fullmatch(rid):
        print("This window was given a bad request id, so nothing was run.")
        return None
    path = _window_dir() / f"{rid}.json"
    try:
        age = time.time() - path.stat().st_mtime
        raw = path.read_text(encoding="utf-8")
    except OSError:
        print("This request is gone or was never made. Run the command again from your agent.")
        return None
    try:
        path.unlink()
    except OSError:
        pass
    if age > MAX_AGE:
        print("This request is more than an hour old, so it was not run. Run the command again from your agent.")
        return None
    try:
        args = json.loads(raw)["args"]
    except (ValueError, KeyError, TypeError):
        print("This request can't be read, so nothing was run.")
        return None
    if not _allowed(args):
        print("This request is not a lobby command that can run in a window, so nothing was run.")
        return None
    return args


def _exit_code(run, args) -> int:
    try:
        run(args)
        return 0
    except SystemExit as e:
        if e.code is None:
            return 0
        if isinstance(e.code, int):
            return e.code
        print(plan.clean(e.code))
        return 1
    except KeyboardInterrupt:
        print("Stopped.")
        return 1
    except (ControlError, OSError) as e:
        print(plan.clean(e))
        return 1


def run_request(rid: str, run) -> int:
    """Run the request saved under `rid` with run(args), then wait for Enter. Returns the exit code."""
    global in_window
    from roundtable.runner import SESSION_ENV  # lazy: see can_ask
    for k in ("ROUNDTABLE_NO_PROMPT", "SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", *SESSION_ENV):
        os.environ.pop(k, None)
    in_window = True
    args = _take_request(rid)
    code = 1
    if args is not None:
        print("Running: roundtable " + plan.clean(" ".join(args)))
        code = _exit_code(run, args)
    try:
        input("Press Enter to close this window.")
    except (EOFError, KeyboardInterrupt):
        pass
    return code
