#!/usr/bin/env python3
"""Roundtable sidecar daemon: one per workstation, next to one agent CLI.

On each TURN from the hub it:
  1. pre-turn : git fetch + reset --hard to <remote>/<branch> (stashing any stray edits)
  2. runs the local agent CLI (your own login / API key) with a scrubbed environment
  3. post-turn: if anything changed, git add/commit/push with turn metadata
  4. reports STATUS / NEXT_AGENT / SUMMARY back to the hub, and a TEAM_NOTE to peers

Git costs zero LLM tokens: it is all subprocess calls here. Team notes from
peers are written to local files only; they reach the agent's context the next
time this agent is actually given a turn.

    HUB_SECRET=... python runner.py --peer-id claude --agent claude \
        --repo ~/work/project --hub ws://100.x.y.z:8765
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from protocol import (
    CONTINUE,
    DONE,
    ERROR,
    HANDOFF,
    PROTOCOL_VERSION,
    decode,
    encode,
    parse_directives,
)

log = logging.getLogger("runner")
HERE = Path(__file__).resolve().parent

# Command templates. "{prompt}" in an argument is replaced by the prompt;
# without it the prompt is sent on stdin. Override with --cmd.
AGENT_PRESETS = {
    "claude": ["claude", "-p", "--permission-mode", "acceptEdits", "--output-format", "text"],
    "codex": ["codex", "exec", "--full-auto", "-"],
    "antigravity": [sys.executable, str(HERE / "adapters" / "antigravity_file.py")],
}

# Never handed to the agent process.
SECRET_ENV = {
    "HUB_SECRET", "HUB_HOST", "HUB_URL", "HUB_BIND",
    "SSH_AUTH_SOCK", "SSH_AGENT_PID", "SSH_ASKPASS", "GIT_ASKPASS",
    "GIT_SSH", "GIT_SSH_COMMAND", "GIT_CREDENTIAL_HELPER",
    "GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITLAB_TOKEN", "GL_TOKEN",
    "BITBUCKET_TOKEN", "ROUNDTABLE_RUNNER_PUSH",
}

HOOK_MARKER = "# roundtable-guard"
PRE_PUSH_HOOK = f"""#!/bin/sh
{HOOK_MARKER}
# Installed by runner.py: only the runner may push from this clone.
if [ "$ROUNDTABLE_RUNNER_PUSH" != "1" ]; then
  echo "roundtable: pushes are made by the runner after your turn; do not push yourself." >&2
  exit 1
fi
"""

PROMPT = """\
You are "{peer_id}" ({agent}), one engineer on an AI team that shares a git repository.
Teammates: {teammates}
Session {session_id} | Turn {turn} of {max_turns} | Mode: {mode}

{mode_rules}
Rules for every turn:
- Work only in the current directory. Do NOT run git commit, git push, or change branches:
  the sidecar commits and pushes your file changes automatically when your turn ends.
- A turn with no file changes is fine (discussion, review, planning).
- Keep your reply concise: teammates read it as the transcript.
{notes}{transcript}
=== TASK ===
{task}

End your reply with these lines, exactly:
{footer}
"""

HANDOFF_RULES = """\
This is a HANDOFF session: you are one of several agents taking turns on the task.
Do your part, then hand off to the teammate best placed to continue (for example to
review your change or run the tests), or declare the whole task finished.
"""

NOTIFY_RULES = """\
This is a solo order: you own this task alone and no teammate will be woken.
Teammates will be told what you changed through a team note.
"""


def resolve_cmd(cmd: list[str]) -> list[str]:
    exe = shutil.which(cmd[0])
    if exe is None:
        raise SystemExit(f"agent command not found on PATH: {cmd[0]}")
    return [exe, *cmd[1:]]


def agent_env() -> dict:
    """Environment for the agent: no hub secrets, no git credentials."""
    env = {k: v for k, v in os.environ.items()
           if k not in SECRET_ENV and not k.startswith("GIT_CONFIG")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    # Disable credential helpers and ssh for any git the agent runs.
    overrides = {"credential.helper": "", "core.sshCommand": "false"}
    env["GIT_CONFIG_COUNT"] = str(len(overrides))
    for i, (k, v) in enumerate(overrides.items()):
        env[f"GIT_CONFIG_KEY_{i}"] = k
        env[f"GIT_CONFIG_VALUE_{i}"] = v
    return env


class GitError(RuntimeError):
    pass


class Runner:
    def __init__(self, args):
        self.peer_id = args.peer_id
        self.agent = args.agent
        self.repo = Path(args.repo).resolve()
        self.remote = args.remote
        self.branch = args.branch
        self.hub_url = args.hub
        self.secret = os.environ.get("HUB_SECRET", "")
        self.agent_timeout = args.agent_timeout
        self.author_email = args.author_email or f"{self.peer_id}@roundtable.local"
        if args.cmd:
            cmd = shlex.split(args.cmd)
        elif self.agent in AGENT_PRESETS:
            cmd = AGENT_PRESETS[self.agent]
        else:
            raise SystemExit(f"no preset for agent {self.agent!r}; pass --cmd")
        self.cmd = resolve_cmd(cmd)

        self.state_dir = self.repo / ".git" / "roundtable"
        self.state_file = self.state_dir / "state.json"
        self.notes_jsonl = self.state_dir / "notes.jsonl"
        self.notes_md = self.state_dir / "TEAM_NOTES.md"
        self.state = {"last_note_id": 0, "consumed_note_id": 0}

        self.ws = None
        self.turn_task: asyncio.Task | None = None
        self.current: tuple[str, int] | None = None
        self.cancelled = False
        self.proc: asyncio.subprocess.Process | None = None

    # ------------------------------------------------------------ state
    def load_state(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if self.state_file.exists():
            self.state.update(json.loads(self.state_file.read_text(encoding="utf-8")))

    def save_state(self):
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state), encoding="utf-8")
        tmp.replace(self.state_file)

    def store_note(self, note: dict):
        """Passive, zero-token logging of a peer's team note."""
        if note["id"] <= self.state["last_note_id"]:
            return
        with self.notes_jsonl.open("a", encoding="utf-8") as f:
            f.write(json.dumps(note) + "\n")
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(note["ts"]))
        with self.notes_md.open("a", encoding="utf-8") as f:
            f.write(f"- [{stamp}] **{note['from']}** {note['kind']}: {note['body']}\n")
        self.state["last_note_id"] = note["id"]
        self.save_state()
        log.info("note #%d from %s: %s", note["id"], note["from"], note["body"][:100])

    def unread_notes(self, session_id: str) -> list[dict]:
        if not self.notes_jsonl.exists():
            return []
        out = []
        for line in self.notes_jsonl.read_text(encoding="utf-8").splitlines():
            note = json.loads(line)
            if note["id"] > self.state["consumed_note_id"] and note.get("session_id") != session_id:
                out.append(note)
        return out[-30:]

    # -------------------------------------------------------------- git
    async def git(self, *args, check=True, push=False) -> str:
        env = dict(os.environ)
        if push:
            env["ROUNDTABLE_RUNNER_PUSH"] = "1"
        cmd = ["git", "-C", str(self.repo),
               "-c", f"user.name={self.peer_id}", "-c", f"user.email={self.author_email}", *args]
        p = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True,
                                    env=env, encoding="utf-8", errors="replace")
        if check and p.returncode != 0:
            raise GitError(f"git {' '.join(args)} failed: {p.stderr.strip() or p.stdout.strip()}")
        return p.stdout.strip() if p.returncode == 0 else ""

    async def bootstrap_git(self):
        if not (self.repo / ".git").is_dir():
            raise SystemExit(f"{self.repo} is not a git clone")
        # Keep adapter mailboxes out of commits.
        exclude = self.repo / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        if ".roundtable/" not in text.splitlines():
            exclude.write_text(text.rstrip("\n") + "\n.roundtable/\n", encoding="utf-8")
        # Guard hook so the agent cannot push on its own.
        hooks = Path(await self.git("rev-parse", "--git-path", "hooks"))
        if not hooks.is_absolute():
            hooks = self.repo / hooks
        hooks.mkdir(parents=True, exist_ok=True)
        hook = hooks / "pre-push"
        if hook.exists() and HOOK_MARKER not in hook.read_text(encoding="utf-8", errors="replace"):
            log.warning("existing pre-push hook kept; agent push guard NOT installed")
        else:
            hook.write_text(PRE_PUSH_HOOK, encoding="utf-8", newline="\n")
            hook.chmod(0o755)
        # Make sure the shared branch exists on the remote.
        await self.git("fetch", "--prune", self.remote)
        if not await self.git("ls-remote", "--heads", self.remote, self.branch):
            log.info("creating %s/%s from current HEAD", self.remote, self.branch)
            try:
                await self.git("push", self.remote, f"HEAD:refs/heads/{self.branch}", push=True)
            except GitError:
                # Another runner may have created it at the same moment.
                if not await self.git("ls-remote", "--heads", self.remote, self.branch):
                    raise
            await self.git("fetch", self.remote)

    async def pre_turn(self) -> str:
        await self.git("fetch", "--prune", self.remote)
        if await self.git("status", "--porcelain"):
            label = f"roundtable autostash {time.strftime('%Y%m%d-%H%M%S')}"
            await self.git("stash", "push", "--include-untracked", "-m", label)
            log.warning("stray local changes stashed as %r", label)
        target = f"{self.remote}/{self.branch}"
        await self.git("checkout", "-B", self.branch, target)
        await self.git("reset", "--hard", target)
        return await self.git("rev-parse", "HEAD")

    async def post_turn(self, base: str, session_id: str, turn: int, mode: str,
                        summary: str) -> tuple[str | None, list[str]]:
        dirty = await self.git("status", "--porcelain")
        head = await self.git("rev-parse", "HEAD")
        if not dirty and head == base:
            return None, []  # discussion-only turn: no git at all
        if self.cancelled:
            raise GitError("turn cancelled by hub; not committing")
        if dirty:
            await self.git("add", "-A")
            msg = (f"[roundtable] {self.peer_id}: {summary[:72]}\n\n"
                   f"{summary}\n\n"
                   f"Roundtable-Session: {session_id}\n"
                   f"Roundtable-Turn: {turn}\n"
                   f"Roundtable-Mode: {mode}\n"
                   f"Roundtable-Agent: {self.agent}\n"
                   f"Roundtable-Peer: {self.peer_id}\n")
            await self.git("commit", "--no-verify", "-q", "-m", msg)
        files = (await self.git("diff", "--name-only", base, "HEAD")).splitlines()
        try:
            await self.git("push", self.remote, f"HEAD:refs/heads/{self.branch}", push=True)
        except GitError:
            # Someone pushed outside the roundtable; replay our commits on top once.
            log.warning("push rejected; rebasing onto %s/%s and retrying", self.remote, self.branch)
            await self.git("fetch", self.remote)
            try:
                await self.git("rebase", f"{self.remote}/{self.branch}")
            except GitError:
                await self.git("rebase", "--abort", check=False)
                raise
            await self.git("push", self.remote, f"HEAD:refs/heads/{self.branch}", push=True)
        return await self.git("rev-parse", "HEAD"), files

    # ------------------------------------------------------------ agent
    def build_prompt(self, turn: dict) -> tuple[str, list[dict]]:
        teammates = ", ".join(f"{p['peer_id']} ({p['agent']})" for p in turn["peers"]
                              if p["peer_id"] != self.peer_id) or "(none online)"
        notes = self.unread_notes(turn["session_id"])
        notes_txt = ""
        if notes:
            lines = "\n".join(f"- {n['from']} [{n['kind']}]: {n['body']}" for n in notes)
            notes_txt = f"\n=== TEAM NOTES SINCE YOUR LAST TURN ===\n{lines}\n"
        transcript_txt = ""
        if turn.get("transcript"):
            parts = []
            for t in turn["transcript"]:
                body = (t.get("output_tail") or "").strip()[-1500:]
                commit = f" (commit {t['commit_sha'][:8]})" if t.get("commit_sha") else ""
                parts.append(f"--- turn {t['n']}: {t['peer_id']} [{t['status']}]{commit}\n{body}")
            transcript_txt = "\n=== EARLIER TURNS IN THIS SESSION ===\n" + "\n".join(parts) + "\n"
        if turn["mode"] == HANDOFF:
            ids = "|".join(p["peer_id"] for p in turn["peers"]) or "<peer_id>"
            footer = ("SUMMARY: <one line describing what you did>\n"
                      "STATUS: CONTINUE or DONE\n"
                      f"NEXT_AGENT: <one of {ids}>   (omit when STATUS is DONE)")
            rules = HANDOFF_RULES
        else:
            footer = "SUMMARY: <one line describing what you did>"
            rules = NOTIFY_RULES
        prompt = PROMPT.format(
            peer_id=self.peer_id, agent=self.agent, teammates=teammates,
            session_id=turn["session_id"], turn=turn["turn"], max_turns=turn["max_turns"],
            mode=turn["mode"], mode_rules=rules, notes=notes_txt, transcript=transcript_txt,
            task=turn["task"], footer=footer)
        return prompt, notes

    async def run_agent(self, prompt: str) -> tuple[int, str, str]:
        use_stdin = not any("{prompt}" in a for a in self.cmd)
        argv = [a.replace("{prompt}", prompt) for a in self.cmd]
        self.proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(self.repo), env=agent_env(),
            stdin=asyncio.subprocess.PIPE if use_stdin else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(
                self.proc.communicate(prompt.encode() if use_stdin else None),
                timeout=self.agent_timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            self.kill_agent()
            raise
        finally:
            rc = self.proc.returncode
            self.proc = None
        return rc, out.decode(errors="replace"), err.decode(errors="replace")

    def kill_agent(self):
        if self.proc and self.proc.returncode is None:
            log.warning("killing agent process %d", self.proc.pid)
            self.proc.kill()

    # ------------------------------------------------------------- turns
    async def send(self, msg: dict):
        if self.ws is not None:
            try:
                await self.ws.send(encode(msg))
            except ConnectionClosed:
                log.warning("could not send %s: hub connection closed", msg["type"])

    async def note(self, kind: str, turn: dict, body: str):
        await self.send({"type": "TEAM_NOTE", "kind": kind, "session_id": turn["session_id"],
                         "turn": turn["turn"], "body": body})

    async def handle_turn(self, turn: dict):
        sid, n, mode = turn["session_id"], turn["turn"], turn["mode"]
        self.current, self.cancelled = (sid, n), False
        log.info("turn %s#%d (%s) started", sid, n, mode)
        task_line = " ".join(turn["task"].split())[:160]
        result = {"type": "TURN_DONE", "session_id": sid, "turn": n}
        try:
            await self.note("STARTED", turn, f"started {mode} turn {n}: {task_line}")
            base = await self.pre_turn()
            prompt, consumed = self.build_prompt(turn)
            rc, out, err = await self.run_agent(prompt)
            d = parse_directives(out)
            summary = d["summary"] or (out.strip().splitlines() or ["(no output)"])[0][:200]
            if rc != 0:
                raise RuntimeError(f"agent exited {rc}: {(err or out).strip()[-500:]}")
            if self.cancelled:
                raise RuntimeError("turn cancelled by hub")
            commit, files = await self.post_turn(base, sid, n, mode, summary)
            if consumed:
                self.state["consumed_note_id"] = max(self.state["consumed_note_id"],
                                                     max(x["id"] for x in consumed))
                self.save_state()
            status = d["status"] or (DONE if mode != HANDOFF else CONTINUE)
            result.update(status=status, next_agent=d["next_agent"], summary=summary,
                          output_tail=out[-4000:], commit=commit, files=files)
            changed = f" [{commit[:8]}: {len(files)} file(s): {', '.join(files[:8])}]" if commit \
                else " [no file changes]"
            await self.note("DONE", turn, f"{summary}{changed}")
            log.info("turn %s#%d done: %s%s", sid, n, summary, changed)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.error("turn %s#%d failed: %s", sid, n, e)
            result.update(status=ERROR, summary=str(e)[:500], output_tail=str(e)[-4000:])
            await self.note("DONE", turn, f"turn failed: {str(e)[:300]}")
        finally:
            self.current = None
        await self.send(result)

    async def on_message(self, msg: dict):
        t = msg["type"]
        if t == "WELCOME":
            log.info("connected; peers online: %s",
                     ", ".join(p["peer_id"] for p in msg["peers"]))
        elif t == "NOTE":
            self.store_note(msg["note"])
        elif t == "TURN":
            if self.turn_task and not self.turn_task.done():
                log.error("hub sent a TURN while one is running; ignoring")
                return
            self.turn_task = asyncio.create_task(self.handle_turn(msg))
        elif t == "CANCEL":
            if self.current == (msg.get("session_id"), msg.get("turn")):
                log.warning("hub cancelled turn %s#%s", *self.current)
                self.cancelled = True
                self.kill_agent()

    async def serve(self):
        self.load_state()
        await self.bootstrap_git()
        backoff = 1
        while True:
            try:
                async with connect(self.hub_url,
                                   additional_headers={"Authorization": f"Bearer {self.secret}"},
                                   ping_interval=20, ping_timeout=20,
                                   max_size=8 * 2**20) as ws:
                    self.ws, backoff = ws, 1
                    await ws.send(encode({
                        "type": "HELLO", "protocol": PROTOCOL_VERSION, "role": "peer",
                        "peer_id": self.peer_id, "agent": self.agent,
                        "last_note_id": self.state["last_note_id"]}))
                    async for raw in ws:
                        await self.on_message(decode(raw))
            except InvalidStatus as e:
                if e.response.status_code == 401:
                    raise SystemExit("hub rejected HUB_SECRET")
                log.warning("hub refused connection: %s", e)
            except (OSError, ConnectionClosed, asyncio.TimeoutError) as e:
                log.warning("hub connection lost: %s", e)
            finally:
                self.ws = None
                # Without the hub we no longer hold the lock: stop and do not push.
                if self.turn_task and not self.turn_task.done():
                    self.cancelled = True
                    self.kill_agent()
                    self.turn_task.cancel()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)


def main():
    ap = argparse.ArgumentParser(description="Roundtable sidecar daemon")
    env = os.environ.get
    ap.add_argument("--peer-id", default=env("PEER_ID"),
                    help="this node's name on the team, e.g. claude  [env PEER_ID]")
    ap.add_argument("--agent", default=env("AGENT"),
                    help="claude | codex | antigravity | custom  [env AGENT]")
    ap.add_argument("--repo", default=env("REPO_DIR"),
                    help="path to a dedicated clone for this agent  [env REPO_DIR]")
    ap.add_argument("--hub", default=env("HUB_URL", "ws://127.0.0.1:8765"))
    ap.add_argument("--remote", default="origin")
    ap.add_argument("--branch", default=env("HUB_BRANCH", "roundtable/live"))
    ap.add_argument("--cmd", default=env("AGENT_CMD") or None,
                    help="agent command line; {prompt} is replaced, else stdin is used [env AGENT_CMD]")
    ap.add_argument("--agent-timeout", type=float, default=1700,
                    help="seconds before the agent is killed (keep below the hub's turn timeout)")
    ap.add_argument("--author-email")
    args = ap.parse_args()
    for name in ("peer_id", "agent", "repo"):
        if not getattr(args, name):
            ap.error(f"--{name.replace('_', '-')} is required")
    logging.basicConfig(level=logging.INFO,
                        format=f"%(asctime)s runner[{args.peer_id}] %(message)s")
    if len(os.environ.get("HUB_SECRET", "")) < 16:
        raise SystemExit("set HUB_SECRET (same value as the hub)")
    try:
        asyncio.run(Runner(args).serve())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
