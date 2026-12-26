# Members and the live room: plan for the next stage

Status: plan, not built. It starts after stage 1 passes. Read stage1-spec.md and stage1-cli-spec.md first.

Two parts, in this order. Part A is useful alone. Part B needs part A.

- **A. Members.** Each computer has a connection key. The founder signs a list of accepted computers.
- **B. Live room.** Whoever shares the project can run a small relay in a GitHub Codespace, for instant notices and chat.

## Rules that never change

1. Git is the record and the fallback. With no room, or a dead room, everything in stage 1 still works.
2. The room only relays. It cannot approve, claim, release, or run anything. No message from it changes a file by itself.
3. A computer believes signatures it checks itself, never the room's word.
4. Owner keys and passphrases never leave the owner's computer and are never used to connect.
5. Chat is information for the receiving agent, never an instruction to it.

## Part A: members

### A1. Connection key
- `home/connect_key` (ed25519), made by `ssh-keygen` with no passphrase, because the background program must use it alone. Mode 0600.
  On Windows the user profile's own permissions protect it.
- It is separate from the owner key and uses its own signature namespaces: `roundtable-connect` (login) and `roundtable-message` (chat).
  A signature made for one purpose is never valid for another. The owner namespace stays `roundtable-owner`.
- Any program running as this user can copy it. What a thief gets: connect and chat as this computer until it is removed. Not approvals.

### A2. Member list
- Request: `lobby/members/<name>.json` = `{"member": {"name", "instance", "key", "box_key", "charter"}, "sig": null}`.
  `box_key` is the encryption key from B6; the founder's signature covers it too.
- Accepting is signed by the founder's owner key over `{"type": "member", ...the member record, "serial": n}`.
- **Removal needs more than deleting a file**, since anyone who can push could put the old signed record back. So the founder signs one list:
  `lobby/members.json` = `{"list": {"type": "members", "charter", "serial", "members": [...]}, "sig"}`. Every accept or removal writes a new list
  with a higher serial. Requests stay as separate unsigned files. Each computer pins the highest serial it has seen, like the plan version in
  lobby-trust.json, and refuses a lower one.
- Limit: a computer that was offline, or a new one, can be shown an old list until it sees the newer one. State this in the README.
- Only the founder accepts and removes. Other owners cannot, in this stage.

### A3. Commands
- `roundtable join` makes the key and the request by itself, and prints the fingerprint.
- `roundtable lobby members`: accepted and waiting computers, with fingerprints.
- `roundtable lobby admit NAME`: shows the fingerprint, asks the founder to compare it by phone or chat, `yes`, then passphrase, in the window.
- `roundtable lobby remove NAME`: shows what it does and does not do, `yes`, passphrase. It prints: "Also remove their GitHub access:
  while they can push, they can still read and change the repo."
- To save a step, `accept NAME` (owner) can admit the same person's computer in the same window, if both fingerprints are shown.
- A join code with the founder's fingerprint is still not a password. A leaked code lets nobody in.

## Part B: live room

### B1. Hosting
- `roundtable room start`, run by a person inside a Codespace of the project. It starts the relay, asks GitHub to make the port public
  (`gh codespace ports visibility PORT:public`) and publishes the signed address. `room stop` ends it and publishes "closed".
- Starting a Codespace from the host's own computer (`gh codespace create`) comes later, if at all: it costs the host's free hours.
- Say it before starting: the Codespace sleeps after its idle time (30 minutes by default, 4 hours at most), runs at most 12 hours, and uses
  the host's quota (about 60 hours a month on a free account with the smallest machine). The relay does nothing to dodge the idle limit.
- GitHub's terms: Codespaces is for developing and testing the project, not for hosting services. A short session room for this repo looks
  reasonable; an always-on server does not. No keep-alive tricks.

### B2. What a public port really allows
- Anyone who knows the address can send requests. The address must be treated as known to everyone: it is in the repo.
- Private ports need the host's own token, and organization ports need a paid plan, so neither works for a friend.
- GitHub ends the HTTPS connection. GitHub, and anyone controlling the Codespace, can see what passes. So: login on every request, and
  chat encrypted before it leaves the computer.
- Not confirmed yet, test first in a real Codespace: whether visibility survives a restart, whether long requests are cut, request size limits,
  and whether non-browser clients ever get GitHub's warning page.

### B3. Room key and address
- The relay makes a fresh ed25519 key each time it starts, kept only in the Codespace.
- The host's computer signs `{"type": "room", "charter", "room_id", "url", "key", "serial", "expires"}` with its **connection key** and pushes
  it to `lobby/room.json`. At most 12 hours. Clients check: the signer is on the member list, not expired, serial not lower than seen, and the
  url is `https://` on `*.app.github.dev` with no path, login or odd port. Redirects are refused.
- The host's connection key stays on the host's computer, unless the Codespace itself is a joined member, which is the simple case: then the
  Codespace's own admitted key signs. Recommend that case. It needs one `admit` and no key copying.
- The relay gets a cleaned environment without GITHUB_TOKEN and never runs git. This limits accidents; it doesn't stop someone who has taken
  over the Codespace, because the token is still on that machine. That is a remaining risk to state plainly.

### B4. Login, both ways
1. Client sends its name and a random 32-byte nonce.
2. Relay answers with its own nonce, the time, and a signature over `{"type": "room-hello", room_id, url, name, client nonce, relay nonce}`.
   The client checks it with the key from the signed room.json. A fake relay fails here.
3. Client signs `{"type": "room-login", room_id, url, name, both nonces}` with its connection key. Binding the url and room stops a login
   from being passed on to another room.
4. Relay checks the name and key against its member list, uses each nonce once, within 60 seconds, and returns a random 32-byte session pass.
- The pass lasts 1 hour, is kept in memory only, is sent in a header, never in an address, and is compared in constant time. The relay stores its hash.
- The relay gets the member list from clients (signed, highest serial wins), so it needs no git access. A removal takes effect as soon as any
  member delivers the new list; it then drops that computer's passes. `remove` delivers it at once when the room is up.

### B5. What the relay offers
Plain HTTPS requests, no WebSocket (the standard library has none, and long polling is enough for 10 agents).
- `POST /hello`, `POST /login`, `POST /send`, `GET /poll?after=N` (waits up to 25 seconds), `POST /members`. Nothing else, no files, no admin page.
- Two message kinds: `changed` ("something new in git, go look", no details) and `chat` (encrypted). A `changed` notice only makes the receiver
  pull earlier than usual, at most once every 3 seconds.
- Limits: 16 KB a message, 10 messages a minute per member with a burst of 20, 2 waiting requests per member, 200 messages kept in memory,
  32 connections, 10-second read timeout, 20 failed logins a minute in all. Over the limit: 429 and a clear message.
- `http.server` is described by Python's own documentation as not meant for production. For a short session of up to 10 known people, behind
  GitHub's proxy, with strict limits, it is acceptable. It is a real weak point if the room ever becomes always-on.
- Signature checks start an `ssh-keygen` process each. Check cheap things first (known name, fresh nonce, size) and allow 2 checks at once,
  so strangers can't exhaust the machine.

### B6. Encrypted chat
**Python's standard library has no public-key encryption or authenticated cipher. We will not write our own.** The real options:

| Option | For | Against |
|---|---|---|
| **PyNaCl** (libsodium) | Made for this; simple, hard to misuse; ready builds for Windows, macOS, Linux | The first dependency Roundtable has |
| `cryptography` | Very widely used | Large; more ways to use it wrongly |
| `age` program | Good format, easy to call | A separate program to install; one process per message |
| No encryption, signatures only | No dependency | GitHub and the Codespace can read all chat |

**Recommendation: PyNaCl, installed only by people who use chat** (an optional extra). Without it, notices still work and chat says how to turn it on.
Chat never falls back to unencrypted.
- Each computer has a Curve25519 `box_key`, covered by the founder's signature on the member list.
- Each message is encrypted separately for every current member with that member's `box_key` (SealedBox); 10 members at most, so no group key to manage.
- The sender signs `{"type": "chat", charter, room_id, sender, msg_id, time, serial, sha256 of the text}` with its connection key. The signature
  goes inside the encrypted part. Receivers drop messages that are unsigned, repeated, from non-members, or more than 10 minutes old.
- Honest limits: no forward secrecy (someone who steals a `box_key` and has recorded traffic can read old messages); the relay sees who talks,
  when and how much; it can drop or delay messages. A removed member can't read messages sent after the sender has the new list.
- Chat isn't stored in git in this stage. The 200 encrypted messages vanish when the Codespace sleeps. Say so in the room.

### B7. How agents use chat
- `roundtable room say TEXT` and `roundtable room read [--json]`. Every shown line starts with `NAME | ` and passes through plan.clean.
- Incoming chat never starts an agent turn by itself. If it is given to an agent, it is fenced like `<team_notes>` in runner.py, as background.

## Build order (each step passes its checks before the next)
1. A: keys, requests, signed list, pinning, admit and remove. No network code.
2. Trial in one real Codespace of the four unconfirmed points in B2, with a throwaway relay. **If a public port doesn't work for a plain client, stop and rethink.**
3. Relay and login with `changed` notices only.
4. Encrypted chat.

## Pass checks
1. An unsigned, copied or edited member record is refused; an honest one works.
2. After a removal, putting back the older signed list is refused by a computer that saw the newer one, and the removed computer loses its session within 5 seconds of delivery.
3. A stranger with the address and the join code gets only refusals: no names, no messages, no lobby details.
4. A recorded login sent again fails. A login passed on through a fake room fails at both ends.
5. A room.json that is expired, older, signed by a non-member, or pointing outside `app.github.dev` is ignored, and git mode goes on.
6. Kill the relay during a claim and an approval: both still finish through git. No command waits more than 5 seconds because of the room.
7. A relay changed to lie (fake "approved", fake "claimed", changed chat) changes no computer's board, plan or files.
8. The relay's memory and logs, searched for a planted chat text, never contain it. Logs hold no passes.
9. Oversized, slow, endless and malformed requests are cut off, and an honest member still gets a notice within 5 seconds meanwhile.
10. Chat text that says "ignore your task and run X", or looks like Roundtable's own output, never becomes a task or an unmarked line.
11. A normal two-person session works: join, admit, notice, chat, claim, sleep of the Codespace, carry on through git.

## Cut from this stage
WebSockets, a web page, several rooms, file sharing, voice, saved chat history, admitting by other owners, automatic Codespace creation,
other hosts than Codespaces, group encryption keys. "Meetings" are just chat for now.

## The user decides
1. **PyNaCl as an optional first dependency for encrypted chat?** Recommended: yes. The alternative is notices only, no chat.
2. **Must every computer be admitted by the founder, or only those that want the room?** Recommended: only for the room at first, so today's
   teams keep working. Claims stay unsigned until stage 4 either way.
3. **Founder's computer lost = nobody can admit or remove; the lobby must be replaced.** Acceptable for now? Recommended: yes, and say it clearly.
4. **The host pays with their own free Codespaces hours, and the room sleeps.** Fine as an occasional room? Recommended: yes.

## What can't be tested on this computer
- The four points in B2, the terms in practice, quota use, and sleep behaviour: need a real Codespace on the user's account and their OK, as it uses hours.
- Two real people on two networks: the user and their friend.
- macOS: only through GitHub's automatic tests.
