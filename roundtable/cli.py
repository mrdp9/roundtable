"""The `roundtable` command."""
from __future__ import annotations

import argparse
import asyncio
import atexit
import getpass
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from roundtable import GITHUB_REPO, __version__, config, control, gitsafe, invite, service
from roundtable.control import Control, ControlError
from roundtable.protocol import PEER_ID_RE

# Windows: don't flash a console window for each program we start (the runner has none).
NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

# Push --dry-run target for access checks. Testing the live branch would fail as non-fast-forward
# whenever teammates have pushed; a ref that never exists tests only permission (dry run creates nothing).
ACCESS_CHECK_REF = "refs/heads/roundtable/access-check"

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
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
                          creationflags=NO_WINDOW)


def installed_agents() -> list[str]:
    return [a for a in ("claude", "codex") if shutil.which(a)]


def default_peer_id(agent: str) -> str:
    raw = f"{getpass.getuser()}-{agent}".lower()
    return re.sub(r"[^a-z0-9_.-]", "-", raw)[:32].strip("-.") or agent


def name_free(peer: str, team: dict, inst: str) -> bool:
    """A name is usable if this install already holds it exactly, or nobody holds it. Names
    that differ only in case share one team file on Windows and macOS, so they count as taken."""
    if peer in team:
        return (team[peer] or {}).get("instance") == inst
    return not any(n.lower() == peer.lower() for n in team)


def agent_exe(runner_cfg: dict) -> str:
    """The agent program a join set up: the first word of its command, quotes respected."""
    from roundtable.runner import AGENT_PRESETS, split_cmd
    if runner_cfg.get("cmd"):
        return split_cmd(runner_cfg["cmd"])[0]
    return AGENT_PRESETS.get(runner_cfg["agent"], ["?"])[0]


def run_async(coro):
    try:
        return asyncio.run(coro)
    except KeyboardInterrupt:
        raise SystemExit(130)


def me(cfg) -> str:
    """Who this machine is on the team: its agent's name, else the OS user."""
    return cfg.get("runner", {}).get("peer_id") or re.sub(r"[^A-Za-z0-9_.-]", "-", getpass.getuser())


def control_for(repo: str, who: str, role: str = "cli") -> Control:
    return Control(control.default_home_clone(config.home(), repo, role), repo, who=who)


def team_control(cfg) -> Control:
    """This machine's up-to-date copy of the team's control branch."""
    repo = cfg.get("team", {}).get("repo")
    if not repo:
        fail("this machine is not set up yet.\n"
             "  Start a team:  roundtable init        (in your project folder)\n"
             "  Join a team:   roundtable join <code>")
    ctl = control_for(repo, me(cfg))
    try:
        ctl.clone()
        ctl.pull(force=True)
    except ControlError as e:
        fail(f"cannot read the team's state from {repo}: {e}")
    return ctl


def ready_file() -> Path:
    return config.home() / "runner-ready"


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


def invite_text(repo: str) -> str:
    raw = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main"
    return (
        "Share this join code with your team. It holds no passwords: only people who can\n"
        "push to the repo can take part, so add them as collaborators on it first.\n\n"
        f"  1. Install   curl -fsSL {raw}/install.sh | bash\n"
        f"               Windows: irm {raw}/install.ps1 | iex\n"
        f"  2. Join      roundtable join {invite.encode(repo)}\n\n"
        "  Each person runs it on their own computer, or in a GitHub Codespace of the repo.\n")


# ------------------------------------------------------------------ init
def cmd_init(a):
    cfg = config.load()
    origin = git("remote", "get-url", "origin").stdout.strip() or None
    repo = a.repo or cfg.get("team", {}).get("repo") or ask(
        "Project repo your team's agents will work on", default=origin)
    try:
        invite.encode(repo)
    except ValueError as e:
        fail(str(e))
    ctl = control_for(repo, me(cfg))
    try:
        exists = ctl.exists_remotely()
    except ControlError as e:
        fail(f"{e}\n  Check the address and that you can access the repo.")
    if exists:
        try:
            ctl.clone()
        except ControlError as e:
            fail(str(e))
        ok(f"{repo} already has a Roundtable team: reusing it")
    else:
        shutil.rmtree(ctl.path, ignore_errors=True)
        settings = {**control.SETTINGS,
                    "live_branch": a.branch or control.SETTINGS["live_branch"],
                    "max_turns": a.max_turns or control.SETTINGS["max_turns"]}
        try:
            ctl.create(settings)
        except ControlError as e:
            shutil.rmtree(ctl.path, ignore_errors=True)
            fail(f"could not create the team: {e}\n  You need push access to {repo}.")
        ok(f"Team created in {repo} (branch {control.BRANCH}: orders, turns and every "
           "conversation are kept there as commits)")
    cfg["team"] = {"repo": repo}
    config.save(cfg)
    print()
    print(invite_text(repo))
    info("Want an agent on this machine too? Run the join command above here as well.")


def cmd_invite(a):
    repo = config.load().get("team", {}).get("repo")
    if not repo:
        fail("no team on this machine: run `roundtable init` in your project folder first")
    print(invite_text(repo))


def setup_serve_logging(log_file: str | None, name: str):
    handlers = [RotatingFileHandler(log_file, maxBytes=5 * 2**20, backupCount=3,
                                    encoding="utf-8")] if log_file else [logging.StreamHandler()]
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format=f"%(asctime)s {name} %(message)s")
    pid = config.pid_path(name)
    pid.write_text(str(os.getpid()))
    atexit.register(lambda: pid.unlink(missing_ok=True))



# ------------------------------------------------------------------ join
def cmd_join(a):
    from roundtable.runner import AGENT_PRESETS
    code = a.invite or ask("Paste the join code (starts with rt2_)")
    try:
        repo = invite.decode(code)
    except ValueError as e:
        fail(f"{e}. Ask the person who started the team to run `roundtable invite`.")
    cfg = config.load()
    ctl = control_for(repo, me(cfg))
    try:
        if not ctl.exists_remotely():
            fail(f"{repo} has no Roundtable team yet: whoever owns it runs `roundtable init` first")
        ctl.clone()
        ctl.pull(force=True)
    except ControlError as e:
        fail(f"{e}\n  Do you have access to this repo? Ask the owner to add you as a collaborator.")
    if ctl._git("push", "--dry-run", "-q", "origin", f"HEAD:refs/heads/{control.BRANCH}",
                check=False).returncode != 0:
        fail(f"you can read {repo} but not push to it: ask the owner to give you write access")
    team = ctl.team()
    ok(f"Connected to your team ({len(team)} agent(s) so far)")

    # Use the one agent CLI installed here; ask only when it's ambiguous.
    found = installed_agents()
    if a.agent:
        agent = a.agent
    elif len(found) == 1:
        agent = found[0]
        ok(f"Found the {agent} CLI on this machine: using it")
    elif len(found) > 1 and not interactive():
        fail(f"several agent CLIs are installed ({', '.join(found)}): choose one with --agent, e.g. --agent {found[1]}")
    else:
        agent = ask("Which agent runs on this machine?", default=found[0] if found else None,
                    choices=["claude", "codex", "antigravity"])
    if not a.cmd:
        if agent not in AGENT_PRESETS:
            fail(f"'{agent}' has no built-in command; pass --cmd \"your-cli {{prompt}}\"")
        if agent in ("claude", "codex") and not shutil.which(agent):
            fail(f"the {agent} CLI is not on your PATH. Install it and log in first, then rerun.")

    # A name belongs to the install that first used it.
    inst = control.instance_hash(cfg["instance"])
    peer = a.peer_id
    if not peer:
        base = default_peer_id(agent)
        peer = next(n for n in [base] + [f"{base[:29]}-{i}" for i in range(2, 100)]
                    if name_free(n, team, inst))
    if not PEER_ID_RE.match(peer):
        fail(f"invalid name '{peer}': use letters, digits, '.', '_' or '-' (max 32)")
    if not name_free(peer, team, inst):
        close = next((n for n in team if n != peer and n.lower() == peer.lower()), None)
        if close:
            fail(f"'{peer}' is too close to an existing name '{close}'. Pick another name with --peer-id.")
        fail(f"'{peer}' is another teammate's agent. Pick another name with --peer-id.")
    ctl.who = peer

    def register(root):
        f = root / "team" / f"{peer}.json"
        old = control.read_json(f)
        now = {p.stem: control.read_json(p) for p in (root / "team").glob("*.json")}
        if not name_free(peer, now, inst):
            raise ControlError(f"'{peer}' was just taken by another teammate; rerun with --peer-id")
        entry = {"peer": peer, "agent": agent, "instance": inst,
                 "joined": (old or {}).get("joined", time.time())}
        if old == entry:
            return False, None
        control.write_json(f, entry)
        return True, None
    try:
        ctl.transact(register, f"{peer} joins the team ({agent})")
    except ControlError as e:
        fail(str(e))

    name = Path(repo.rstrip("/")).name.removesuffix(".git") or "project"
    workdir = Path(a.dir or Path.home() / "roundtable" / name).expanduser()
    if not (workdir / ".git").is_dir():
        info(f"Cloning the project into {workdir}")
        p = git("clone", "-q", repo, str(workdir))
        if p.returncode != 0:
            fail(f"git clone failed: {p.stderr.strip()}")
    dry = git("push", "--dry-run", "-q", "origin", f"HEAD:{ACCESS_CHECK_REF}", cwd=workdir)
    if dry.returncode != 0:
        warn(f"git push --dry-run failed; your agent's work cannot be pushed until it works:\n  "
             f"{dry.stderr.strip()}")
    ok(f"Working copy: {workdir} (dedicated: it is reset before every turn)")

    cfg["team"] = {"repo": repo}
    cfg["runner"] = {"peer_id": peer, "agent": agent, "repo_dir": str(workdir), "cmd": a.cmd,
                     "allow_ci": a.allow_ci_edits}
    config.save(cfg)
    ready_file().unlink(missing_ok=True)
    kind = start_service("runner", a.no_service)
    if not wait_until(ready_file().exists, 90):
        print(tail(config.log_path("runner"), 20), file=sys.stderr)
        fail(f"the runner did not start. Log: {config.log_path('runner')}")
    ok(f"Joined as {_c('1', peer)} ({agent}), running as {service.describe(kind)}")
    info(f"Teammates give your agent work with: roundtable order --to {peer} \"...\"")
    if agent == "antigravity":
        from roundtable.adapters import antigravity
        info(f"Open {workdir} in Antigravity and add this to its workspace rules. Someone must "
             "keep the IDE open: turns wait for it.\n" + antigravity.RULE)
    if os.environ.get("CODESPACES"):
        warn("In a Codespace, the runner stops when the codespace stops (after it sits idle). "
             "Raise the idle timeout in your GitHub settings, or keep the codespace open.")
    print()
    info(f"Try it:  roundtable order --to {peer} \"Summarize this repo in README_AGENT.md\"")
    info("Team:    roundtable status")


def cmd_runner_serve(a):
    from roundtable.runner import Runner
    cfg = config.load()
    r = cfg.get("runner", {})
    setup_serve_logging(a.log_file, "runner")
    try:
        runner = Runner(
            peer_id=r["peer_id"], agent=r["agent"], repo=r["repo_dir"],
            control=control_for(cfg["team"]["repo"], r["peer_id"], role="runner"),
            cmd=r.get("cmd"), allow_ci=bool(r.get("allow_ci")), ready_file=ready_file())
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
    ctl = team_control(cfg)
    if "runner" in cfg:
        state = "running" if service.running_pid("runner") else _c("31", "stopped")
        print(f"This machine: {cfg['runner']['peer_id']} ({state})\n")
    print_status(ctl)


def cmd_order(a):
    from roundtable.client import follow, place_order
    cfg = config.load()
    ctl = team_control(cfg)
    to = a.to
    if not to:
        team = list(ctl.team())
        if not team:
            fail("nobody has joined the team yet")
        to = ask("Send to which agent?", default=team[0] if len(team) == 1 else None, choices=team)
    task = " ".join(a.task) if a.task else ask("Task")
    try:
        order = place_order(ctl, to, task, a.handoff, a.max_turns, me(cfg))
    except ControlError as e:
        fail(f"order rejected: {e}", code=2)
    print(f"session {order['id']}: {order['mode']}, max {order['max_turns']} turn(s)", flush=True)
    if a.detach:
        return
    raise SystemExit(follow(ctl, order["id"], min(3.0, control.poll_seconds())))


def cmd_cancel(a):
    from roundtable.client import cancel
    cfg = config.load()
    try:
        sid = cancel(team_control(cfg), a.session, me(cfg))
    except ControlError as e:
        fail(f"cancel refused: {e}")
    ok(f"session {sid} cancelled: its agent stops within a few seconds and nothing more is pushed")


def configured_roles(cfg, role=None) -> list[str]:
    roles = [role] if role else [r for r in service.ROLES if r in cfg]
    if not roles:
        fail("nothing is set up on this machine yet")
    return roles


def cmd_logs(a):
    role = "runner"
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
    repo = cfg.get("team", {}).get("repo")
    if not repo:
        check("set up", False, "run `roundtable init` or `roundtable join <code>`")
        raise SystemExit(1)
    ctl = control_for(repo, me(cfg))
    try:
        ctl.clone()
        ctl.pull(force=True)
        reachable = True
    except ControlError:
        reachable = False
    check(f"team state readable from {repo}", reachable, "check your git access to the repo")
    if reachable:
        check("you can push to the team's control branch",
              ctl._git("push", "--dry-run", "-q", "origin", f"HEAD:refs/heads/{control.BRANCH}",
                       check=False).returncode == 0, "ask the repo owner for write access")
    r = cfg.get("runner")
    if r:
        check("runner running", service.running_pid("runner"),
              f"`roundtable start`; log: {config.log_path('runner')}")
        if reachable:
            check(f"'{r['peer_id']}' is on the team", r["peer_id"] in ctl.team(), "rerun `roundtable join`")
        exe = agent_exe(r)
        check(f"agent command '{exe}' found", shutil.which(exe) or Path(exe).exists(),
              f"install {r['agent']} and log in")
        wd = Path(r["repo_dir"])
        check(f"working copy {wd}", (wd / ".git").is_dir(), "rerun `roundtable join`")
        if (wd / ".git").is_dir() and reachable:
            check("git can push the shared code branch",
                  git("push", "--dry-run", "-q", "origin",
                      f"HEAD:{ACCESS_CHECK_REF}", cwd=wd).returncode == 0,
                  "you need push access to the project repo")
    print()
    if problems:
        fail(f"{problems} problem(s) found")
    ok("all good")


def cmd_uninstall(a):
    cfg = config.load()
    if not a.yes and not confirm("Stop Roundtable on this machine and remove its service and config?"):
        fail("cancelled")
    for role in service.ROLES:
        service.remove(role)
    config.config_path().unlink(missing_ok=True)
    ok("service and config removed")
    if a.purge:
        shutil.rmtree(config.home(), ignore_errors=True)
        ok(f"deleted {config.home()} (logs and local copies of team state)")
    else:
        info(f"kept logs in {config.home()} (use --purge to delete)")
    if cfg.get("runner", {}).get("repo_dir"):
        info(f"kept your working copy {cfg['runner']['repo_dir']}")
    info("the team's history stays in the repo, on branch " + control.BRANCH)
    info("to remove the program itself: " + (
        r"delete %LOCALAPPDATA%\Programs\roundtable and %USERPROFILE%\.local\bin\roundtable.cmd"
        if sys.platform == "win32" else
        "rm -rf ~/.local/share/roundtable-cli ~/.local/bin/roundtable"))


# ------------------------------------------------------------------ parser
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="roundtable",
        description="Connect AI coding agents on separate machines into one team, through git.",
        epilog="Get started:  roundtable init         (once, in your project folder)\n"
               "              roundtable join CODE    (on each teammate's machine or Codespace)",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"roundtable {__version__}")
    ap.add_argument("--home", help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("init", help="start a team in a project repo and print its join code")
    p.add_argument("--repo", help="project git URL (default: this folder's origin)")
    p.add_argument("--branch", help="shared code branch (default roundtable/live)")
    p.add_argument("--max-turns", type=int, help="turn ceiling per --handoff session (default 12)")
    p.set_defaults(func=cmd_init)
    p = sub.add_parser("invite", help="print the join code again")
    p.set_defaults(func=cmd_invite)

    p = sub.add_parser("join", help="join a team with its code and start your agent's runner")
    p.add_argument("invite", nargs="?", help="join code from `roundtable invite` (rt2_...)")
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
    p.add_argument("--log-file")
    p.set_defaults(func=cmd_runner_serve)

    p = sub.add_parser("status", help="the team, the turn lock, recent sessions")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("order", help="give an agent a task",
                       description="Solo by default: only that agent works; the others see it in their notes.\n"
                                   "With --handoff the agents pass the task along until DONE.",
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("task", nargs="*", help="what to do")
    p.add_argument("--to", help="agent that receives the task (see `roundtable status`)")
    p.add_argument("--handoff", action="store_true", help="team loop instead of a solo order")
    p.add_argument("--max-turns", type=int, help="turn limit for --handoff (capped by the team)")
    p.add_argument("--detach", action="store_true", help="don't wait for it to finish")
    p.set_defaults(func=cmd_order)

    p = sub.add_parser("cancel", help="stop a running order (default: the one holding the lock)")
    p.add_argument("session", nargs="?", help="session id from `roundtable status`")
    p.set_defaults(func=cmd_cancel)

    p = sub.add_parser("logs", help="show the runner log")
    p.add_argument("role", nargs="?", choices=service.ROLES, help=argparse.SUPPRESS)
    p.add_argument("-f", "--follow", action="store_true")
    p.add_argument("-n", "--lines", type=int, default=50)
    p.set_defaults(func=cmd_logs)

    for name, text in (("start", "start the runner"), ("stop", "stop the runner"),
                       ("restart", "restart the runner")):
        p = sub.add_parser(name, help=text)
        p.add_argument("role", nargs="?", choices=service.ROLES, help=argparse.SUPPRESS)
        p.set_defaults(func=cmd_service)

    p = sub.add_parser("doctor", help="check this machine's setup and say how to fix problems")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("uninstall", help="stop and remove the runner service and config")
    p.add_argument("-y", "--yes", action="store_true")
    p.add_argument("--purge", action="store_true", help="also delete logs")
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
