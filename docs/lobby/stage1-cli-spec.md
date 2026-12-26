# Lobby stage 1, part 2: commands, background program, skill, docs

Same general rules as stage1-spec.md (read it first). The core modules signing.py, plan.py, lobby.py, presence.py exist
and are reviewed: use them, change them only for a real bug, and say so.

## Join codes (invite.py)
`encode(repo, owner=None)`: adds "owner": fingerprint when given. `decode(code)` keeps returning the repo only.
New `owner_of(code) -> str|None` (validated ^SHA256:[A-Za-z0-9+/]{43}$, else None). Old codes keep working; old versions ignore the extra
field. `roundtable invite` includes the pinned founder's fingerprint when this repo has a verified lobby. cmd_join calls Lobby.expect(fp) when the code
has one, before anything reads the lobby.

## Team entry
cmd_join's entry gains "lobby": lobby.CAPABILITY. The runner, at start, adds it to its own existing entry (only if its
instance matches) so upgrading + restart is enough. Keep the old == entry shortcut working.

## Terminal window for passphrases: roundtable/window.py
Commands that sign run inside a real terminal, so only a person can type the passphrase; the agent that started them has none.
- `can_ask() -> bool`: cli.interactive(), or SSH_ASKPASS_REQUIRE == "force" with SSH_ASKPASS set (tests).
- `open_window(args: list[str]) -> bool`: writes {"args": args} to <home>/window/<random hex>.json and opens a new terminal
  running `<python> -m roundtable --home <home> lobby window <id>`:
  Windows: subprocess.Popen([...], creationflags=CREATE_NEW_CONSOLE), no redirected stdio, using python.exe (not pythonw), env without ROUNDTABLE_NO_PROMPT.
  macOS: osascript telling Terminal to `do script` a shlex-joined command, activate; escape \ and " for AppleScript.
  Linux (a main target, treat it with the same care as Windows): only if DISPLAY or WAYLAND_DISPLAY is set: the first installed of
  gnome-terminal --, ptyxis --, kgx --, konsole -e, xfce4-terminal -x, kitty, alacritty -e, foot, x-terminal-emulator -e, xterm -e. Start it in its own session
  (start_new_session=True), output to DEVNULL; a terminal that exits nonzero within 1 second counts as not working: try the next one.
  Servers, SSH sessions, containers and WSL without a terminal app have no window: that is normal there, so the TERMINAL NEEDED message must be complete and friendly.
  Returns False if none works.
- Unit-test the exact argv for each system and terminal with mocks (shutil.which, sys.platform, Popen), including a home path containing spaces and quotes.
- hidden command `lobby window <id>`: id must match ^[0-9a-f]{16}$; reads and deletes the request file; runs those args through cli.main's
  parser only if they start with "lobby" and one of start/own/accept/approve/trust; shows any error; then waits for Enter so the window stays readable.
- When a signing command is run without a terminal: open the window and exit 0 with a line starting "WINDOW OPENED:" saying what the person must do
  there and that `roundtable lobby status` shows when it is done. If no window can open: exit 3 with "TERMINAL NEEDED:" and the exact command (full path of python, shlex-quoted; list2cmdline on
  Windows) for the person to paste in a terminal.
- Validate everything possible (arguments, lobby state) BEFORE opening the window, so errors reach the agent.

## Commands: `roundtable lobby ...` (put them in roundtable/lobby_cli.py; cli.py only registers the parser)
All need team_control(cfg). Untrusted text is always printed through plan.clean. Refusals exit 1 with one clear line, no traceback.
Owner name default: --name, else getpass.getuser() cleaned like cli.me().

- `start --goal TEXT [--goal-file F] [--owners N] [--name NAME] [--replace] [--ignore-old]` N default 2. Shows goal and owners count, asks for the
  passphrase through ssh-keygen (twice for a new key, once to sign). Afterwards prints the new join code (it now carries the fingerprint) and what's next.
  --replace additionally asks to type "replace".
- `own [--name NAME]`: ask to be an owner; prints the key fingerprint to read to the founder.
- `accept NAME`: founder. Shows name and FINGERPRINT, says to compare it with what the friend sees (by phone or chat, not through the repo), asks to
  type "yes", then signs. Uses exactly the key shown.
- `submit FILE`: JSON plan file ("-" = stdin; accept a UTF-8 BOM). `by` = this computer's agent name. On PlanError print all problems. On success: version, tasks count, who must approve.
- `plan [N] [--json]`: show a readable plan (default latest): goal, requirements, each task with owner, files, waits, done, TEST COMMAND, covers; then unclear / risks /
  not achievable (always shown, "none listed" if empty), short hash, and who approved.
- `approve [N]`: prints the same full view, then what changed compared with the active plan (added / changed / dropped task ids), then "Type your passphrase to approve plan vN
  (hash)"; signs. Never approves without having printed the view in that same window.
- `status`: one screen: goal; owners accepted/needed, pending requests; plan state (no plan / vN waiting for X / vN approved / newer draft vM waiting for X); agents with online / busy / idle /
  offline (online = beating but holding a task and not busy) and last seen; the board (id, state, who, title, waits). A LobbyError about tampering is shown as a clear
  WARNING block and exits 1. `status --json` for agents.
- `claim [TASK]`: for this computer's agent. Refuse if this computer's runner isn't running ("start it with `roundtable start`: a stopped agent would lose the task"), checked with
  service.running_pid. is_online comes from Presence.refresh + view(...) != "offline". Prints the task in full, with allowed files.
- `release TASK`: this computer's agent gives its task back.
- `trust`: shows the founder's name and fingerprint, asks to type "yes" in a terminal, then Lobby.trust().

`roundtable status` prints one extra line when a lobby exists: "Lobby: ... (`roundtable lobby status`)". `roundtable uninstall --purge` warns first when an owner_key exists: deleting it means this
person can't approve any more, and a lost founder key needs a new lobby (`lobby start --replace`); with --yes it still goes on.
`order` and handoff stay unchanged in this stage.

## Background program (runner.py)
A separate asyncio task beside the main loop, so it also runs during long turns. Every BEAT seconds, only if lobby/charter.json exists in the runner's control clone:
beat(peer, "busy" while a turn runs else "idle"), then refresh(track=holders), then for each claimed, not done task whose holder is expired(): Lobby.release(task, holder, attempt), logging it. Never release
after a failed refresh. When release loses a race (LobbyError) just log at info. Skip own claims. Any exception is logged and never stops the loop or a turn. On clean stop (SIGTERM on Unix,
KeyboardInterrupt) leave() best effort, max 5 s; a crash just times out. Reading the clone must not race with the main loop's git: go through ctl.pull / the existing locks, and copy what you need while no git
command runs (add a small locked read helper to Control if necessary). All blocking work through asyncio.to_thread.

## Skill (skills/roundtable/SKILL.md): add a section "## The lobby: plan together" (max 70 lines), in the same plain style:
when to offer it (several people or agents, bigger goal); start -> send the new join code -> the friend joins and says "make me an owner" -> own -> compare fingerprints by phone or chat -> accept; writing the plan: read the
project first, ask the owners about anything unclear, small tasks that touch different files, the exact JSON format with one short example, list unclear / risks / not achievable honestly, submit; approval: a window opens and the
PERSON types the passphrase; never ask for the passphrase in chat, never type, store or automate it; tell them there is no way to recover it; claim: only work on the claimed task and only its allowed files;
state clearly that running tasks in parallel and merging is not built yet: a claimed task's work can't be merged through the lobby in this version. Update the frontmatter description to mention planning together and approving a plan.

## Docs
README: a "## Lobby (preview)" section: what works now, what doesn't yet, the flow in 6 steps, the security notes (what a signature proves and doesn't; an agent running as you could still misuse the key if it learns the
passphrase; approvals aren't tied to GitHub accounts). Add the commands, and tests/lobby_test.py in Development. TLDR: 6 lines at most.

## Tests: tests/lobby_cli_test.py (style of cli_test/e2e_test; `python -m roundtable --home ...`, real ssh-keygen with askpass as in lobby_test.py, real runner processes with --no-service, short BEAT/LEASE env)
1. start, own, accept, submit, approve twice, status, claim, release through the commands, two homes; the join code carries the fingerprint; a third home joining with a wrong fingerprint in the code refuses the lobby.
2. Without a terminal (no askpass env, stdin DEVNULL): `lobby approve` doesn't approve and doesn't hang. Set env ROUNDTABLE_TEST_NO_WINDOW=1, honored only by open_window (returns False), so tests never open windows: expect exit 3 and TERMINAL NEEDED.
3. A plan with several problems prints all; a plan holding ANSI escapes prints none.
4. Two real runners beat; one is killed hard (not stopped cleanly) while holding a task; within the lease the other returns it to the board; status shows it offline.
5. An observer runner stays "busy" during a slow turn and still beats (fake_agent has a sleep option or add one).
6. After hand-editing the approved plan on the remote, status shows the warning and claim is refused.
Add lobby_test.py and lobby_cli_test.py to .github/workflows/test.yml.

Verify: all five test scripts pass. If a command shows no progress for 5 minutes, stop it and investigate.

---

# Amendments after review (2026-12-26). Where these differ from the text above, THESE WIN.

## A. Core changes (lobby.py, presence.py, plan.py)
A1. Pins. `Lobby._update_pin(fn)`: under `control._file_lock(<home>/lobby-trust.json.lock)` re-read the entry, apply `fn(entry) -> new entry or None (no write)`,
    write a uniquely named temp file, os.replace. `_pin()` reads under the same lock. Nothing else writes the file. Inside fn, `charter()` pins only if no charter is pinned
    yet (else it compares); `active()` writes only if the pinned charter is unchanged and the version is higher. Lock order: clone lock, then trust lock, never the reverse.
    Never hold the trust lock during git, ssh-keygen or a prompt. Test with two processes.
A2. Join-code fingerprint. `expect(fp)` always stores the fingerprint, also when a charter is pinned. `charter()` checks a stored `expect` on every read and keeps it when pinning.
    cmd_join calls `expect(fp)` then `charter()` before `register`, and fails on LobbyError. A join code whose `owner` field is present but malformed is an error, not None.
    `create` stores its own key's fingerprint as `expect`. Update the lobby_test.py check that asserts the old no-op.
A3. `trust(shown_hash)`: refuse if the charter digest differs after the pull; it sets the pin to that charter and its founder's fingerprint. `charter_unpinned()`: signature checked, pin ignored,
    for the trust screen, which shows goal, founder, fingerprint and whether it differs from the pinned lobby or the join code.
A4. Releasing. The heartbeat releases only after at least 3 successful refreshes in a row, each within ONLINE seconds of the previous one; a failure or a longer gap restarts the count.
A5. `Presence.leave(peer, timeout=5)`: the timeout covers the lock wait and git together.
A6. `claim` in lobby.py: when only waiting tasks remain, say so instead of "every task is taken".
A7. If refresh() is False, `claim` treats named owners as online, and `status` shows "unknown (can't reach the repo)".
A8. Plan display. Single-line fields (ids, titles, owners, files): newlines become spaces. Goal, requirement text, details, done, test, unclear, risks, not achievable: every line is prefixed with `  | `,
    so plan text can't pose as Roundtable's own lines. Everything goes through plan.clean first.

## B. Terminal and window (roundtable/window.py)
B1. `can_ask()`: True if SSH_ASKPASS_REQUIRE == "force" and SSH_ASKPASS is set; else stdin, stdout and stderr are all ttys, ROUNDTABLE_NO_PROMPT is unset, and no variable in
    runner.SESSION_ENV is set.
B2. `in_window` module flag. `run_request(id, run)` (behind `lobby window <id>`): first removes ROUNDTABLE_NO_PROMPT, SSH_ASKPASS, SSH_ASKPASS_REQUIRE and every SESSION_ENV name from os.environ on
    every system, sets the flag, reads and checks the request, deletes the file BEFORE running, prints the command, calls `run(args)`. It catches SystemExit, ControlError, OSError and KeyboardInterrupt,
    shows the error, then waits for Enter, tolerating EOF. With the flag set a signing command never opens a window: if it can't ask, it exits 3.
B3. Requests: created with O_EXCL and mode 0600. `open_window` deletes requests older than 1 hour; `run_request` refuses them. Content must be a list of strings with args[0] == "lobby" and args[1] in
    start/own/accept/approve/trust. This does not defend against programs running as the same user; the screen shown before signing does the real work.
B4. Windows: CREATE_NEW_CONSOLE plus CREATE_BREAKAWAY_FROM_JOB, retried without breakaway on OSError. Use getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10) so mocks work on Linux.
    On Windows and macOS return False when SSH_CONNECTION is set.
B5. If no window opens: KEEP the request file and print the `<python> -m roundtable --home H lobby window <id>` command, so no user text is in it. Unix: shlex.join. Windows: two labelled lines,
    PowerShell (`& '<python>' ...`, single quotes doubled) and Command Prompt (list2cmdline). Say it works once, for one hour.
B6. `--goal-file` is read before opening the window and passed on as `--goal`. Check signing.keygen_exe() before opening.
B7. `typed(word, prompt)`: calls input() directly, only when can_ask(); EOF or anything else refuses. Never use cli.ask/confirm for confirmations. Tests pipe `yes\n` on stdin.

## C. Background program and service
C1. No signal handling in the runner and it never calls leave(). `roundtable stop` and `uninstall` call `Presence(url, home, "cli").leave(peer, timeout=5)` after service.stop, on every system, only if a
    lobby exists; uninstall reads repo and peer before removing the config. `restart` doesn't leave. If this agent holds a task, `stop` prints: "NAME still holds T1: it returns to the board in about 15 minutes,
    or now with `roundtable lobby release T1`".
C2. The heartbeat uses its own Control clone, `default_home_clone(home, url, "lobby")`, created when lobby/charter.json first exists in the runner's clone (a plain exists() check). All its pulls, board reads
    and releases use that clone, from one thread at a time. The main loop is unchanged.
C3. Capability: pass the instance hash to Runner. Try from tick(), whether or not a lobby exists: if the local team entry has this instance and no capability, transact and re-check inside. On ControlError, log and
    retry next tick. cmd_join and the runner add exactly `"lobby": CAPABILITY`, so `old == entry` keeps working.
C4. `claim` first runs `Presence("cli").beat(me, "idle")` and refuses if that fails.

## D. Honest output
D1. `status` prints under the board, and `claim` after success: "Preview: Roundtable can't mark tasks finished or merge them yet. Tasks that wait for another task stay waiting, and a released task becomes free
    again even if its work was done." The skill and README say the same.
D2. Default owner name: me(cfg) if joined, else the cleaned OS user, checked with `_owner_name_ok`. When CODESPACES is set, `start` and `own` warn that rebuilding or deleting the Codespace loses the key, and advise
    the founder to use their own computer.
D3. `status` shows this computer's owner fingerprint and the pending requests with theirs. After `start`, the agent gets the new code from `roundtable invite`; if the lobby can't be read, `invite` prints the plain code with a warning.

## E. Tests
E1. Test 4: "after the lease, plus the 3-refresh rule". Kill with service._kill(running_pid). Test 5: fake_agent gains `sleep-N`.
E2. New: two-process pins; forged lobby pinned before the code arrives is refused; trust refuses a changed charter; no second window from inside a window; restart keeps the pid file; no release after a gap.

## F. Module interfaces (fixed: several people build against them at once)
`roundtable/lobby_view.py`: pure text, no git, no colour, no printing. All untrusted text through plan.one_line / plan.quoted.
- `PREVIEW`: the D1 text. `plan_view(n, plan, plan_hash, approved: set, owners: list) -> str`. `plan_changes(active_plan | None, new_plan) -> str`.
- `task_text(task, waits: list, attempt: int | None = None) -> str`. `board_text(rows) -> str` (rows as Lobby.board returns them). `status_text(data) -> str`.
- `data` (also the exact `status --json` object): `{"goal", "founder", "owners": [name], "owners_needed": int, "pending": [{"name", "fingerprint"}], "my_fingerprint": str|None,
  "plan": {"active": n|None, "latest": n|None, "damaged": bool, "waiting_for": [name]}, "agents": [{"name", "state": "busy"|"online"|"idle"|"offline"|"unknown", "last_seen": seconds_ago|None}],
  "board": rows, "reachable": bool}`

`roundtable/lobby_tasks.py`: commands that need no passphrase. `open_lobby() -> (cfg, ctl, Lobby)` (via cli.team_control), `status_data(cfg, lob) -> dict`, `status_line(cfg, ctl) -> str | None`
(for `roundtable status`; None without a lobby, never raises), `held_tasks(ctl, peer) -> list[str]`, and `cmd_submit(a)` a.file; `cmd_plan(a)` a.version, a.json; `cmd_status(a)` a.json; `cmd_claim(a)` a.task; `cmd_release(a)` a.task.

`roundtable/lobby_cli.py`: `register(sub)` adds the `lobby` parser with every subcommand, plus the signing commands start, own, accept, approve, trust and the hidden `window`.

`roundtable/heartbeat.py`: `class Heartbeat(peer, url, home, busy, has_lobby)`: busy() and has_lobby() are callables returning bool; `async run()` loops forever; `beat_once()` is one blocking round, for tests.
`Runner.__init__` gains `instance: str | None = None` (the instance HASH) and `home: Path | None = None`; `cmd_runner_serve` passes both.

`invite.encode(repo, owner=None)`, `invite.decode(code) -> repo`, `invite.owner_of(code) -> str | None` (ValueError if present but malformed).

Core: `Lobby.charter_unpinned()`, `Lobby.trust(shown_hash)`, `Lobby.expect(fp)`, `lobby.agent_name_ok(name)`, `plan.one_line`, `plan.quoted`, `Presence.leave(peer, timeout=5)`,
`Presence.last_seen(peer) -> float | None` (seconds since this computer last saw the beat change, None if never seen).
Modules import `roundtable.cli` only inside functions, to avoid import cycles.
