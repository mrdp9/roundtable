# Roundtable lobby, stage 1: exact design

Repo: C:\Users\Administrator\Projects\agent-sync, branch lobby-stage-0 with uncommitted work that must be kept.
Python 3.10+, standard library only, works on Windows, macOS, Linux. Follow the existing style (short
docstrings that say why, `from __future__ import annotations`, 110 columns). Every subprocess call passes
creationflags=NO_WINDOW like the other modules. LF line endings. Never commit, push, switch branch, run
installers, or touch the user's real Roundtable home (%LOCALAPPDATA%\roundtable): always set ROUNDTABLE_HOME
to a temp folder when running anything. Do not implement anything from later stages (running tasks, merging,
"done" marking, meetings, chat, computer keys, encryption).

All shared state is on the existing control branch, changed only with Control.transact, under `lobby/`:

    lobby/charter.json          {"charter": {...}, "sig": "..."}
    lobby/owners/<name>.json    {"owner": {"name","key","charter"}, "sig": null | "..."}   (sig by the founder)
    lobby/plans/<n>.json        {"version": n, "by": name, "at": time, "plan": {...}}
    lobby/approvals/<n>/<owner>.json   {"approval": {...}, "sig": "..."}
    lobby/graph/<n>.json        links derived from the plan
    lobby/claims/<task>.json    {"task","peer": str|null,"instance","attempt": int,"claimed_at","plan": hash,"state"}

Everything read from these files is untrusted: anyone with push access can write them. Wrong types, missing
keys, odd names and broken JSON must never crash a command or be accepted; treat them as absent or invalid.

## roundtable/signing.py

- `canonical(obj) -> bytes`: json.dumps(sort_keys=True, separators=(",",":"), ensure_ascii=True).encode().
  Signatures and hashes always cover this, never file bytes (git may rewrite line endings).
- `digest(obj) -> str`: sha256 hex of canonical(obj).
- `keygen_exe() -> str`: shutil.which("ssh-keygen"); on Windows, if missing, `<git install>/usr/bin/ssh-keygen.exe`
  found from `git --exec-path` (parents[2]), then C:\Windows\System32\OpenSSH\ssh-keygen.exe. SigningError if none.
- `class SigningError(RuntimeError)`.
- `KEY_RE = ^ssh-ed25519 [A-Za-z0-9+/=]+$` (fullmatch). `public_key(home) -> str|None`: first two fields of
  <home>/owner_key.pub.
- `create_key(home, name) -> str`: no-op returning the public key if it exists. Runs `ssh-keygen -q -t ed25519
  -C <name> -f <home>/owner_key` WITHOUT capturing stdio (ssh-keygen asks for the passphrase itself on the
  terminal). Then checks the key does NOT open with an empty passphrase (`ssh-keygen -y -P "" -f key`, captured;
  exit 0 means empty): if it does, delete both files and raise SigningError("a passphrase is required...").
  An interrupted generation must leave no half key pair.
- `sign(home, payload: dict, namespace="roundtable-owner") -> str`: write canonical(payload) to a file in a
  TemporaryDirectory, run `ssh-keygen -Y sign -f key -n ns file` without capturing stdin/stderr, return the text
  of file.sig. Env: remove SSH_AUTH_SOCK and SSH_AGENT_PID, so a cached key in an ssh agent can't sign without the
  passphrase. Raise SigningError on failure ("wrong passphrase, or signing was cancelled").
- `verify(name, key, payload, sig, namespace=...) -> bool`: reject unless key matches KEY_RE, name matches
  protocol.PEER_ID_RE (fullmatch) and sig is a str under 10 kB. Temp allowed_signers file "<name> <key>\n", run `ssh-keygen -Y verify
  -f signers -I name -n ns -s sigfile` with the payload on stdin, captured. True only on exit 0. Cache results
  with functools.lru_cache over (name,key,canonical bytes,sig,ns) via an inner function.
- `fingerprint(key) -> str`: "SHA256:" + unpadded base64 of sha256(base64-decoded key blob).

## roundtable/plan.py (pure functions, no git, no I/O)

Plan format given by the agent:

    {"goal": "text",
     "requirements": [{"id": "R1", "text": "..."}],
     "tasks": [{"id": "T1", "title": "...", "details": "...", "owner": "peer name or null",
                "files": ["src/auth/", "README.md"], "after": ["T0"], "covers": ["R1"],
                "done": "how to tell it is finished", "test": "command or empty string"}],
     "unclear": ["..."], "risks": ["..."], "not_achievable": ["..."]}

- `normalize(raw, team_names) -> dict`: returns a clean plan holding only these keys, or raises PlanError listing
  ALL problems, one per line, in words a non-expert understands. Rules: ids match ^[A-Za-z][A-Za-z0-9_-]{0,31}$ and
  are unique ignoring case within requirements and within tasks; goal, requirement text, title, done are
  non-empty strings; 1..200 tasks, 1..200 requirements; any string at most 8000 characters; optional keys
  (details, owner, after, test, unclear, risks, not_achievable) default to "", None, [], "", [], [], [];
  owner is null or in team_names; after/covers refer to existing ids; each task covers at least one requirement;
  each requirement is covered by at least one task; no dependency cycle (name the tasks in it); files non-empty.
- File rules: exact file or folder ending in "/". Relative, "/" separators, no backslash, no empty, "." or ".."
  part, no drive or leading "/", no wildcard characters *?[], no control characters, no part equal to ".git"
  ignoring case. "./" alone or "" for the whole repo is not allowed.
- `overlaps(a, b) -> bool` for two paths: casefold both (Windows and macOS disks ignore case); equal, or one is a folder that is a
  prefix of the other; "src/a" (file) and "src/a/" (folder) also overlap.
- `waits(plan) -> dict[id, list[id]]`: explicit `after` plus automatic waits: take a stable topological order
  (listing order breaks ties); for every pair of tasks with overlapping files, the later one waits for the
  earlier one. The result never has a cycle.
- `links(plan) -> dict`: {"requirements": {R: [tasks]}, "tasks": {T: {"files": [...], "test": "...", "after": [...waits]}}}.
- `clean(text) -> str`: for showing untrusted text on a terminal: drop every character that is not printable
  except "\n" (this removes ANSI escapes, control and bidi characters), so a plan can't fake what an owner sees.

## roundtable/lobby.py

`CAPABILITY = 1`, `MAX_PER_COMPUTER = 2` (env ROUNDTABLE_MAX_AGENTS overrides), `LobbyError(ControlError)`.

**Charter** (immutable, founder-signed): {"type":"charter","id": uuid4 hex,"goal","founder","key","owners_needed","created"}.
owners_needed 1..5. Verified when: exact types, names valid, sig verifies with the charter's own key.
`charter_hash = digest(charter)`.

**Pinning.** Local file <home>/lobby-trust.json: {<sha256(repo url)[:12]>: {"charter": hash, "version": n, "plan": plan_hash}}.
First sight of a valid charter pins it (if the user joined with a code carrying the owner fingerprint, saved as
{"expect": fingerprint} for the repo, the founder key must match it, else refuse). Later a different charter hash raises LobbyError:
"the lobby was replaced or tampered with. Check with the other owner, then run `roundtable lobby trust`".
Also pin the highest active plan version with its hash: an active plan with a lower version, or the same version
with another hash, raises LobbyError("an older or changed plan was put back..."). Write the file atomically
(temp + replace).

`class Lobby(ctl: Control, home: Path)`; every read takes `root: Path|None` (default ctl.path) so it can be used inside
transact callbacks. Methods:

- `charter(root)`: verified charter dict or None if there is no lobby; LobbyError when present but invalid/pin mismatch.
- `owners(root) -> dict[name, key]`: founder plus every owner file whose record has the right charter hash, valid name/key,
  filename equal to name, and a founder signature over {"type":"owner","charter":hash,"name","key"}. Names equal ignoring
  case to an accepted owner are ignored. `pending_owners(root)`: well-formed requests without a valid signature.
- `create(goal, name, owners_needed, replace=False)`: refuses if a lobby exists unless replace (then delete lobby/ and re-pin).
  Refuses if any team member lacks "lobby": CAPABILITY in team/<peer>.json, naming them ("must upgrade and restart
  Roundtable"), unless ignore_old=True. Creates the key if needed, signs the charter BEFORE transact (never hold a
  transact while waiting for a person), then checks again inside transact.
- `request_owner(name)`: creates the key if needed, writes the owner file with sig null. Refuses a taken name (ignoring case) or
  when owners_needed owners already exist. Same key again: no change.
- `accept_owner(name)`: only the founder (own public key == charter key). Signs the pending record exactly as it was shown (caller passes the
  key it displayed; refuse if it changed since). Refuses beyond owners_needed.
- `submit(raw, by)`: normalize against current team names, version = highest existing + 1, writes plan + graph. Returns (n, hash).
  Requires a lobby.
- `plan_hash(charter_hash, n, plan) = digest({"charter","version","plan"})`.
- `latest(root)`: highest-numbered plan file: (n, plan, hash) or None. A stored plan is always run through normalize again
  (with team_names=None meaning: skip the owner check); an invalid one is reported as invalid, never used.
- `approvals(root, n) -> set[str]`: accepted owners whose signature over {"type":"approve-plan","charter","version":n,"plan":hash,"owner"}
  verifies against the plan file as it is NOW.
- `approve(n, shown_hash)`: only an accepted owner on this computer (match by public key); refuses if n is not the latest or the hash
  differs from shown_hash, before signing and again inside transact.
- `active(root)`: the highest version approved by all owners, where the number of accepted owners is exactly at least
  owners_needed; approvals needed = all accepted owners. If a version NEWER than that one has approval files from
  every accepted owner but they don't verify, raise LobbyError("plan v{n} was changed after it was approved"). Same for the only version.
  Checks and updates the pin.
- `board(root, presence) -> list of rows` {id,title,owner,state,peer,attempt,waits_for}: state is one of "claimed","done","waiting" (some task in waits() isn't
  "done"),"changing" (a newer plan than the active one exists and this task differs or is missing in it),"free".
- `claim(peer, instance, task=None, is_online=callable)`: inside transact: peer is on the team and that team entry has this
  instance hash; active plan; one claim per peer; claims of the same instance < MAX_PER_COMPUTER; task state "free";
  if the task names another owner, refuse unless is_online(owner) is False. With task None take the
  first suitable one, preferring tasks that name this peer. attempt = previous + 1. Clear error for every refusal.
- `release(task, peer=None, attempt=None)`: only the holder (peer) or, for expiry, only if peer and attempt still match. Keeps the file
  with peer null so the attempt number survives. Tasks in state "done" can't be released.
- claims made under an older plan stay valid while the task is identical in the active plan; otherwise the board shows "changing".

## roundtable/presence.py

Online status without touching the control branch's history: each agent force-pushes one small commit to
`refs/roundtable/presence/<peer>`. Uses its own bare repo <home>/presence/<sha256(url)[:12]>-<role>.git (role "cli"/"runner"),
its own file lock (reuse control._file_lock), and gitsafe.run.

- Constants from env with defaults: BEAT=60 (ROUNDTABLE_BEAT), ONLINE=3*BEAT, LEASE=900 (ROUNDTABLE_LEASE).
- `beat(peer, state)`: empty tree (`git mktree` with empty stdin, or the well-known `git hash-object -t tree -w --stdin`), commit-tree with message = JSON {"state": "busy"|"idle","t": time.time(),"r": random hex}
  (the random part makes every beat a new hash), `push --force url sha:ref`. Then `git -c gc.auto=300 -c gc.pruneExpire=now -c gc.autoDetach=false gc --auto -q`
  so old beats don't pile up. gitsafe.run has no stdin parameter: add an optional `input: str|None=None` to it.
- `refresh()`: `fetch -q --prune url +refs/roundtable/presence/*:refs/roundtable/presence/*` and read them with for-each-ref
  (%(refname) %(objectname) %(contents:subject)). Keep <repo dir>/seen.json {peer: {"sha","since","t"}}: when the sha changes, since = this
  computer's own time.time() now, t = min(now, the beat's time). Only names matching PEER_ID_RE; ignore malformed messages.
- `leave(peer)`: delete the ref (used on a clean stop); failure is ignored.
- `view(peer) -> "busy"|"idle"|"offline"`: offline if no ref or now - max(t, since if this isn't the first sighting) > ONLINE.
- `expired(peer) -> bool`: True only if THIS computer has seen the same sha (or a missing ref) unchanged for LEASE seconds by its own clock, so a wrong clock elsewhere can't take away a
  task. A missing ref needs its own "since" entry. Call only after a successful refresh.
