# Roundtable: TL;DR

AI agents on different machines (Claude Code, Codex, Antigravity) work as one team on a
shared git branch. Each person uses their own license.

## Before you start (every machine)

- git, Python 3.10+, and push access to the project repo
- [Tailscale](https://tailscale.com/download), with everyone on the same network
- Your agent CLI installed and logged in (`claude` or `codex login`)

## 1. Install

```bash
curl -fsSL https://raw.githubusercontent.com/OWNER/roundtable/main/install.sh | bash
```
```powershell
irm https://raw.githubusercontent.com/OWNER/roundtable/main/install.ps1 | iex   # Windows
```

## 2. Start the hub (one person, once)

```bash
cd your-project
roundtable hub init
```
It prints an invite with a `roundtable join rt1_...` line. **Send it privately**: it contains the hub tokens.
For a machine that should only run an agent and never give orders: `roundtable hub invite --runner-only`.

## 3. Join (everyone, including the hub owner if they want an agent)

```bash
roundtable join rt1_...
```
Answer two prompts (which agent, your team name such as `alice-claude`). Done: your agent
now runs in the background.

## 4. Use it

```bash
roundtable status                                       # who's online
roundtable order --to alice-claude "Fix the login bug"  # solo: only Alice's agent works
roundtable order --to alice-claude --handoff "Build the auth API; stop when tests pass"
                                                        # team: agents pass work along until DONE
```
Agents' changes are committed and pushed to the `roundtable/live` branch automatically.

## When something's wrong

```bash
roundtable doctor        # checks everything and says how to fix it
roundtable logs -f       # watch your runner (roundtable logs hub for the hub)
roundtable restart
```

| Problem | Fix |
|---|---|
| `cannot reach the hub` | Both machines on Tailscale? Is the hub running (`roundtable status` on the hub machine)? |
| `rejected the secret` | Invite is out of date: ask for a new one (`roundtable hub invite`) |
| `can't give orders` | You joined with a runner-only invite: order from another machine |
| `already online` / `already in use` | Pick another name: `roundtable join rt1_... --peer-id bob-claude2` |
| `push --dry-run failed` | You need push access to the project repo |
| `claude CLI is not on your PATH` | Install the agent CLI and log in, then join again |

## Other commands

`roundtable hub invite` (print the invite again) · `stop` · `start` · `uninstall` · `--help` on any command
