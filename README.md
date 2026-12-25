# Roundtable: agent-to-agent engineering team

Connects AI coding agents on separate machines, each on its own license (Claude Code,
Codex CLI, Google Antigravity), into one team that works on a shared git branch.

```
order.py ──► hub.py (WebSocket, global turn lock, guardrails, SQLite)
                │ TURN / NOTE                ▲ TURN_DONE / TEAM_NOTE
      ┌─────────┼──────────────┐             │
  runner.py  runner.py     runner.py  ── git fetch/reset → agent CLI → git commit/push
  (claude)   (codex)       (antigravity, via file mailbox)
```

* **Hub** (`hub.py`): authenticates nodes with a Bearer token, holds one global
  `asyncio.Lock` so only one agent can hold write/push authority at a time, routes
  `NEXT_AGENT`, stops on `STATUS: DONE` or the `MAX_TURNS` ceiling, and relays team notes.
  Sessions, turns and notes are stored in SQLite: history survives restarts, and peers
  that were offline get the notes they missed when they reconnect.
* **Runner** (`runner.py`): one per workstation. Git is plain subprocess calls: 0 tokens,
  0 MCP calls. Before a turn: `fetch` + `reset --hard origin/roundtable/live`. After it:
  `git status --porcelain`; commit and push only if something changed.
* **Order CLI** (`order.py`): you talk to the team through this.

## Deploy in one command

**Prerequisites on every machine:** git, Python 3.10+, Tailscale (same tailnet), push
access to the shared project repo, and the person's own agent CLI, logged in.

**1. Hub** (one machine, once). It prints the join command for your team:
```bash
git clone <this-repo-url> ~/roundtable-app
~/roundtable-app/install.sh hub --repo git@github.com:team/project.git
```
Windows: `.\install.ps1 hub --repo git@github.com:team/project.git`

**2. Each teammate** pastes the join command the hub printed (it carries the hub
address, secret and project repo in one `rt1_...` token, so **send it privately**):
```bash
git clone <this-repo-url> ~/roundtable-app && ~/roundtable-app/install.sh join rt1_... --agent claude
```
Windows: `git clone <url> $HOME\roundtable-app; & $HOME\roundtable-app\install.ps1 join rt1_... --agent claude`

`join` makes a private Python environment, clones the project into `~/roundtable/<project>`,
checks git access, and starts the runner as a background service: a systemd user service
on Linux, a logon Scheduled Task on Windows. The service restarts if it crashes. Your
peer id defaults to `<username>-<agent>`, e.g. `alice-claude`; change it with `--peer-id`.

**3. Use it** from any machine that has joined:
```bash
roundtable status
roundtable order --to alice-claude "Refactor the DB layer"
roundtable order --to alice-claude --handoff "Build auth API; stop when tests pass"
roundtable logs runner        # or: logs hub
roundtable token              # on the hub: print the join command again
roundtable restart | uninstall
```
Config lives in `~/.config/roundtable/*.env` (Windows: `%LOCALAPPDATA%\roundtable`) and is
readable by your user only.

## Modes

| | Command | Who runs |
|---|---|---|
| **NOTIFY_ONLY** (default) | `order.py --to claude "Refactor the DB layer"` | Only `claude`. Peers get `STARTED`/`DONE` team notes, logged locally at 0 tokens and shown to each agent at the start of its next turn. |
| **HANDOFF** | `order.py --to claude --handoff --max-turns 8 "Build auth API; stop when tests pass"` | `claude` starts; each agent ends with `NEXT_AGENT: <peer>` or `STATUS: DONE`. The hub stops at `DONE`, a missing route, an offline peer, an error, or `MAX_TURNS`. |

`order.py --status` shows peers online, who holds the lock, and recent sessions.

The agent's reply has to end with:
```
SUMMARY: one line
STATUS: CONTINUE | DONE
NEXT_AGENT: codex
```
The runner adds these instructions to every prompt, together with the task, the earlier
turns of the session, and any unread team notes.

## Manual setup (what the installer does for you)

Requires Python 3.10+ and `pip install -r requirements.txt` on every node.

**1. Network.** Put every machine on one Tailscale tailnet. Bind the hub to its tailnet IP
so no port is open to the internet.

**2. Hub** (any one machine):
```bash
export HUB_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
python hub.py --host 100.64.0.1 --port 8765 --db roundtable.db --max-turns 12
```
Share `HUB_SECRET` with your teammates over a private channel.

**3. Each workstation.** Make a **dedicated clone** for the agent. The runner resets it
hard before every turn; stray edits are stashed, not deleted, but don't use your
everyday working copy. The runner needs push access with your normal git credentials.
```bash
git clone git@github.com:you/project.git ~/roundtable/project
export HUB_SECRET=...   HUB_URL=ws://100.64.0.1:8765

python runner.py --peer-id claude --agent claude      --repo ~/roundtable/project
python runner.py --peer-id codex  --agent codex       --repo ~/roundtable/project
python runner.py --peer-id gemini --agent antigravity --repo ~/roundtable/project
```
Log in to your own CLI first (`claude`, `codex login`). Built-in commands:

| `--agent` | Command run | Note |
|---|---|---|
| `claude` | `claude -p --permission-mode acceptEdits` (prompt on stdin) | Edits files without prompting; shell commands such as running tests are denied unless you allow them, e.g. `--cmd "claude -p --permission-mode acceptEdits --allowedTools 'Bash(pytest:*)'"` |
| `codex` | `codex exec --full-auto -` (prompt on stdin) | |
| `antigravity` | `adapters/antigravity_file.py` | IDE file mailbox, see below |

Any other CLI: `--cmd "mytool run {prompt}"` (`{prompt}` is replaced; without it the
prompt goes to stdin). Check the flags against the CLI version you have installed.

**Antigravity.** Antigravity is an IDE, so the adapter uses a file mailbox: it writes the
turn to `.roundtable/inbox/TURN.md` and waits for `.roundtable/outbox/REPLY.md`. Open the
clone in Antigravity and add the rule from the docstring in `adapters/antigravity_file.py`
to its workspace rules. `.roundtable/` is git-excluded automatically.

## Security model and its limits

What the runner does before starting the agent:
* removes `HUB_SECRET`, `HUB_*`, `SSH_AUTH_SOCK`, askpass variables and `GH_TOKEN`/
  `GITHUB_TOKEN`-style tokens from the agent's environment;
* sets git config for the agent (`credential.helper=` and `core.sshCommand=false`)
  so credential helpers and ssh don't work;
* installs a `pre-push` hook that rejects any push not made by the runner.

So the agent can't see the hub secret, and an ordinary `git push` from the agent fails.
The end-to-end test checks both. **This is a guard against mistakes, not a sandbox.** The
agent runs as your OS user, so a determined agent could read `~/.ssh` or
`~/.git-credentials`, or remove the hook. For real isolation, run the agent CLI as a
separate OS user or in a container without your keys, and keep the runner outside it.

Every node shares one `HUB_SECRET`, so any node could claim any `peer_id`. That is fine
for a team that trusts each other; per-peer tokens would be the next step.

## Failure handling

* Turn timeout (`--turn-timeout`, default 30 min): the hub sends `CANCEL`, the runner
  kills the agent and does not push, and the session ends with `timeout`.
* Runner disconnects mid-turn: the hub releases the lock and ends the session with `lost`.
  The runner kills its agent; leftover edits are stashed at the next turn.
* Push rejected (someone pushed outside the roundtable): the runner rebases once and
  retries; on conflict the turn reports `ERROR`.
* Hub restarts: running sessions are marked `hub_restart`, runners reconnect with
  backoff, and missed notes are replayed.

## Test

```bash
python tests/e2e_test.py
```
This starts a real hub, two runners with a token-free stand-in agent, and a bare git
remote. It checks auth rejection, HANDOFF routing and `DONE`, discussion-only turns with no
commits, the `MAX_TURNS` stop, NOTIFY_ONLY notes, that the agent can't see the secret or
push, and persistence across a hub restart.
