"""Put the hub on the internet through ngrok, so teammates install nothing extra.

The hub listens on 127.0.0.1 only; ngrok's agent (the `ngrok` Python package, run
inside the hub process) carries TLS traffic from a free, permanent
https://<name>.ngrok-free.app address to it. Hub tokens still guard every connection.
"""
import asyncio
import importlib
import subprocess
import sys

SIGNUP = "https://dashboard.ngrok.com/signup"
TOKEN_PAGE = "https://dashboard.ngrok.com/get-started/your-authtoken"


def ensure_package() -> None:
    """Only the hub needs ngrok, so it isn't a dependency for every teammate."""
    try:
        importlib.import_module("ngrok")
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q",
                        "--disable-pip-version-check", "ngrok>=1.4,<2"], check=True)


async def open_tunnel(port: int, authtoken: str):
    """Returns (listener, wss_url). Keep the listener referenced: dropping it closes the tunnel."""
    import ngrok
    listener = await asyncio.to_thread(ngrok.forward, f"127.0.0.1:{port}", authtoken=authtoken)
    return listener, "wss://" + listener.url().split("://", 1)[1]
