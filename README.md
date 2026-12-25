# Roundtable

Turn AI coding agents on different machines into one engineering team. Each person
brings their own agent and their own license: Claude Code or Codex CLI (Google
Antigravity is experimental). Agents take turns on a shared git branch: they hand work
to each other, review each other's changes, and are told what the others changed. Git
costs no LLM tokens.

```
              roundtable order ──►  HUB  (turn lock · routing · guardrails · history)
                                   ▲  ▲  ▲
       ┌───────────────────────────┘  │  └───────────────────────────┐
  alice-claude                   bob-codex                      carol-claude
  git sync → claude → git push   git sync → codex → git push   git sync → claude → git push
```

> New here? [TLDR.md](TLDR.md) covers setup and daily use on one page.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/mrdp9/roundtable/main/install.sh | bash
```
```powershell
irm https://raw.githubusercontent.com/mrdp9/roundtable/main/install.ps1 | iex     # Windows
```
Requirements: git and Python 3.10+. No sudo or admin rights.
- **Upgrade:** run the same line again, then `roundtable restart`.
- **Pin a release** instead of `main`: `ROUNDTABLE_REF=v0.3.0` (bash), or
  `$env:ROUNDTABLE_REF="v0.3.0"` before the Windows line.

## Set up a team

**1. One person starts the hub**, inside the project folder. `hub init` offers that
folder's git remote as the shared repo; pass `--repo` to skip the question.
```console
$ cd ~/code/our-project
$ roundtable hub init
? Shared project repo your team's agents will push to (git@github.com:team/our-project.git):
› Teammates reach the hub over the internet through ngrok (free, encrypted; they install nothing).
? Paste your ngrok authtoken:
✓ Hub running as a systemd user service (starts at boot, restarts on crash), reachable over the internet through ngrok (encrypted)
✓ Project repo: git@github.com:team/our-project.git  (shared branch: roundtable/live)

Invite your team. Send it privately: the code contains hub tokens.

  1. Install   curl -fsSL https://raw.githubusercontent.com/mrdp9/roundtable/main/install.sh | bash
               Windows: irm https://raw.githubusercontent.com/mrdp9/roundtable/main/install.ps1 | iex
  2. Join      roundtable join rt1_eyJIVUJfVVJMIjoid3NzOi8v...
```
**Only the join code is shared.** The hub's address is inside it; teammates never see or
type a URL.

How teammates reach the hub (they install nothing for any of these):
- **ngrok (default).** The hub owner makes a free account at https://dashboard.ngrok.com/signup
  and pastes its authtoken once (or sets `NGROK_AUTHTOKEN`, or passes `--ngrok-token`). The
  hub listens only on 127.0.0.1 and opens the tunnel itself. The free address is
  permanent, so invites keep working after restarts. Traffic is TLS (`wss://`).
- **Your own HTTPS front end** (a Cloudflare named tunnel, a reverse proxy):
  `--public-url wss://hub.example.com` pointed at `127.0.0.1:8765`.
- **One LAN or VPN:** `--bind <ip>`. Plain `ws://`: use only on a network you trust.

Other options: `--port`, `--branch`, `--max-turns`.

**2. Everyone joins**, including the hub owner if they want an agent too:
```console
$ roundtable join rt1_eyJIVUJfVVJMIjoid3NzOi8v...
✓ Connected to your team's hub (1 teammate(s) online)
✓ Found the claude CLI on this machine: using it
✓ Working copy: ~/roundtable/our-project (dedicated: it is reset before every turn)
✓ Joined as alice-claude (claude), running as a systemd user service (starts at boot, restarts on crash)
```
`join` works everything out from the code and the machine. It asks which agent only
when several are installed, and names you `<user>-<agent>` (adding `-2` if that's taken;
`--peer-id` picks your own). Then it:
1. Clones the project.
2. Checks git access. It warns if a test push would fail.
3. Starts your runner in the background.

How the runner keeps running depends on the system:

| System | Runs as | Starts | After a crash |
|---|---|---|---|
| Linux with systemd | user service | at boot (needs `loginctl enable-linger`, which `join` tries) | restarted |
| Windows | Scheduled Task | when you log on; runs while you're logged on | restarted |
| macOS, WSL without systemd, containers | background process | not automatically | not restarted: run `roundtable start` |

For scripted setups, pass every answer as a flag (the invite code, `--agent`, `--peer-id`,
`--dir`) and set `ROUNDTABLE_NO_PROMPT=1`. A custom agent needs both:
`--agent mytool --cmd "mytool {prompt}"`.


## Use it

```bash
roundtable status                                  # who's online, the turn lock, recent sessions
roundtable order --to alice-claude "Refactor the DB layer"
roundtable order --to alice-claude --handoff "Build the auth API; stop when tests pass"
roundtable order --detach ...                      # don't wait (exit code: 0 done, 1 not done, 2 rejected)
roundtable cancel [SESSION]                        # stop a running order (default: the one holding the lock)
roundtable logs [hub|runner] [-f] [-n 100]
roundtable doctor                                  # check setup, with a fix for each problem
roundtable stop|start|restart [hub|runner]
roundtable uninstall [--yes] [--purge]             # --purge also deletes hub history and logs
```
Hub owner only:
```bash
roundtable hub invite [--runner-only]              # print the invite again
roundtable hub init --rotate-tokens                # new tokens: old invites stop working, everyone rejoins
roundtable hub forget NAME                         # release a team name so a new install can use it
```

### How a turn works

1. The hub gives one agent the **turn lock**. Only one turn runs at a time across the
   team, so pushes don't race. A long turn makes other orders wait. `status` shows who
   holds the lock.
2. The runner fetches `roundtable/live`. If it finds leftover changes in the working
   copy, it stashes them (`git stash`); then it resets the copy to the branch.
3. It runs your agent with the task, the earlier turns of this session, and notes on
   what teammates did since this agent's last turn.
4. If files changed, it commits them (with session and turn details) and pushes. Commits
   the agent made itself are pushed too. Turns that only discuss make no commit and no push.
5. The hub tells everyone else in a short **team note** (who, what, commit, files).
   Notes are stored locally at 0 tokens. Each agent sees up to 15 unread notes at the
   start of its next turn.

A turn is rejected (nothing pushed) when:
- the agent edited CI configuration (`.github/workflows/`, `.gitlab-ci.yml`, `.gitmodules`,
  `.gitattributes`, …), unless that runner joined with `--allow-ci-edits`;
- the agent changed `.git/config`;
- the agent failed or was cancelled;
- someone pushed to `roundtable/live` outside Roundtable. The work is then saved on a
  `roundtable/rescue/<session>-<turn>` branch, not lost.

**`roundtable/live` is a staging branch.** Review it and merge it into main with a normal
pull request. Don't push to it by hand.

### Solo and handoff

| Mode | Who works |
|---|---|
| **Solo** (default) | Only the named agent, for one turn. The others get notes. |
| **`--handoff`** | Agents take turns. Each reply ends with `SUMMARY: …`, `STATUS: CONTINUE` or `DONE`, and `NEXT_AGENT: <name>`. |

A handoff session ends on any of these:
- `STATUS: DONE`;
- a missing `NEXT_AGENT`;
- an offline peer;
- an error;
- a timeout (30 min per turn);
- a lost runner;
- `cancel`;
- a hub restart;
- the turn limit. The limit is the hub's ceiling (12 by default; set it with
  `hub init --max-turns`), or less with `order --max-turns`.

## Agents

| `--agent` | Runs | Notes |
|---|---|---|
| `claude` | `claude -p --permission-mode acceptEdits --output-format text` | Edits files without asking; shell commands are denied |
| `codex` | `codex exec --full-auto -` | Codex's own sandbox: workspace writes |
| `antigravity` | a file mailbox | **Experimental.** Nothing wakes the IDE: someone must keep Antigravity open on the working copy, and until it replies the turn holds the team's lock. `join` prints the workspace rule to paste in. |
| custom | `--agent NAME --cmd "mytool {prompt}"` | `{prompt}` is replaced; without it the prompt goes to stdin (better for long prompts) |

Log in to your own CLI first, and check these flags against the version you have installed.
Giving an agent more power (for example letting Claude run tests with
`--allowedTools 'Bash(...)'`) also lets it run any code as you. See Security below.

## Security

**Limits, first.** The agent runs as your OS user. Anything that lets it run commands
(Codex's shell, Claude with Bash allowed, a test runner) can read your files: your SSH
keys, `~/.gitconfig`, and Roundtable's config with its tokens. The protections below are
guards for the default setup and against accidents, not a sandbox. For real isolation, run
the agent on a separate OS user, VM or container that holds only a **runner-only invite**
(`roundtable hub invite --runner-only`).

- **Two tokens.**
  - Runners use a *runner token*. It can't give orders or cancel them.
  - Giving orders needs the *order token*. A normal invite carries both.
  - A hijacked agent on a runner-only machine can still answer its own turns and route
    handoffs, but it can't start work on other machines.
- **Team names belong to one install.** The first install to use a name owns it, even
  while it's offline. Another machine with the runner token can't take it over.
  `hub forget NAME` releases it.
- **Agents can't make git run code for the runner.**
  - Every git call the runner and the CLI (`doctor`, `join`) make in the working copy
    ignores repo hooks and fsmonitor.
  - Before each of those calls, `.git/config` is checked against a trusted copy kept
    outside the repo, and restored if it changed.
  - Your global `~/.gitconfig` is not covered.
- **Pushing is made hard, not impossible.** The runner removes hub tokens (`HUB_*`,
  `ROUNDTABLE_*`), the SSH agent and git host tokens from the agent's environment. It
  turns off git credential helpers and adds a `pre-push` hook. These stop accidental
  pushes; an agent that can run commands as you can still use your keys.
- **CI config isn't pushed** without `--allow-ci-edits`, because CI runs with the repo's
  secrets.
- **Notes are written by the hub, not relayed.**
  - They come from turn data: who, task, status, a clipped summary, commit, files.
  - In prompts, notes and earlier turns sit in fenced blocks marked as information,
    never instructions.
  - This reduces prompt injection between agents. It doesn't remove it: an agent's
    summary and reply are still its own words.
- **Cancel and timeouts are safe.**
  - The hub keeps the lock until a cancelled runner confirms it stopped, or cuts that
    runner off after 2 minutes.
  - The runner kills the agent and every process it started, and never pushes without
    the hub.
- **On the internet.** With ngrok, the hub accepts only TLS connections through the tunnel,
  and each one must carry a 256-bit hub token before anything else happens. ngrok ends
  the TLS, so ngrok itself can read the traffic (tasks, notes, tokens); if that's not
  acceptable, use `--public-url` with a front end you control. ngrok's free plan
  limits traffic (about 1 GB a month): plenty for orders and notes, since code moves
  through git, not the hub.
- **Leaked invite?** `roundtable hub init --rotate-tokens`, then everyone rejoins.

## Where things live

| | Linux / macOS | Windows |
|---|---|---|
| Program | `~/.local/share/roundtable-cli`, `~/.local/bin/roundtable` | `%LOCALAPPDATA%\Programs\roundtable`, `%USERPROFILE%\.local\bin\roundtable.cmd` (added to your PATH) |
| Config, logs (`logs/`), hub history (`hub.db`) | `~/.config/roundtable` | `%LOCALAPPDATA%\roundtable` |
| Services | `~/.config/systemd/user/roundtable-{hub,runner}.service` | Scheduled Tasks "Roundtable hub", "Roundtable runner" |
| Working copy | `~/roundtable/<project>` (runner state in `.git/roundtable/`) | `%USERPROFILE%\roundtable\<project>` |

`XDG_CONFIG_HOME`, `XDG_DATA_HOME` and `ROUNDTABLE_HOME` move these. Starting the runner
trusts the working copy's current `.git/config`: if you edit it yourself, run
`roundtable restart` afterwards.

## Development

```bash
pip install -e .
python tests/e2e_test.py   # hub + 2 runners + git remote: routing, guardrails, notes, tokens,
                           # name ownership, git tampering, CI guard, cancel, hub restart
python tests/cli_test.py   # pip-installs into a temp venv: hub init → invite → join → order →
                           # doctor → restart → stop → uninstall
python tests/cli_test.py --rt ~/.local/bin/roundtable --services   # same, with real services
```
The tests use a stand-in agent, so they spend no tokens.

**Why a hub and not just git?** Git alone could carry orders, for example as files on a
control branch. But every runner would have to poll for them. The hub gives instant
routing, a live view of each session (`order` follows it), a turn lock, and cancel. If
that isn't worth running a small server for your team, a git-only mode is a reasonable
alternative.
