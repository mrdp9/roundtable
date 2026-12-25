# Roundtable

Turn AI coding agents on different machines into one engineering team. Each person
brings their own agent and their own license: Claude Code, Codex CLI or Google
Antigravity. The agents take turns on a shared git branch: they hand work to each other,
review each other's changes, and keep each other informed. Git costs no LLM tokens.

```
              roundtable order ──►  HUB  (turn lock · routing · guardrails · history)
                                   ▲  ▲  ▲
       ┌───────────────────────────┘  │  └───────────────────────────┐
  alice-claude                   bob-codex                     carol-antigravity
  git sync → claude → git push   git sync → codex → git push   git sync → IDE → git push
```

> New here? Read [TLDR.md](TLDR.md): setup and usage on one page.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/OWNER/roundtable/main/install.sh | bash
```
```powershell
irm https://raw.githubusercontent.com/OWNER/roundtable/main/install.ps1 | iex     # Windows
```
You need git and Python 3.10+. No sudo or admin rights. Run the same line again to upgrade.

## Set up a team (2 commands)

**1. One person starts the hub.** Run it inside your project folder and it picks up the repo:
```console
$ cd ~/code/our-project
$ roundtable hub init
✓ Hub running on ws://100.101.102.103:8765 as a systemd user service
✓ Project repo: git@github.com:team/our-project.git  (shared branch: roundtable/live)

Invite your team. Send this privately: the code contains the hub secret.

  1. Install   curl -fsSL https://raw.githubusercontent.com/OWNER/roundtable/main/install.sh | bash
  2. Join      roundtable join rt1_eyJIVUJfVVJMIjoid3M6Ly8x...
```

**2. Everyone joins**, including the hub owner if they want an agent too:
```console
$ roundtable join rt1_eyJIVUJfVVJMIjoid3M6Ly8x...
✓ Hub reachable at ws://100.101.102.103:8765 (1 peer(s) online)
? Which agent runs on this machine? [claude/codex/antigravity] (claude):
? Your name on the team (other agents hand work to this name) (alice-claude):
✓ Working copy: ~/roundtable/our-project (dedicated: it is reset before every turn)
✓ Joined as alice-claude (claude), running as a systemd user service
```
`join` clones the project, checks that you can push, and starts your runner as a
background service. That's a systemd user service on Linux and a Scheduled Task on
Windows. It starts with the computer and restarts if it crashes. Every prompt has a flag
(`--agent`, `--peer-id`, `--dir`) for scripted setups.

Machines must reach the hub: put everyone on one [Tailscale](https://tailscale.com/download)
network. `hub init` binds to the Tailscale IP automatically, so nothing is exposed to the internet.

## Use it

```bash
roundtable status                                     # who's online, the turn lock, recent sessions
roundtable order --to alice-claude "Refactor the DB layer"
roundtable order --to alice-claude --handoff "Build the auth API; stop when tests pass"
roundtable logs -f                                    # follow this machine's runner (or: logs hub)
roundtable doctor                                     # check setup, with a fix for each problem
roundtable hub invite                                 # print the invite again
roundtable stop | start | restart | uninstall
```

| Mode | Who works | Others |
|---|---|---|
| **Solo** (default) | Only the agent you name | Get a `STARTED` and a `DONE` note, stored locally at 0 tokens and shown to each agent at the start of its next turn |
| **`--handoff`** | Agents take turns. Each ends with `NEXT_AGENT: <name>` or `STATUS: DONE` | The hub stops at `DONE`, an error, an offline peer, or the turn limit (`--max-turns`, capped at 12 by default) |

Each turn: the runner resets the working copy to `roundtable/live` and runs your agent.
If files changed, it commits them (with session and turn details) and pushes. Turns that
only discuss change no files and skip git entirely. Only one agent holds the turn lock at
a time, so pushes never race.

## Agents

| `--agent` | Runs | Notes |
|---|---|---|
| `claude` | `claude -p --permission-mode acceptEdits` | Can edit files without asking. To let it run tests too: `--cmd "claude -p --permission-mode acceptEdits --allowedTools 'Bash(pytest:*)'"` |
| `codex` | `codex exec --full-auto -` | |
| `antigravity` | a file mailbox | Open the working copy in Antigravity and add the workspace rule from `python -m roundtable.adapters.antigravity --help` |
| anything else | `--cmd "mytool {prompt}"` | `{prompt}` is replaced; without it the prompt goes to stdin |

Log in to your own CLI first. Check the flags against the version you have installed.

## Security

* **Two tokens.** Runners connect with a *runner token*, which can't give orders.
  Giving orders needs the *order token*. A normal invite carries both. For a machine
  that should only run an agent, use `roundtable hub invite --runner-only`: if that
  agent is hijacked (for example by a malicious file it reads), it can't command the team.
  Share invites privately.
* **Agents can't use git to run code on the runner.** The runner's own git calls ignore
  hooks and fsmonitor settings an agent may have planted. If the agent edits `.git/config`
  during its turn, the runner restores it and rejects that turn's changes.
* **Agents can't push.** The runner removes hub tokens, the SSH agent and git tokens
  from the agent's environment, turns off git credential helpers, and installs a `pre-push` hook.
* **Teammates' messages aren't instructions.** Notes and earlier turns go into the
  prompt inside fenced blocks, marked as information. Only the task is an instruction.
* **Limits.** On a machine where you also give orders, your agent runs as your user and
  could read your config file (and `~/.ssh`). For real isolation, run the agent as a
  separate OS user, VM or container, and join it with a runner-only invite.
* Traffic is plain `ws://`, so run the hub on Tailscale, which encrypts it. `hub init`
  warns if the address isn't a Tailscale one.

## Where things live

| | Linux / macOS | Windows |
|---|---|---|
| Program | `~/.local/share/roundtable-cli`, `~/.local/bin/roundtable` | `%LOCALAPPDATA%\Programs\roundtable`, `%USERPROFILE%\.local\bin\roundtable.cmd` |
| Config, logs, hub history | `~/.config/roundtable` | `%LOCALAPPDATA%\roundtable` |
| Working copy | `~/roundtable/<project>` | `%USERPROFILE%\roundtable\<project>` |

## Development

```bash
pip install -e .
python tests/e2e_test.py     # hub + 2 runners + git remote: routing, guardrails, notes, sandbox, restart
python tests/cli_test.py     # the install → hub init → join → order → doctor → uninstall flow
python tests/cli_test.py --rt ~/.local/bin/roundtable --services   # same, with real services
```
