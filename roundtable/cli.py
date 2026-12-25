"""The `roundtable` command."""
from __future__ import annotations

import argparse
import asyncio
import atexit
import getpass
import ipaddress
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from roundtable import GITHUB_REPO, __version__, config, gitsafe, invite, service
from roundtable.protocol import PEER_ID_RE

# ------------------------------------------------------------------ output
_TTY = sys.stdout.isatty() and os.environ.get("NO_COLOR") is None


def _c(code, text):
    return f"\033[{code}m{text}\033[0m" if _TTY else text


def ok(msg):
    print(_c("32", "✓ ") + msg)


def info(msg):
    print(_c("36", "› ") + msg)


def warn(msg):
    print(_c("33", "! ") + msg, file=sys.stderr)


def fail(msg, code=1):
    print(_c("31", "✗ ") + msg, file=sys.stderr)
    raise SystemExit(code)


def interactive() -> bool:
    return sys.stdin.isatty() and os.environ.get("ROUNDTABLE_NO_PROMPT") is None


def ask(question: str, default: str | None = None, choices: list[str] | None = None) -> str:
    """Prompt like `gh`: show the default, accept Enter, re-ask on bad input."""
    if not interactive():
        if default:
            return default
        fail(f"{question}: no value given (pass it as an option; not prompting without a terminal)")
    hint = ""
    if choices:
        hint = " [" + "/".join(choices) + "]"
    if default:
        hint += f" ({default})"
    while True:
        try:
            ans = input(_c("1", "? ") + question + hint + ": ").strip() or (default or "")
        except EOFError:
            fail("cancelled")
        if ans and (not choices or ans in choices):
            return ans
        print("  please choose one of: " + ", ".join(choices) if choices else "  a value is required")


def confirm(question: str, default=False) -> bool:
    if not interactive():
        return default
    ans = input(_c("1", "? ") + question + (" [Y/n]: " if default else " [y/N]: ")).strip().lower()
    return default if not ans else ans.startswith("y")


# ----------------------------------------------------------------- helpers
def git(*args, cwd=None) -> subprocess.CompletedProcess:
    if cwd is not None:
        # An agent's working copy: never run hooks or config it may have planted.
        return gitsafe.run(Path(cwd), *args, timeout=120)
    return subprocess.run(["git", *args], capture_output=True, text=True, timeout=120,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})


def tailscale_ip() -> str | None:
    if not shutil.which("tailscale"):
        return None
    p = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True)
    lines = p.stdout.split()
    return lines[0] if p.returncode == 0 and lines else None


def installed_agents() -> list[str]:
    return [a for a in ("claude", "codex") if shutil.which(a)]


def default_peer_id(agent: str) -> str:
    raw = f"{getpass.getuser()}-{agent}".lower()
    return re.sub(r"[^a-z0-9_.-]", "-", raw)[:32].strip("-.") or agent


def run_async(coro):
    try:
        return asyncio.run(coro)
    except KeyboardInterrupt:
        raise SystemExit(130)


def hub_creds(args, cfg) -> tuple[str, str]:
    client = cfg.get("client", {})
    url = getattr(args, "hub", None) or os.environ.get("HUB_URL") or client.get("hub_url")
    secret = os.environ.get("ROUNDTABLE_TOKEN") or client.get("secret")
    if not url or not secret:
        fail("this machine is not set up yet.\n"
             "  Start a hub:      roundtable hub init\n"
             "  Join a team:      roundtable join <invite code>")
    return url, secret


def try_status(url, secret):
    from roundtable.client import fetch_status
    try:
        return run_async(fetch_status(url, secret)), None
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 - shown to the user
        msg = str(e)
        if "401" in msg:
            msg = "the hub rejected the secret (invite code out of date?)"
        elif isinstance(e, (ConnectionRefusedError, TimeoutError)) or "refused" in msg.lower() \
                or "timed out" in msg.lower():
            msg = "nothing answered there: is the hub running, and are you on its Tailscale network?"
        return None, msg or e.__class__.__name__


def wait_until(check, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if check():
            return True
        time.sleep(1)
    return False


def tail(path: Path, n: int) -> str:
    if not path.exists():
        return "(no log yet)"
    return "".join(path.read_text(encoding="utf-8", errors="replace").splitlines(True)[-n:])


def start_service(role: str, no_service: bool) -> str:
    kind = "process" if no_service else None
    try:
        kind = service.install(role, kind)
    except RuntimeError as e:
        warn(f"could not install a {role} service ({e}); running it as a background process")
        kind = service.install(role, "process")
    return kind


def invite_text(cfg, runner_only=False) -> str:
    hub = cfg["hub"]
    code = invite.encode(f"ws://{hub['bind']}:{hub['port']}", hub["secret"],
                         hub["project_repo"], hub["branch"],
                         order_token=None if runner_only else hub["order_secret"])
    raw = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main"
    kind = ("Runner-only invite: the machine runs an agent but cannot give orders."
            if runner_only else "Invite your team.")
    tip = ("" if runner_only else
           "\n  For a dedicated agent machine (safer: a hijacked agent there can't command\n"
           "  the team), use a runner-only invite:  roundtable hub invite --runner-only\n")
    return (
        f"{kind} Send it privately: the code contains hub tokens.\n\n"
        f"  1. Install   curl -fsSL {raw}/install.sh | bash\n"
        f"               Windows: irm {raw}/install.ps1 | iex\n"
        f"  2. Join      roundtable join {code}\n{tip}")


def is_private_link(ip: str) -> bool:
    """Loopback or Tailscale (100.64.0.0/10, fd7a:115c:a1e0::/48): traffic is local or encrypted."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return addr.is_loopback or addr in ipaddress.ip_network("100.64.0.0/10") \
        or addr in ipaddress.ip_network("fd7a:115c:a1e0::/48")


# ------------------------------------------------------------------ hub
def cmd_hub_init(a):
    cfg = config.load()
    hub = cfg.get("hub", {})
    origin = git("remote", "get-url", "origin").stdout.strip() or None
    repo = a.repo or hub.get("project_repo") or ask(
        "Shared project repo your team's agents will push to", default=origin)
    # A saved 127.0.0.1 was only a fallback: prefer Tailscale once it is up.
    saved = hub.get("bind") if hub.get("bind") != "127.0.0.1" else None
    bind = a.bind or saved or tailscale_ip()
    if bind and not is_private_link(bind):
        warn(f"{bind} is not a Tailscale address: hub tokens and tasks will cross the network "
             "unencrypted (ws://). Use a Tailscale IP unless this network is trusted.")
    if not bind:
        warn("Tailscale is not installed or not up, so the hub will only accept connections "
             "from this machine.\n  Install it (https://tailscale.com/download), then rerun "
             "`roundtable hub init`, or pass --bind <ip>.")
        bind = "127.0.0.1"
    hub.update({
        "project_repo": repo,
        "bind": bind,
        "port": a.port or hub.get("port") or 8765,
        "branch": a.branch or hub.get("branch") or "roundtable/live",
        "max_turns": a.max_turns or hub.get("max_turns") or 12,
        "turn_timeout": hub.get("turn_timeout", 1800),
        "db": hub.get("db") or str(config.home() / "hub.db"),
        # Runner token and order token. --rotate-tokens invalidates every invite.
        "secret": (not a.rotate_tokens and hub.get("secret")) or secrets.token_urlsafe(32),
        "order_secret": (not a.rotate_tokens and hub.get("order_secret")) or secrets.token_urlsafe(32),
    })
    try:
        invite.encode(f"ws://{bind}:{hub['port']}", hub["secret"], repo, hub["branch"])
    except ValueError as e:
        fail(str(e))
    cfg["hub"] = hub
    url = f"ws://{bind}:{hub['port']}"
    if not cfg.get("client") or a.force_client or a.rotate_tokens:
        cfg["client"] = {"hub_url": url, "secret": hub["order_secret"]}
    config.save(cfg)

    kind = start_service("hub", a.no_service)
    if not wait_until(lambda: try_status(url, hub["order_secret"])[0] is not None, 20):
        print(tail(config.log_path("hub"), 20), file=sys.stderr)
        fail(f"the hub did not come up. Log: {config.log_path('hub')}")
    ok(f"Hub running on {url} as {service.describe(kind)}")
    ok(f"Project repo: {repo}  (shared branch: {hub['branch']})")
    print()
    print(invite_text(cfg))
    info("Want an agent on this machine too? Run the join command above here as well.")


def cmd_hub_invite(a):
    cfg = config.load()
    if "hub" not in cfg:
        fail("there is no hub on this machine. Run `roundtable hub init` first.")
    print(invite_text(cfg, runner_only=a.runner_only))


def setup_serve_logging(log_file: str | None, name: str):
    handlers = [RotatingFileHandler(log_file, maxBytes=5 * 2**20, backupCount=3,
                                    encoding="utf-8")] if log_file else [logging.StreamHandler()]
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format=f"%(asctime)s {name} %(message)s")
    pid = config.pid_path(name.split("[")[0])
    pid.write_text(str(os.getpid()))
    atexit.register(lambda: pid.unlink(missing_ok=True))


def cmd_hub_serve(a):
    from roundtable import hub as hubmod
    cfg = config.load().get("hub", {})
    setup_serve_logging(a.log_file, "hub")
    try:
        run_async(hubmod.serve(
            secret=os.environ.get("HUB_SECRET") or cfg.get("secret", ""),
            order_secret=os.environ.get("HUB_ORDER_SECRET") or cfg.get("order_secret", ""),
            host=a.host or cfg.get("bind", "127.0.0.1"),
            port=a.port or cfg.get("port", 8765), db=a.db or cfg.get("db", str(config.home() / "hub.db")),
            max_turns=a.max_turns or cfg.get("max_turns", 12),
            turn_timeout=cfg.get("turn_timeout", 1800)))
    except SystemExit:
        raise
    except BaseException:
        logging.getLogger("hub").exception("hub crashed")
        raise SystemExit(1)


# ------------------------------------------------------------------ join
def cmd_join(a):
    from roundtable.runner import AGENT_PRESETS
    code = a.invite or ask("Paste the invite code from your hub (starts with rt1_)")
    try:
        tok = invite.decode(code)
    except ValueError as e:
        fail(f"{e}. Ask your hub owner to run `roundtable hub invite`.")

    # Fail early if the hub is unreachable: nicer than a service retrying forever.
    st, err = try_status(tok["HUB_URL"], tok["HUB_SECRET"])
    if st is None:
        fail(f"cannot reach the hub at {tok['HUB_URL']}: {err}\n"
             "  Is this machine on the same Tailscale network, and is the hub running?")
    ok(f"Hub reachable at {tok['HUB_URL']} ({len(st['peers'])} peer(s) online)")

    found = installed_agents()
    agent = a.agent or ask("Which agent runs on this machine?",
                           default=found[0] if found else None,
                           choices=["claude", "codex", "antigravity"])
    if not a.cmd:
        if agent not in AGENT_PRESETS:
            fail(f"'{agent}' has no built-in command; pass --cmd \"your-cli {{prompt}}\"")
        if agent in ("claude", "codex") and not shutil.which(agent):
            fail(f"the {agent} CLI is not on your PATH. Install it and log in first, then rerun.")

    taken = {p["peer_id"] for p in st["peers"]}
    cfg = config.load()
    mine = cfg.get("runner", {}).get("peer_id")
    peer = a.peer_id or (mine if mine and agent == cfg["runner"].get("agent") else None) \
        or ask("Your name on the team (other agents hand work to this name)",
               default=default_peer_id(agent))
    if not PEER_ID_RE.match(peer):
        fail(f"invalid name '{peer}': use letters, digits, '.', '_' or '-' (max 32)")
    if peer in taken and peer != mine:
        fail(f"'{peer}' is already online on this hub. Pick another with --peer-id.")

    name = Path(tok["PROJECT_REPO"].rstrip("/")).name.removesuffix(".git") or "project"
    workdir = Path(a.dir or Path.home() / "roundtable" / name).expanduser()
    if not (workdir / ".git").is_dir():
        info(f"Cloning {tok['PROJECT_REPO']} into {workdir}")
        p = git("clone", "-q", tok["PROJECT_REPO"], str(workdir))
        if p.returncode != 0:
            fail(f"git clone failed: {p.stderr.strip()}\n  Check that you have access to the repo.")
    if git("ls-remote", "-q", "origin", cwd=workdir).returncode != 0:
        fail(f"git cannot reach origin from {workdir}: check your git credentials")
    dry = git("push", "--dry-run", "-q", "origin", f"HEAD:refs/heads/{tok['HUB_BRANCH']}", cwd=workdir)
    if dry.returncode != 0:
        warn(f"git push --dry-run failed; your agent's work cannot be pushed until it works:\n  "
             f"{dry.stderr.strip()}")
    ok(f"Working copy: {workdir} (dedicated: it is reset before every turn)")

    cfg["runner"] = {"hub_url": tok["HUB_URL"], "secret": tok["HUB_SECRET"],
                     "branch": tok["HUB_BRANCH"], "peer_id": peer, "agent": agent,
                     "repo_dir": str(workdir), "cmd": a.cmd, "allow_ci": a.allow_ci_edits}
    # Runner-only invites carry no order token: this machine can watch but not command.
    cfg["client"] = {"hub_url": tok["HUB_URL"],
                     "secret": tok.get("ORDER_TOKEN") or tok["HUB_SECRET"]}
    config.save(cfg)

    kind = start_service("runner", a.no_service)

    def online():
        s, _ = try_status(tok["HUB_URL"], tok["HUB_SECRET"])
        return s is not None and any(p["peer_id"] == peer for p in s["peers"])

    if not wait_until(online, 30):
        print(tail(config.log_path("runner"), 20), file=sys.stderr)
        fail(f"the runner did not come online. Log: {config.log_path('runner')}")
    ok(f"Joined as {_c('1', peer)} ({agent}), running as {service.describe(kind)}")
    if agent == "antigravity":
        from roundtable.adapters import antigravity
        info(f"Open {workdir} in Antigravity and add this to its workspace rules. Someone must "
             "keep the IDE open: turns wait for it.\n" + antigravity.RULE)
    print()
    if tok.get("ORDER_TOKEN"):
        info(f"Try it:  roundtable order --to {peer} \"Summarize this repo in README_AGENT.md\"")
    else:
        info("Runner-only invite: this machine runs your agent; give orders from another machine.")
    info("Team:    roundtable status")


def cmd_runner_serve(a):
    from roundtable.runner import Runner
    cfg = config.load()
    r = cfg.get("runner", {})
    setup_serve_logging(a.log_file, "runner")
    try:
        runner = Runner(
            peer_id=a.peer_id or r.get("peer_id"), agent=a.agent or r.get("agent"),
            repo=a.repo or r.get("repo_dir"),
            hub_url=a.hub or os.environ.get("HUB_URL") or r.get("hub_url"),
            secret=os.environ.get("HUB_SECRET") or r.get("secret", ""),
            branch=a.branch or r.get("branch", "roundtable/live"),
            cmd=a.cmd or r.get("cmd"), instance=cfg["instance"],
            allow_ci=bool(r.get("allow_ci")))
        run_async(runner.serve())
    except SystemExit as e:
        logging.getLogger("runner").error("stopped: %s", e)
        raise
    except BaseException:
        logging.getLogger("runner").exception("runner crashed")
        raise SystemExit(1)


# ------------------------------------------------------------------ usage
def cmd_status(a):
    from roundtable.client import print_status
    cfg = config.load()
    url, secret = hub_creds(a, cfg)
    st, err = try_status(url, secret)
    local = []
    for role in service.ROLES:
        if role in cfg:
            state = "running" if service.running_pid(role) else _c("31", "stopped")
            label = f"runner {cfg['runner']['peer_id']}" if role == "runner" else "hub"
            local.append(f"{label} ({state})")
    if local:
        print("This machine: " + ", ".join(local) + "\n")
    if st is None:
        fail(f"cannot reach the hub at {url}: {err}")
    print_status(st)


def cmd_order(a):
    from roundtable.client import HubError, send_order
    cfg = config.load()
    url, secret = hub_creds(a, cfg)
    to = a.to
    if not to:
        st, err = try_status(url, secret)
        if st is None:
            fail(f"cannot reach the hub: {err}")
        peers = [p["peer_id"] for p in st["peers"]]
        if not peers:
            fail("no agents are online")
        to = ask("Send to which agent?", default=peers[0] if len(peers) == 1 else None, choices=peers)
    task = " ".join(a.task) if a.task else ask("Task")
    try:
        raise SystemExit(run_async(send_order(url, secret, to, task, a.handoff, a.max_turns, a.detach)))
    except HubError as e:
        fail(f"order rejected: {e}", code=2)
    except OSError as e:
        fail(f"cannot reach the hub at {url}: {e}")


def cmd_cancel(a):
    from roundtable.client import HubError, cancel
    url, secret = hub_creds(a, config.load())
    try:
        sid = run_async(cancel(url, secret, a.session))
    except HubError as e:
        fail(f"cancel refused: {e}")
    except OSError as e:
        fail(f"cannot reach the hub at {url}: {e}")
    ok(f"session {sid} cancelled: its agent is stopped and nothing more is pushed")


def cmd_hub_forget(a):
    import sqlite3
    hub = config.load().get("hub")
    if not hub:
        fail("there is no hub on this machine")
    db = sqlite3.connect(hub["db"])
    n = db.execute("DELETE FROM peers WHERE peer_id=?", (a.name,)).rowcount
    db.commit()
    if not n:
        fail(f"no peer named {a.name!r}")
    ok(f"released the name {a.name!r}: the next install that joins with it will own it")


def configured_roles(cfg, role=None) -> list[str]:
    roles = [role] if role else [r for r in service.ROLES if r in cfg]
    if not roles:
        fail("nothing is set up on this machine yet")
    return roles


def cmd_logs(a):
    cfg = config.load()
    role = a.role or ("runner" if "runner" in cfg else "hub")
    path = config.log_path(role)
    print(tail(path, a.lines), end="")
    if not a.follow:
        return
    with open(path, encoding="utf-8", errors="replace") as f:
        f.seek(0, os.SEEK_END)
        try:
            while True:
                line = f.readline()
                if line:
                    print(line, end="", flush=True)
                else:
                    time.sleep(0.5)
        except KeyboardInterrupt:
            pass


def cmd_service(a):
    cfg = config.load()
    for role in configured_roles(cfg, a.role):
        if a.command == "stop":
            service.stop(role)
            ok(f"{role} stopped")
        elif a.command == "start":
            service.start(role)
            ok(f"{role} started")
        else:
            kind = service.install(role, cfg.get("services", {}).get(role))
            ok(f"{role} restarted ({kind})")


def cmd_doctor(a):
    cfg = config.load()
    problems = 0

    def check(label, good, hint=""):
        nonlocal problems
        if good:
            ok(label)
        else:
            problems += 1
            print(_c("31", "✗ ") + label + (f"\n    → {hint}" if hint else ""))

    check(f"Python {sys.version.split()[0]}", sys.version_info >= (3, 10), "Python 3.10+ is required")
    check("git installed", shutil.which("git"), "install git")
    if shutil.which("tailscale"):
        check(f"Tailscale up ({tailscale_ip()})", tailscale_ip(), "run `tailscale up`")
    else:
        warn("Tailscale not installed: fine on one machine, needed across machines")
    if not any(r in cfg for r in service.ROLES):
        check("set up", False, "run `roundtable hub init` or `roundtable join <invite>`")
        raise SystemExit(1)
    for role in configured_roles(cfg):
        check(f"{role} service running", service.running_pid(role),
              f"`roundtable start {role}`; log: {config.log_path(role)}")
    url, secret = hub_creds(a, cfg)
    st, err = try_status(url, secret)
    check(f"hub reachable at {url}", st is not None, err)
    r = cfg.get("runner")
    if r:
        from roundtable.runner import AGENT_PRESETS
        if st:
            check(f"'{r['peer_id']}' online at the hub",
                  any(p["peer_id"] == r["peer_id"] for p in st["peers"]),
                  f"see `roundtable logs runner`")
        exe = (r.get("cmd") or " ".join(AGENT_PRESETS.get(r["agent"], ["?"]))).split()[0]
        check(f"agent command '{exe}' found", shutil.which(exe.strip('"\'')) or Path(exe).exists(),
              f"install {r['agent']} and log in")
        wd = Path(r["repo_dir"])
        check(f"working copy {wd}", (wd / ".git").is_dir(), "rerun `roundtable join`")
        if (wd / ".git").is_dir():
            check("git can reach origin", git("ls-remote", "-q", "origin", cwd=wd).returncode == 0,
                  "check your git credentials")
            check("git can push the shared branch",
                  git("push", "--dry-run", "-q", "origin",
                      f"HEAD:refs/heads/{r['branch']}", cwd=wd).returncode == 0,
                  "you need push access to the project repo")
    print()
    if problems:
        fail(f"{problems} problem(s) found")
    ok("all good")


def cmd_uninstall(a):
    cfg = config.load()
    if not a.yes and not confirm("Stop Roundtable on this machine and remove its services and config?"):
        fail("cancelled")
    for role in service.ROLES:
        service.remove(role)
    config.config_path().unlink(missing_ok=True)
    ok("services and config removed")
    if a.purge:
        shutil.rmtree(config.home(), ignore_errors=True)
        ok(f"deleted {config.home()} (hub history and logs)")
    else:
        info(f"kept hub history and logs in {config.home()} (use --purge to delete)")
    if cfg.get("runner", {}).get("repo_dir"):
        info(f"kept your working copy {cfg['runner']['repo_dir']}")
    info("to remove the program itself: " + (
        r"delete %LOCALAPPDATA%\Programs\roundtable and %USERPROFILE%\.local\bin\roundtable.cmd"
        if sys.platform == "win32" else
        "rm -rf ~/.local/share/roundtable-cli ~/.local/bin/roundtable"))


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="roundtable",
        description="Connect AI coding agents on separate machines into one team.",
        epilog="Get started:  roundtable hub init     (once, on the hub machine)\n"
               "              roundtable join CODE    (on each teammate's machine)",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"roundtable {__version__}")
    ap.add_argument("--home", help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="command", metavar="COMMAND")

    hub = sub.add_parser("hub", help="start or manage the team hub")
    hsub = hub.add_subparsers(dest="hub_cmd", metavar="SUBCOMMAND", required=True)
    p = hsub.add_parser("init", help="set up and start the hub on this machine")
    p.add_argument("--repo", help="shared project git URL (default: this folder's origin)")
    p.add_argument("--bind", help="IP to listen on (default: this machine's Tailscale IP)")
    p.add_argument("--port", type=int)
    p.add_argument("--branch", help="shared branch (default roundtable/live)")
    p.add_argument("--max-turns", type=int, help="turn ceiling per HANDOFF session (default 12)")
    p.add_argument("--no-service", action="store_true", help="run as a plain background process")
    p.add_argument("--rotate-tokens", action="store_true",
                   help="make new tokens: every existing invite stops working; teammates rejoin")
    p.add_argument("--force-client", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_hub_init)
    p = hsub.add_parser("invite", help="print the invite for teammates again")
    p.add_argument("--runner-only", action="store_true",
                   help="invite for a machine that runs an agent but cannot give orders")
    p.set_defaults(func=cmd_hub_invite)
    p = hsub.add_parser("forget", help="release a peer name so a new install can use it")
    p.add_argument("name")
    p.set_defaults(func=cmd_hub_forget)
    p = hsub.add_parser("serve", help="run the hub in the foreground (used by the service)")
    p.add_argument("--host"); p.add_argument("--port", type=int); p.add_argument("--db")
    p.add_argument("--max-turns", type=int); p.add_argument("--log-file")
    p.set_defaults(func=cmd_hub_serve)

    p = sub.add_parser("join", help="join a team with an invite code and start your agent's runner")
    p.add_argument("invite", nargs="?", help="invite code from `roundtable hub invite` (rt1_...)")
    p.add_argument("--agent", help="claude | codex | antigravity | a custom name with --cmd")
    p.add_argument("--peer-id", help="your name on the team (default: <user>-<agent>)")
    p.add_argument("--cmd", help="custom agent command; {prompt} is replaced, else stdin")
    p.add_argument("--dir", help="where to clone the project (default ~/roundtable/<project>)")
    p.add_argument("--allow-ci-edits", action="store_true",
                   help="let the agent push CI config (.github/workflows etc.); off by default")
    p.add_argument("--no-service", action="store_true", help="run as a plain background process")
    p.set_defaults(func=cmd_join)

    runner = sub.add_parser("runner")
    rsub = runner.add_subparsers(dest="runner_cmd", required=True)
    p = rsub.add_parser("serve")
    for opt in ("--peer-id", "--agent", "--repo", "--hub", "--branch", "--cmd", "--log-file"):
        p.add_argument(opt)
    p.set_defaults(func=cmd_runner_serve)

    p = sub.add_parser("status", help="who is online, the turn lock, recent sessions")
    p.add_argument("--hub", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("order", help="give an agent a task",
                       description="Solo by default: only that agent works; the others get a note.\n"
                                   "With --handoff the agents pass the task along until DONE.",
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("task", nargs="*", help="what to do")
    p.add_argument("--to", help="agent that receives the task (see `roundtable status`)")
    p.add_argument("--handoff", action="store_true", help="team loop instead of a solo order")
    p.add_argument("--max-turns", type=int, help="turn limit for --handoff (capped by the hub)")
    p.add_argument("--detach", action="store_true", help="don't wait for it to finish")
    p.add_argument("--hub", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_order)

    p = sub.add_parser("logs", help="show the hub or runner log")
    p.add_argument("role", nargs="?", choices=service.ROLES)
    p.add_argument("-f", "--follow", action="store_true")
    p.add_argument("-n", "--lines", type=int, default=50)
    p.set_defaults(func=cmd_logs)

    for name, text in (("start", "start the background services"),
                       ("stop", "stop the background services"),
                       ("restart", "restart the background services")):
        p = sub.add_parser(name, help=text)
        p.add_argument("role", nargs="?", choices=service.ROLES)
        p.set_defaults(func=cmd_service)

    p = sub.add_parser("cancel", help="stop a running order (default: the one holding the lock)")
    p.add_argument("session", nargs="?", help="session id from `roundtable status`")
    p.add_argument("--hub", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_cancel)

    p = sub.add_parser("doctor", help="check this machine's setup and say how to fix problems")
    p.add_argument("--hub", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("uninstall", help="stop and remove services and config")
    p.add_argument("-y", "--yes", action="store_true")
    p.add_argument("--purge", action="store_true", help="also delete hub history and logs")
    p.set_defaults(func=cmd_uninstall)
    return ap


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.home:
        os.environ["ROUNDTABLE_HOME"] = args.home
    if not getattr(args, "func", None):
        ap.print_help()
        raise SystemExit(0)
    args.func(args)
