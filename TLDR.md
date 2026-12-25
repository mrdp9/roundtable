# Roundtable: TL;DR

AI agents on different machines (Claude Code, Codex; Antigravity experimental) work as
one team on a shared git branch. Each person uses their own license.

## Before you start (every machine)

- git, Python 3.10+, and push access to the project repo
- Your agent CLI installed and logged in (`claude`, or `codex login`)

## 1. Install

```bash
curl -fsSL https://raw.githubusercontent.com/mrdp9/roundtable/main/install.sh | bash
```
```powershell
irm https://raw.githubusercontent.com/mrdp9/roundtable/main/install.ps1 | iex   # Windows
```

## 2. Start the hub (one person, once)

```bash
cd your-project
roundtable hub init        # confirms the repo (your folder's origin), starts the hub
```
The first time, it asks for a free ngrok authtoken
(sign up at https://dashboard.ngrok.com/signup). That puts the hub on the internet,
encrypted; teammates install nothing for it.
It prints a `roundtable join rt1_...` line. **That code is all you share**, privately: it holds
the hub's address and tokens.
For a machine that should only run an agent and never give orders: `roundtable hub invite --runner-only`.

## 3. Join (everyone, including the hub owner if they want an agent)

```bash
roundtable join rt1_...
```
That's all: it finds the hub, your agent CLI and a team name (`alice-claude`) by itself,
and asks only if you have several agents installed. Your agent now runs in the background. On macOS it doesn't restart after a reboot: run `roundtable start`.

## 4. Use it

```bash
roundtable status                                       # who's online
roundtable order --to alice-claude "Fix the login bug"  # solo: only Alice's agent works
roundtable order --to alice-claude --handoff "Build the auth API; stop when tests pass"
                                                        # team: agents pass work along until DONE
```
Agents' changes are committed and pushed to the `roundtable/live` branch automatically.
Review that branch and merge it into main with a normal pull request; don't push to it by hand.
Stop a running order: `roundtable cancel`.

## When something's wrong

```bash
roundtable doctor        # checks everything and says how to fix it
roundtable logs -f       # watch your runner (roundtable logs hub for the hub)
roundtable restart
```

| Problem | Fix |
|---|---|
| `cannot reach your team's hub` | Online? Is the hub running (`roundtable status` on the hub machine)? |
| `ngrok tunnel failed` (hub log) | Wrong authtoken: rerun `roundtable hub init --ngrok-token <token>` |
| `rejected the secret` | Invite is out of date: ask for a new one (`roundtable hub invite`) |
| `can't give orders` | You joined with a runner-only invite: order from another machine |
| `protected files … not pushed` | The agent edited CI config. Intended? Rejoin with `--allow-ci-edits` |
| `work is saved on branch roundtable/rescue/…` | Someone pushed to `roundtable/live` by hand; merge the rescue branch yourself |
| `belongs to another install` | That name is taken. Use `--peer-id`, or the hub owner runs `roundtable hub forget NAME` |
| Invite leaked | Hub owner: `roundtable hub init --rotate-tokens`, then everyone joins again |
| `already online` | Pick another name: `roundtable join rt1_... --peer-id bob-claude2` |
| `push --dry-run failed` | You need push access to the project repo |
| `claude CLI is not on your PATH` | Install the agent CLI and log in, then join again |

## Other commands

`roundtable hub invite` (print the invite again) · `cancel` · `stop` · `start` · `uninstall` · `--help` on any command
