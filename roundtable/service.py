"""Run the runner in the background: systemd user service on Linux,
a logon Scheduled Task on Windows, or a detached process elsewhere."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.sax.saxutils import escape

from roundtable import config

# Windows: don't flash a console window for each helper program we start.
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

ROLES = ("runner",)


def backend() -> str:
    if sys.platform == "win32":
        return "schtasks"
    if shutil.which("systemctl") and subprocess.run(
            ["systemctl", "--user", "show-environment"], capture_output=True).returncode == 0:
        return "systemd"
    return "process"


def describe(kind: str) -> str:
    return {"schtasks": "a Windows Scheduled Task (starts at logon, restarts on crash)",
            "systemd": "a systemd user service (starts at boot, restarts on crash)",
            "process": "a background process (not restarted after reboot)"}[kind]


def _python(windowless: bool) -> str:
    exe = Path(sys.executable)
    if windowless and sys.platform == "win32":
        w = exe.with_name("pythonw.exe")
        if w.exists():
            return str(w)
    return str(exe)


def serve_argv(role: str, windowless=False) -> list[str]:
    return [_python(windowless), "-m", "roundtable", "--home", str(config.home()),
            role, "serve", "--log-file", str(config.log_path(role))]


def _unit_name(role):
    return f"roundtable-{role}.service"


def _task_name(role):
    return f"Roundtable {role}"


def _unit_path(role) -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "systemd" / "user" / _unit_name(role)


def _quote_systemd(arg: str) -> str:
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'


def install(role: str, kind: str | None = None) -> str:
    """Install and (re)start the service for a role. Returns the backend used."""
    kind = kind or backend()
    stop(role)
    if kind == "systemd":
        unit = _unit_path(role)
        unit.parent.mkdir(parents=True, exist_ok=True)
        unit.write_text(
            f"[Unit]\nDescription=Roundtable {role}\nAfter=network-online.target\n\n"
            f"[Service]\nExecStart={' '.join(_quote_systemd(a) for a in serve_argv(role))}\n"
            f"Environment={_quote_systemd('PATH=' + os.environ.get('PATH', ''))}\n"
            "Restart=always\nRestartSec=5\n\n[Install]\nWantedBy=default.target\n",
            encoding="utf-8")
        _systemctl("daemon-reload")
        _systemctl("enable", _unit_name(role))
        _systemctl("restart", _unit_name(role))
        # Keep running after logout; harmless if it is already on or not allowed.
        subprocess.run(["loginctl", "enable-linger", os.environ.get("USER", "")],
                       capture_output=True)
    elif kind == "schtasks":
        argv = serve_argv(role, windowless=True)
        user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip("\\")
        xml = _TASK_XML.format(
            role=role, user=escape(user), exe=escape(argv[0]),
            args=escape(subprocess.list2cmdline(argv[1:])), home=escape(str(config.home())))
        with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False,
                                         encoding="utf-16") as f:
            f.write(xml)
        try:
            _run(["schtasks", "/Create", "/F", "/TN", _task_name(role), "/XML", f.name])
        finally:
            os.unlink(f.name)
        _run(["schtasks", "/Run", "/TN", _task_name(role)])
    else:
        _spawn(role)
    config_kind = config.load()
    config_kind.setdefault("services", {})[role] = kind
    config.save(config_kind)
    return kind


def _kind(role) -> str | None:
    return config.load().get("services", {}).get(role)


def start(role):
    kind = _kind(role)
    if kind == "systemd":
        _systemctl("start", _unit_name(role))
    elif kind == "schtasks":
        _run(["schtasks", "/Run", "/TN", _task_name(role)])
    elif kind == "process":
        if not running_pid(role):
            _spawn(role)


def stop(role):
    kind = _kind(role)
    if kind == "systemd":
        subprocess.run(["systemctl", "--user", "stop", _unit_name(role)], capture_output=True)
    elif kind == "schtasks":
        subprocess.run(["schtasks", "/End", "/TN", _task_name(role)], capture_output=True,
                       creationflags=NO_WINDOW)
    pid = running_pid(role)
    if pid:
        _kill(pid)
    config.pid_path(role).unlink(missing_ok=True)


def remove(role):
    kind = _kind(role)
    stop(role)
    if kind == "systemd":
        subprocess.run(["systemctl", "--user", "disable", _unit_name(role)], capture_output=True)
        _unit_path(role).unlink(missing_ok=True)
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
    elif kind == "schtasks":
        subprocess.run(["schtasks", "/Delete", "/F", "/TN", _task_name(role)], capture_output=True,
                       creationflags=NO_WINDOW)
    cfg = config.load()
    cfg.get("services", {}).pop(role, None)
    config.save(cfg)


def running_pid(role) -> int | None:
    p = config.pid_path(role)
    try:
        pid = int(p.read_text())
    except (OSError, ValueError):
        return None
    return pid if _alive(pid) else None


def _spawn(role):
    log = open(config.log_path(role), "a", encoding="utf-8")
    kw = {}
    argv = serve_argv(role, windowless=True)
    env = {**os.environ, "ROUNDTABLE_HOME": str(config.home())}
    if sys.platform == "win32":
        # Hidden console (not detached) so programs it starts never open a window.
        kw["creationflags"] = NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        # Also leave a parent Job object (terminal/IDE), which would otherwise kill the runner on close.
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
        try:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
                             close_fds=True, creationflags=kw["creationflags"] | breakaway)
            return
        except OSError:
            pass  # the job may forbid breakaway; retry without it below
    else:
        kw["start_new_session"] = True
    subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                     stdout=log, stderr=log, env=env, close_fds=True, **kw)


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _kill(pid: int):
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True,
                       creationflags=NO_WINDOW)
    else:
        import signal
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def _systemctl(*args):
    _run(["systemctl", "--user", *args])


def _run(argv):
    p = subprocess.run(argv, capture_output=True, text=True, creationflags=NO_WINDOW)
    if p.returncode != 0:
        raise RuntimeError(f"{' '.join(argv[:3])} failed: {(p.stderr or p.stdout).strip()}")


_TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Roundtable {role}</Description></RegistrationInfo>
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled><UserId>{user}</UserId></LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{exe}</Command>
      <Arguments>{args}</Arguments>
      <WorkingDirectory>{home}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""
