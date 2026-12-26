"""Owner keys and signatures, made with the ssh-keygen that ships with OpenSSH and Git.

Each computer has its own ed25519 key, protected by a passphrase that ssh-keygen asks for
itself. Signatures cover canonical JSON (never file bytes: git may rewrite line endings),
so a signed record can be checked on any machine.
"""
from __future__ import annotations

import base64
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from roundtable.control import ControlError
from roundtable.protocol import PEER_ID_RE

# Windows: don't flash a console window for each program we start (the runner has none).
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

NAMESPACE = "roundtable-owner"
KEY_RE = re.compile(r"ssh-ed25519 [A-Za-z0-9+/=]+")


class SigningError(ControlError):
    """A key or signature step failed. Lobby methods re-raise it as LobbyError."""


def canonical(obj) -> bytes:
    """The exact bytes that are signed and hashed: sorted keys, no spaces, ASCII."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def digest(obj) -> str:
    return hashlib.sha256(canonical(obj)).hexdigest()


def keygen_exe() -> str:
    """ssh-keygen from PATH; on Windows also the copy that ships with Git or with Windows."""
    exe = shutil.which("ssh-keygen")
    if exe:
        return exe
    if sys.platform == "win32":
        try:
            out = subprocess.run(["git", "--exec-path"], capture_output=True, text=True,
                                 timeout=30, creationflags=NO_WINDOW).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            out = ""
        if out and len(Path(out).parents) >= 3:
            cand = Path(out).parents[2] / "usr" / "bin" / "ssh-keygen.exe"
            if cand.is_file():
                return str(cand)
        cand = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh-keygen.exe"
        if cand.is_file():
            return str(cand)
    raise SigningError("ssh-keygen was not found: install OpenSSH (or Git for Windows)")


def public_key(home: Path) -> str | None:
    """'ssh-ed25519 <base64>' of this computer's owner key, or None."""
    try:
        parts = (Path(home) / "owner_key.pub").read_text(encoding="utf-8").split()
    except (OSError, ValueError):
        return None
    if len(parts) < 2:
        return None
    key = f"{parts[0]} {parts[1]}"
    return key if KEY_RE.fullmatch(key) else None


def _remove_pair(home: Path) -> None:
    for f in (home / "owner_key", home / "owner_key.pub"):
        f.unlink(missing_ok=True)


def create_key(home: Path, name: str) -> str:
    """Make this computer's owner key (asks for a passphrase on the terminal). Returns the
    public key. An existing key is kept. A key that opens without a passphrase is refused."""
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    have = public_key(home)
    if have:
        return have
    _remove_pair(home)  # a half-made pair from an interrupted run
    exe = keygen_exe()
    key = home / "owner_key"
    done = False
    try:
        # No creationflags here: ssh-keygen must show its passphrase prompt on the console, and
        # CREATE_NO_WINDOW would hide it, so the person could never see or type the passphrase.
        p = subprocess.run([exe, "-q", "-t", "ed25519", "-C", name, "-f", str(key)])
        if p.returncode != 0 or not key.is_file():
            raise SigningError("the key was not made: the passphrases did not match, or it was cancelled")
        opens = subprocess.run([exe, "-y", "-P", "", "-f", str(key)], stdin=subprocess.DEVNULL,
                               capture_output=True, creationflags=NO_WINDOW)
        if opens.returncode == 0:
            raise SigningError("a passphrase is required: the key was not kept. Run it again and "
                               "type a passphrase")
        pub = public_key(home)
        if not pub:
            raise SigningError("the key was made but its public part could not be read")
        done = True
        return pub
    finally:
        if not done:
            _remove_pair(home)


def sign(home: Path, payload, namespace: str = NAMESPACE) -> str:
    """Sign canonical(payload) with this computer's key. Asks for the passphrase on the terminal.
    Agent sockets are removed from the environment, so a key cached in ssh-agent can't sign."""
    key = Path(home) / "owner_key"
    if not key.is_file():
        raise SigningError("this computer has no owner key yet")
    exe = keygen_exe()
    env = {k: v for k, v in os.environ.items() if k not in ("SSH_AUTH_SOCK", "SSH_AGENT_PID")}
    with tempfile.TemporaryDirectory() as d:
        msg = Path(d) / "message"
        msg.write_bytes(canonical(payload))
        try:
            # No creationflags: the passphrase prompt must stay visible (see create_key).
            p = subprocess.run([exe, "-Y", "sign", "-f", str(key), "-n", namespace, str(msg)],
                               stdin=None, stdout=subprocess.DEVNULL, env=env)
        except OSError as e:
            raise SigningError(f"could not run ssh-keygen: {e}") from e
        sig = Path(str(msg) + ".sig")
        if p.returncode != 0 or not sig.is_file():
            raise SigningError("wrong passphrase, or signing was cancelled")
        return sig.read_text(encoding="utf-8")


@functools.lru_cache(maxsize=4096)
def _check(name: str, key: str, blob: bytes, sig: str, namespace: str) -> bool:
    exe = keygen_exe()
    with tempfile.TemporaryDirectory() as d:
        signers = Path(d) / "allowed_signers"
        signers.write_text(f"{name} {key}\n", encoding="utf-8", newline="\n")
        sigfile = Path(d) / "signature"
        sigfile.write_bytes(sig.encode("utf-8"))
        try:
            p = subprocess.run([exe, "-Y", "verify", "-f", str(signers), "-I", name,
                                "-n", namespace, "-s", str(sigfile)],
                               input=blob, capture_output=True, timeout=60, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            return False
        return p.returncode == 0


def verify(name, key, payload, sig, namespace: str = NAMESPACE) -> bool:
    """True only if sig is a valid signature of payload by key, under the name given.
    Anything malformed is simply False."""
    if not (isinstance(name, str) and PEER_ID_RE.fullmatch(name)):
        return False
    if not (isinstance(key, str) and KEY_RE.fullmatch(key)):
        return False
    if not (isinstance(sig, str) and 0 < len(sig) < 10_000):
        return False
    try:
        blob = canonical(payload)
    except (TypeError, ValueError):
        return False
    return _check(name, key, blob, sig, namespace)


def fingerprint(key: str) -> str:
    """The SHA256 fingerprint ssh-keygen shows for a public key (used in join codes)."""
    blob = base64.b64decode(key.split()[1])
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")
