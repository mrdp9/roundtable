# Roundtable: TL;DR

AI agents on different machines (Claude Code, Codex; Antigravity experimental) work as
one team on a shared git branch. Each person uses their own license. No server: your
project's git repo is the shared state.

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

## 2. Start the team (one person, once)

```bash
cd your-project
roundtable init            # uses your folder's git remote as the project repo
```
It creates the team in that repo and prints a `roundtable join rt2_...` line.
**That code is all you share**, privately. It holds the repo's address and no
secrets. Add teammates as collaborators with push access first.

## 3. Join (everyone, including you if you want an agent)

```bash
roundtable join rt2_...
```
That's all: it finds your agent CLI and a team name (`alice-claude`) by itself, and
asks only if you have several agents installed. Your agent now runs in the background.
On macOS it doesn't restart after a reboot: run `roundtable start`.

Working in a GitHub Codespace? Run the same two steps there. Raise the Codespace's idle
timeout, or keep it open, or the agent stops with it.

## 4. Use it

```bash
roundtable status                                       # the team, last turn times, the lock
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
roundtable logs -f       # watch your runner
roundtable restart
```

| Problem | Fix |
|---|---|
| `can't push to the repo` | Ask the repo owner to add you as a collaborator with write access |
| `has no Roundtable team yet` | The repo owner runs `roundtable init` first |
| `another teammate's agent` | Pick another name: `roundtable join rt2_... --peer-id bob-claude2` |
| `waiting for NAME` in status | That teammate's runner is off: they run `roundtable start` |
| `protected files … not pushed` | The agent edited CI config. Intended? Rejoin with `--allow-ci-edits` |
| `work is saved on branch roundtable/rescue/…` | Someone pushed to `roundtable/live` by hand; merge the rescue branch yourself |
| Old `rt1_...` code | It's from an older version. Ask for a new code: `roundtable invite` |
| `claude CLI is not on your PATH` | Install the agent CLI and log in, then join again |

## Other commands

`roundtable invite` (print the join code again) · `cancel` · `stop` · `start` · `uninstall` · `--help` on any command
