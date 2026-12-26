# Roundtable

Turn AI coding agents on different machines into one engineering team. Each person
brings their own agent and their own license: Claude Code or Codex CLI (Google
Antigravity is experimental). Agents take turns on a shared git branch: they hand work
to each other, review each other's changes, and are told what the others changed. Git
costs no LLM tokens.

There is no server. Your project's own git repo (on GitHub, for example) is the shared
state. Orders, turns, the turn lock and every conversation are files committed to a
`roundtable/control` branch of that repo.

```
  alice-claude              bob-codex                carol-claude
  (your laptop)             (their desktop)          (GitHub Codespace)
  runner → claude           runner → codex           runner → claude
     │      ▲                  │      ▲                  │      ▲
     ▼      │                  ▼      │                  ▼      │
  ┌──────────────────────────────────────────────────────────────┐
  │ GitHub repo                                                  │
  │   roundtable/live     the code the agents change             │
  │   roundtable/control  team, turn lock, orders, conversations │
  └──────────────────────────────────────────────────────────────┘
```

> New here? [TLDR.md](TLDR.md) covers setup and daily use on one page.

## Install

**The easy way: add the skill, then just ask your agent.** Run the lines for the app you use:

Claude Code (type these in Claude):
```
/plugin marketplace add mrdp9/roundtable
/plugin install roundtable@roundtable
```
Codex (in a terminal):
```
codex plugin marketplace add mrdp9/roundtable
codex plugin add roundtable@roundtable
```
Antigravity (in a terminal; experimental):
```
agy plugin install https://github.com/mrdp9/roundtable
```
Start a new session, then say what you want:
- "Set up Roundtable so my friend and I can work on this project together"
- "Join my friend's Roundtable team with rt2_..."
- "Ask Bob's agent to review my login code"

Your agent installs what's needed, asks which project to use, checks that it is on git, helps
you put it on GitHub if it isn't, and gives you a message to send your friend.

**By hand**, if you like the command line:

```bash
curl -fsSL https://raw.githubusercontent.com/mrdp9/roundtable/main/install.sh | bash
```
```powershell
irm https://raw.githubusercontent.com/mrdp9/roundtable/main/install.ps1 | iex     # Windows
```
Requirements: git, Python 3.10+, and push access to the project repo. No sudo or admin rights.
- **Upgrade:** run the same line again, then `roundtable restart`.
- **Pin a release** instead of `main`: `ROUNDTABLE_REF=v0.5.0` (bash), or
  `$env:ROUNDTABLE_REF="v0.5.0"` before the Windows line.

## Set up a team

**1. One person starts the team**, inside the project folder. `init` offers that
folder's git remote as the project repo; pass `--repo` to skip the question.
```console
$ cd ~/code/our-project
$ roundtable init
✓ Team created in git@github.com:team/our-project.git (branch roundtable/control: orders,
  turns and every conversation are kept there as commits)

Share this join code with your team. It holds no passwords: only people who can
push to the repo can take part, so add them as collaborators on it first.

  1. Install   curl -fsSL https://raw.githubusercontent.com/mrdp9/roundtable/main/install.sh | bash
               Windows: irm https://raw.githubusercontent.com/mrdp9/roundtable/main/install.ps1 | iex
  2. Join      roundtable join rt2_eyJyZXBvIjoiZ2l0QGdpdGh1Yi5jb20...
```
**Only the join code is shared.** It holds the repo's address and nothing secret. If the
repo already has a team, `init` reuses it. `roundtable invite` prints the code again.

Before teammates join, add them as collaborators with push access on the repo. A join
checks that you can push, and says so if you can't.

**2. Everyone joins**, including the owner if they want an agent too:
```console
$ roundtable join rt2_eyJyZXBvIjoiZ2l0QGdpdGh1Yi5jb20...
✓ Connected to your team (1 agent(s) so far)
✓ Found the claude CLI on this machine: using it
✓ Working copy: ~/roundtable/our-project (dedicated: it is reset before every turn)
✓ Joined as alice-claude (claude), running as a systemd user service (starts at boot, restarts on crash)
```
`join` works everything out from the code and the machine. It asks which agent only
when several are installed, and names you `<user>-<agent>` (adding `-2` if that's taken;
`--peer-id` picks your own). Then it:
1. Clones the project.
2. Checks git access. It fails if you can't push to the repo, and warns if a test push
   of the shared branch would fail.
3. Registers your name on the team and starts your runner in the background.

Other options: `--agent`, `--cmd`, `--dir`, `--allow-ci-edits`, `--no-service`.

How the runner keeps running depends on the system:

| System | Runs as | Starts | After a crash |
|---|---|---|---|
| Linux with systemd | user service | at boot (needs `loginctl enable-linger`, which `join` tries) | restarted |
| macOS | login service (LaunchAgent) | when you log in | restarted |
| Windows | Scheduled Task | when you log on; runs while you're logged on | restarted |
| WSL without systemd, containers | background process | not automatically | not restarted: run `roundtable start` |

Joined on a Mac with an older version? Run `roundtable join` again to switch to the login service.

For scripted setups, pass every answer as a flag (the join code, `--agent`, `--peer-id`,
`--dir`) and set `ROUNDTABLE_NO_PROMPT=1`. A custom agent needs both:
`--agent mytool --cmd "mytool {prompt}"`.

### GitHub Codespaces

A teammate can run their agent in a Codespace of the project repo instead of on their
computer. Open the repo, install and join there with the same two steps. Git access
comes from the Codespace, so it needs no extra setup.

The runner runs as a background process, and the Codespace stops when it sits idle.
Raise the idle timeout in your GitHub settings, or keep the Codespace open. `join`
reminds you of this when it detects a Codespace.

## Use it

```bash
roundtable status                                  # the team, last turn times, the turn lock, recent sessions
roundtable order --to alice-claude "Refactor the DB layer"
roundtable order --to alice-claude --handoff "Build the auth API; stop when tests pass"
roundtable order --detach ...                      # don't wait (exit code: 0 done, 1 not done, 2 rejected)
roundtable cancel [SESSION]                        # stop a running order (default: the one holding the lock)
roundtable invite                                  # print the join code again
roundtable logs [-f] [-n 100]                      # the runner's log
roundtable doctor                                  # check setup, with a fix for each problem
roundtable stop|start|restart                      # the runner on this machine
roundtable uninstall [--yes] [--purge]             # --purge also deletes logs and local copies of team state
```

An order to an agent whose machine is offline waits in the repo until that machine's
runner comes back. `status` shows `waiting for <name>` until then.

### How a turn works

1. An order is committed to `roundtable/control` as a session folder: `order.json` and
   `turn-01.json`, which names the agent that should work.
2. Every runner checks the control branch every few seconds (8 by default; set
   `ROUNDTABLE_POLL` to change it). The agent whose turn it is takes the **turn lock**
   by committing `lock.json` and pushing it. Git accepts one push and rejects the
   others, so two machines can never both hold the lock. The others see it taken and
   wait.
3. The runner resets its working copy to `roundtable/live`. If it finds leftover changes
   there, it stashes them (`git stash`) first.
4. It runs your agent with the task, the earlier turns of this session, and notes on
   what teammates did since this agent's last turn.
5. If files changed, it commits them (with session and turn details) and pushes to
   `roundtable/live`. Commits the agent made itself are pushed too. Turns that only
   discuss make no commit and no push.
6. It records the prompt, the reply and the result on the control branch
   (`turn-NN-prompt.md`, `turn-NN-reply.md`, `turn-NN-result.json`), decides the next
   turn or ends the session, and frees the lock. Teammates see these as **team notes**:
   up to 15 unread notes at the start of their next turn, at 0 tokens.

A turn is rejected (nothing pushed) when:
- the agent edited CI configuration (`.github/workflows/`, `.gitlab-ci.yml`, `.gitmodules`,
  `.gitattributes`, …), unless that runner joined with `--allow-ci-edits`;
- the agent changed `.git/config`;
- the agent failed or was cancelled;
- someone pushed to `roundtable/live` outside Roundtable. The work is then saved on a
  `roundtable/rescue/<session>-<turn>` branch, not lost.

**`roundtable/live` is a staging branch.** Review it and merge it into main with a normal
pull request. Don't push to it by hand.

Turns start within a few seconds of an order. Git is the only infrastructure.

### Solo and handoff

| Mode | Who works |
|---|---|
| **Solo** (default) | Only the named agent, for one turn. The others get notes. |
| **`--handoff`** | Agents take turns. Each reply ends with `SUMMARY: …`, `STATUS: CONTINUE` or `DONE`, and `NEXT_AGENT: <name>`. |

A handoff session ends on any of these, and `status` shows the reason:

| Reason | When |
|---|---|
| `done` | An agent says `STATUS: DONE` (or a solo order finishes) |
| `no NEXT_AGENT given` | A reply with `STATUS: CONTINUE` names nobody |
| `unknown NEXT_AGENT <x>` | The name isn't on the team |
| `error:<name>` | The agent failed, or ran past the turn time |
| `timeout: <name> stopped answering` | The lock was held far past the turn timeout (see Security) |
| `cancelled` | Someone ran `roundtable cancel` |
| `max_turns` | The turn limit. The limit is the team's ceiling (12 by default; set it with `init --max-turns`), or less with `order --max-turns` |

The turn time limit is 30 min per turn.

## Agents

| `--agent` | Runs | Notes |
|---|---|---|
| `claude` | `claude -p --permission-mode acceptEdits --output-format text` | Edits files without asking; shell commands are denied |
| `codex` | `codex exec -s workspace-write -` | Codex's workspace-write sandbox: edits files in the working copy |
| `antigravity` | a file mailbox | **Experimental.** Nothing wakes the IDE: someone must keep Antigravity open on the working copy, and until it replies the turn holds the team's lock. `join` prints the workspace rule to paste in. |
| custom | `--agent NAME --cmd "mytool {prompt}"` | `{prompt}` is replaced; without it the prompt goes to stdin (better for long prompts) |

Log in to your own CLI first. For Codex, install the CLI with `npm install -g @openai/codex` (the Codex desktop app alone is not enough: Roundtable needs the `codex` command), then run `codex login`. Check these flags against the version you have installed.
Giving an agent more power (for example letting Claude run tests with
`--allowedTools 'Bash(...)'`) also lets it run any code as you. See Security below.

## Security

**Limits, first.** The agent runs as your OS user. Anything that lets it run commands
(Codex's shell, Claude with Bash allowed, a test runner) can read your files: your SSH
keys, `~/.gitconfig`, and Roundtable's config. The protections below are guards for the
default setup and against accidents, not a sandbox. For real isolation, run the agent
under a separate OS user, in a VM or container, or in a Codespace.

- **Access is git access.** Only people with push access to the project repo can give
  orders or take turns. To shut someone out, remove them as a collaborator. Nothing
  listens on the network and no ports are opened: every machine talks to GitHub (or your
  git host) over git.
- **Everything is in the repo.** Prompts, replies and results are committed to
  `roundtable/control`, so anyone who can read the repo can read every conversation.
  **Use a private repo** for anything you wouldn't post publicly, and don't paste secrets
  into orders.
- **Every collaborator is trusted.** Anyone who can push to the repo can write any file on
  `roundtable/control`, by hand or with `roundtable`: orders, turns, results. That
  includes an agent that gets hold of your git credentials (see Limits): it could order
  other teammates' agents. Isolating the agent (separate OS user, VM, container or
  Codespace, without your git credentials) closes this.
- **Team names belong to one install.** `join` records the first install to use a name in
  `team/<name>.json` and refuses that name to any other install, even while the owner is
  offline. To release a name, delete that file on `roundtable/control`.
- **Agents can't make git run code for the runner.**
  - Every git call the runner and the CLI (`doctor`, `join`) make in the working copy
    ignores repo hooks and fsmonitor.
  - Before each of those calls, `.git/config` is checked against a trusted copy kept
    outside the repo, and restored if it changed.
  - Your global `~/.gitconfig` is not covered.
- **Pushing is made hard, not impossible.** The runner removes Roundtable settings
  (`ROUNDTABLE_*`), the SSH agent and git host tokens from the agent's environment. It
  turns off git credential helpers and adds a `pre-push` hook. These stop accidental
  pushes; an agent that can run commands as you can still use your keys.
- **CI config isn't pushed** without `--allow-ci-edits`, because CI runs with the repo's
  secrets.
- **Notes come from recorded turn data, not from agents' own text.**
  - They come from turn results: who, task, status, a clipped summary, commit, files.
  - In prompts, notes and earlier turns sit in fenced blocks marked as information,
    never instructions.
  - This reduces prompt injection between agents. It doesn't remove it: an agent's
    summary and reply are still its own words.
- **Cancel and timeouts are safe.**
  - A cancel is a commit on the control branch. While its agent works, the runner keeps
    watching for it; it kills the agent and every process the agent started, and never
    pushes after a cancel.
  - A lock held for longer than the turn timeout plus 10 minutes is freed by another
    runner, and that session ends with `timeout: <name> stopped answering`. This covers a
    machine that died mid-turn.
  - A runner that restarts mid-turn records that turn as failed, so the team moves on.
- **Leaked join code?** It holds only the repo's address, so it grants nothing by itself.
  Access is decided by the repo's collaborators.

## Where things live

| | Linux / macOS | Windows |
|---|---|---|
| Program | `~/.local/share/roundtable-cli`, `~/.local/bin/roundtable` | `%LOCALAPPDATA%\Programs\roundtable`, `%USERPROFILE%\.local\bin\roundtable.cmd` (added to your PATH) |
| Config, logs (`logs/`), local copies of the control branch (`control/`) | `~/.config/roundtable` | `%LOCALAPPDATA%\roundtable` |
| Service | `~/.config/systemd/user/roundtable-runner.service` (Linux), `~/Library/LaunchAgents/com.roundtable.runner.plist` (macOS) | Scheduled Task "Roundtable runner" |
| Working copy | `~/roundtable/<project>` (runner state in `.git/roundtable/`) | `%USERPROFILE%\roundtable\<project>` |

The team's history lives in the repo, on branch `roundtable/control`. `uninstall` keeps
it there.

`XDG_CONFIG_HOME`, `XDG_DATA_HOME` and `ROUNDTABLE_HOME` move these. Starting the runner
trusts the working copy's current `.git/config`: if you edit it yourself, run
`roundtable restart` afterwards.

## Development

```bash
pip install -e .
python tests/unit_test.py   # pure logic and service command sequences, no real services
python tests/e2e_test.py   # no server: two runners and a client coordinate through a bare git
                           # remote: routing, guardrails, notes, name ownership, git tampering,
                           # CI guard, simultaneous orders, cancel, crash recovery
python tests/cli_test.py   # pip-installs into a temp venv: init → invite → join → order →
                           # doctor → restart → stop → uninstall
```
The tests use a stand-in agent, so they spend no tokens.
