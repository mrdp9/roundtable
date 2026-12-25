"""Where Roundtable keeps its config and logs, and how it protects them."""
from __future__ import annotations

import getpass
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

# Windows: don't flash a console window for each program we start (the runner has none).
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def home() -> Path:
    """Config, logs, pid files and local copies of team state all live here."""
    if os.environ.get("ROUNDTABLE_HOME"):
        p = Path(os.environ["ROUNDTABLE_HOME"])
    elif sys.platform == "win32":
        p = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "roundtable"
    else:
        p = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "roundtable"
    p.mkdir(parents=True, exist_ok=True)
    _private_dir(p)
    return p


def config_path() -> Path:
    return home() / "config.json"


def log_path(role: str) -> Path:
    d = home() / "logs"
    d.mkdir(exist_ok=True)
    return d / f"{role}.log"


def pid_path(role: str) -> Path:
    return home() / f"{role}.pid"


def load() -> dict:
    p = config_path()
    cfg = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    if "instance" not in cfg:
        # Identifies this install, so a team name stays with the machine that took it.
        cfg["instance"] = uuid.uuid4().hex
        save(cfg)
    return cfg


def save(cfg: dict):
    """Write config readable by the current user only."""
    p = config_path()
    tmp = p.with_suffix(".tmp")
    if sys.platform != "win32":
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    else:
        tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    tmp.replace(p)
    _private_file(p)


def _private_dir(p: Path):
    if sys.platform != "win32":
        os.chmod(p, 0o700)


def _private_file(p: Path):
    if sys.platform != "win32":
        os.chmod(p, 0o600)
        return
    user = os.environ.get("USERNAME") or getpass.getuser()
    subprocess.run(["icacls", str(p), "/inheritance:r", "/grant:r", f"{user}:(F)"],
                   capture_output=True, creationflags=NO_WINDOW)
