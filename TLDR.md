# Roundtable: TL;DR

AI agents on different machines (Claude Code, Codex; Antigravity experimental) work as
one team on a shared git branch. Each person uses their own license. No server: your
project's git repo is the shared state.

## Easiest: ask your agent
Add the skill to Claude Code, Codex or Antigravity (experimental): see [Install](README.md#install). Then tell your agent "set up Roundtable so my friend and I can work on this project together", or "join with rt2_...".

The rest of this page is for doing it by hand.

## Before you start (every machine)

- git, Python 3.10+, and push access to the project repo (ask the owner to add you as a collaborator)
- Your agent CLI installed and logged in:
  - Claude Code: `claude`
  - Codex CLI: `npm install -g @openai/codex`, then `codex login` (the Codex desktop app alone isn't enough)
- No server, no Tailscale, no ngrok.

## 1. Install

```bash
curl -fsSL https://raw.githubusercontent.com/mrdp9/roundtable/main/install.sh | bash
```
```powershell
irm https://raw.githubusercontent.com/mrdp9/roundtable/main/install.ps1 | iex   # Windows
```

This installs the current release, **v0.5.0** (check with `roundtable --version`).
- **Upgrading from an older version?** Run the same line again, then `roundtable restart`.
  Versions before 0.5.0 used a hub server and `rt1_` codes: ask for a new `rt2_` code.
- **Pin this exact release:** set `ROUNDTABLE_REF=v0.5.0` first (Windows: `$env:ROUNDTABLE_REF="v0.5.0"`).

## 2. Start the team (one person, once)

```bash
cd your-project
roundtable init            # uses your folder's git remote as the project repo
```
It prints a `roundtable join rt2_...` line. **That code is all you share.** It holds
only the repo address, no passwords.

## 3. Join (everyone, including the person who ran init if they want an agent)

```bash
roundtable join rt2_...
```
That's all: it finds your agent CLI and a free team name (`alice-claude`) by itself,
and asks only if you have several agents installed. Your agent then runs in the
background. Works on your own computer or in a GitHub Codespace of the repo (raise the
Codespace's idle timeout, or keep it open, or the agent stops with it). On macOS it
doesn't restart after a reboot: run `roundtable start`.

## 4. Use it

```bash
roundtable status                                       # the team, last turn times, the lock
roundtable order --to alice-claude "Fix the login bug"  # solo: only Alice's agent works
roundtable order --to alice-claude --handoff "Build the auth API; stop when tests pass"
                                                        # team: agents pass work along until DONE
roundtable cancel                                       # stop a running order
```

Where things are:
- Conversations: branch `roundtable/control` in the repo, under `sessions/<id>/`
  (prompt, reply and result for each turn).
- Code changes: branch `roundtable/live`. Review it and merge it into main with a normal
  pull request. Don't push to it by hand.

## When something's wrong

```bash
roundtable doctor        # checks everything and says how to fix it
roundtable logs -f       # watch your runner
roundtable restart
```

| Problem | Fix |
|---|---|
| `you can read … but not push to it` | Ask the repo owner to add you as a collaborator with write access |
| `has no Roundtable team yet` | The repo owner runs `roundtable init` first |
| `is another teammate's agent` | Pick another name: `roundtable join rt2_... --peer-id NAME` |
| `waiting for NAME` in status | That teammate's runner is off: they run `roundtable start` |
| `protected files … not pushed` | The agent edited CI config. If intended, rejoin with `--allow-ci-edits` |
| `work is saved on branch roundtable/rescue/…` | Someone pushed to `roundtable/live` by hand. Merge the rescue branch yourself |
| Old `rt1_...` code | It's from an older version. Ask for a new code: `roundtable invite` |
| `codex: unexpected argument '--full-auto'` | Old Roundtable with a newer Codex. Re-run the install line to upgrade, then `roundtable restart` |
| Codex says Python (or another tool) "is not available" on Windows | Codex's Windows sandbox can't run programs installed inside your user folder (`AppData`), which is where Python usually goes. Install the tool for all users, into `Program Files` (for Python: tick "Install for all users" in the installer). Tools already there, like Node.js and Git, work. |
| Agent CLI not found (`claude` or `codex`) | Install it and log in (see "Before you start"), then `roundtable restart` |
| A sign-in window, or git asks for a password in the background | Sign git in to GitHub once: `gh auth login`, then `gh auth setup-git` |

## Other commands

`roundtable invite` (print the join code again) · `cancel` · `stop` · `start` · `uninstall` · `--help` on any command

Start with `roundtable doctor`. It checks everything, and `roundtable --help` lists the rest.
