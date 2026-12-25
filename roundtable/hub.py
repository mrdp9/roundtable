#!/usr/bin/env python3
"""Roundtable Event Hub.

A WebSocket server that connects runners (one per agent) and clients (people
using `roundtable order`). It holds the single global turn lock, routes HANDOFF
sessions between peers, enforces the loop guardrails (STATUS:DONE and a hard
MAX_TURNS ceiling), writes the team notes every peer receives, and persists
sessions, turns, notes and peer names in SQLite so history survives restarts.

The hub never talks to an LLM and never touches git.

Started by `roundtable hub serve` (normally from the service `roundtable hub init` installs).
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import sqlite3
import time
import uuid
from dataclasses import dataclass, field
from http import HTTPStatus

from websockets.asyncio.server import ServerConnection
from websockets.asyncio.server import serve as ws_serve
from websockets.exceptions import ConnectionClosed

from roundtable.protocol import (
    DONE,
    ERROR,
    HANDOFF,
    MODES,
    NOTIFY_ONLY,
    PEER_ID_RE,
    PROTOCOL_VERSION,
    decode,
    encode,
)

log = logging.getLogger("hub")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id          TEXT PRIMARY KEY,
    mode        TEXT NOT NULL,
    task        TEXT NOT NULL,
    first_peer  TEXT NOT NULL,
    max_turns   INTEGER NOT NULL,
    status      TEXT NOT NULL,          -- running | ended
    end_reason  TEXT,
    created_at  REAL NOT NULL,
    ended_at    REAL
);
CREATE TABLE IF NOT EXISTS turns (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL REFERENCES sessions(id),
    n           INTEGER NOT NULL,
    peer_id     TEXT NOT NULL,
    status      TEXT NOT NULL,          -- running | CONTINUE | DONE | ERROR | TIMEOUT | LOST
    next_agent  TEXT,
    summary     TEXT,
    output_tail TEXT,
    commit_sha  TEXT,
    files       TEXT,
    started_at  REAL NOT NULL,
    ended_at    REAL
);
CREATE TABLE IF NOT EXISTS notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL NOT NULL,
    kind        TEXT NOT NULL,          -- STARTED | DONE | INFO
    from_peer   TEXT NOT NULL,
    session_id  TEXT,
    turn        INTEGER,
    body        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS peers (
    peer_id     TEXT PRIMARY KEY,       -- a name belongs to the first install that used it
    instance    TEXT NOT NULL,          -- sha256 of that install's id
    first_seen  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS turns_by_session ON turns(session_id, n);
"""
GRACE = 120  # seconds a cancelled runner gets to stop before the hub cuts it off


class Store:
    """SQLite persistence. All calls happen on the event-loop thread."""

    def __init__(self, path: str):
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        now = time.time()
        # Anything still "running" belongs to a previous hub process.
        self.db.execute(
            "UPDATE turns SET status='LOST', ended_at=? WHERE status='running'", (now,)
        )
        self.db.execute(
            "UPDATE sessions SET status='ended', end_reason='hub_restart', ended_at=? "
            "WHERE status='running'",
            (now,),
        )
        # Identifies this database; runners reset their note cursors when it changes.
        self.db.execute("INSERT OR IGNORE INTO meta VALUES ('epoch', ?)", (uuid.uuid4().hex,))
        self.epoch = self.db.execute("SELECT value FROM meta WHERE key='epoch'").fetchone()[0]

    def claim_peer(self, peer_id: str, instance: str) -> bool:
        """First install to use a name owns it, even while offline."""
        h = hashlib.sha256(instance.encode()).hexdigest()
        self.db.execute("INSERT OR IGNORE INTO peers VALUES (?,?,?)", (peer_id, h, time.time()))
        row = self.db.execute("SELECT instance FROM peers WHERE peer_id=?", (peer_id,)).fetchone()
        return hmac.compare_digest(row[0], h)

    def new_session(self, sid, mode, task, first_peer, max_turns):
        self.db.execute(
            "INSERT INTO sessions VALUES (?,?,?,?,?,'running',NULL,?,NULL)",
            (sid, mode, task, first_peer, max_turns, time.time()),
        )

    def end_session(self, sid, reason):
        self.db.execute(
            "UPDATE sessions SET status='ended', end_reason=?, ended_at=? WHERE id=?",
            (reason, time.time(), sid),
        )

    def start_turn(self, sid, n, peer_id) -> int:
        cur = self.db.execute(
            "INSERT INTO turns (session_id, n, peer_id, status, started_at) "
            "VALUES (?,?,?,'running',?)",
            (sid, n, peer_id, time.time()),
        )
        return cur.lastrowid

    def finish_turn(self, turn_id, status, result: dict | None = None):
        r = result or {}
        self.db.execute(
            "UPDATE turns SET status=?, next_agent=?, summary=?, output_tail=?, "
            "commit_sha=?, files=?, ended_at=? WHERE id=?",
            (
                status,
                r.get("next_agent"),
                r.get("summary"),
                r.get("output_tail"),
                r.get("commit"),
                "\n".join(r.get("files") or []),
                time.time(),
                turn_id,
            ),
        )

    def transcript(self, sid, limit) -> list[dict]:
        rows = self.db.execute(
            "SELECT n, peer_id, status, summary, output_tail, commit_sha FROM turns "
            "WHERE session_id=? AND status!='running' ORDER BY n DESC LIMIT ?",
            (sid, limit),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def add_note(self, kind, from_peer, session_id, turn, body) -> dict:
        ts = time.time()
        cur = self.db.execute(
            "INSERT INTO notes (ts, kind, from_peer, session_id, turn, body) "
            "VALUES (?,?,?,?,?,?)",
            (ts, kind, from_peer, session_id, turn, body),
        )
        return {
            "id": cur.lastrowid, "ts": ts, "kind": kind, "from": from_peer,
            "session_id": session_id, "turn": turn, "body": body,
        }

    def notes_after(self, note_id, limit=200) -> list[dict]:
        rows = self.db.execute(
            "SELECT id, ts, kind, from_peer AS 'from', session_id, turn, body FROM notes "
            "WHERE id>? ORDER BY id LIMIT ?",
            (note_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def max_note_id(self) -> int:
        return self.db.execute("SELECT COALESCE(MAX(id), 0) FROM notes").fetchone()[0]

    def recent_sessions(self, limit=10) -> list[dict]:
        rows = self.db.execute(
            "SELECT s.id, s.mode, s.first_peer, s.status, s.end_reason, s.max_turns, "
            "s.created_at, substr(s.task,1,80) AS task, "
            "(SELECT COUNT(*) FROM turns t WHERE t.session_id=s.id) AS turns "
            "FROM sessions s ORDER BY s.created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


@dataclass
class Peer:
    peer_id: str
    agent: str
    ws: ServerConnection
    # Future resolved by this peer's TURN_DONE for the turn it holds, if any.
    pending: tuple[str, int, asyncio.Future] | None = None
    instance: str = ""


@dataclass
class Session:
    id: str
    mode: str
    task: str
    first_peer: str
    max_turns: int
    watchers: set = field(default_factory=set)
    cancelled: bool = False


class Hub:
    def __init__(self, secret: str, order_secret: str, store: Store, max_turns: int,
                 turn_timeout: float, transcript_turns: int):
        # Two tokens: runners hold `secret`, which cannot give orders; people who give
        # orders hold `order_secret`. A machine that only runs an agent never needs the
        # order token, so a hijacked agent there cannot command the rest of the team.
        self.secret = secret.encode()
        self.order_secret = order_secret.encode()
        self.store = store
        self.max_turns_ceiling = max_turns
        self.turn_timeout = turn_timeout
        self.transcript_turns = transcript_turns
        self.peers: dict[str, Peer] = {}
        self.sessions: dict[str, Session] = {}
        self.lock = asyncio.Lock()          # the single global turn lock
        self.lock_holder: dict | None = None

    # ---------------------------------------------------------------- auth
    def process_request(self, connection, request):
        header = request.headers.get("Authorization", "")
        token = (header[7:] if header.startswith("Bearer ") else "").encode()
        if hmac.compare_digest(token, self.order_secret):
            connection.rt_can_order = True
        elif hmac.compare_digest(token, self.secret):
            connection.rt_can_order = False
        else:
            log.warning("rejected unauthenticated connection from %s", connection.remote_address)
            return connection.respond(HTTPStatus.UNAUTHORIZED, "unauthorized\n")
        return None

    # ------------------------------------------------------------ plumbing
    async def send(self, ws, msg: dict) -> bool:
        try:
            await ws.send(encode(msg))
            return True
        except ConnectionClosed:
            return False

    async def emit(self, session: Session, event: str, **data):
        msg = {"type": "EVENT", "event": event, "session_id": session.id, **data}
        for ws in list(session.watchers):
            if not await self.send(ws, msg):
                session.watchers.discard(ws)

    def roster(self) -> list[dict]:
        return [{"peer_id": p.peer_id, "agent": p.agent} for p in self.peers.values()]

    # ------------------------------------------------------------- handler
    async def handler(self, ws: ServerConnection):
        try:
            hello = decode(await asyncio.wait_for(ws.recv(), timeout=10))
        except (asyncio.TimeoutError, ConnectionClosed, ValueError):
            await ws.close(4000, "expected HELLO")
            return
        if hello.get("type") != "HELLO" or hello.get("protocol") != PROTOCOL_VERSION:
            await ws.close(4000, "bad HELLO or protocol version")
            return
        if hello.get("role") == "peer":
            await self.serve_peer(ws, hello)
        else:
            await self.serve_client(ws)

    async def serve_peer(self, ws: ServerConnection, hello: dict):
        peer_id = str(hello.get("peer_id", ""))
        if not PEER_ID_RE.match(peer_id):
            await ws.close(4001, "invalid peer_id")
            return
        instance = str(hello.get("instance", ""))
        if len(instance) < 16 or not self.store.claim_peer(peer_id, instance):
            # Another install owns this name (online or not): refuse, don't impersonate.
            log.warning("refused peer name %s from %s: owned by another install",
                        peer_id, ws.remote_address)
            await ws.close(4009, f"name {peer_id!r} belongs to another install"[:120])
            return
        old = self.peers.get(peer_id)
        if old is not None:
            # Same install reconnecting before its old socket timed out: replace it.
            log.info("peer %s reconnected; dropping its old connection", peer_id)
            self._fail_pending(old, "LOST")
            await old.ws.close(4002, "replaced by new connection")
        agent = str(hello.get("agent", ""))
        peer = Peer(peer_id, agent if PEER_ID_RE.match(agent) else "unknown", ws, instance=instance)
        self.peers[peer_id] = peer
        log.info("peer %s (%s) connected from %s", peer_id, peer.agent, ws.remote_address)
        await self.send(ws, {"type": "WELCOME", "peers": self.roster(), "epoch": self.store.epoch})
        # Replay notes this peer missed while offline (or while the hub was down).
        # A brand-new peer starts from the newest notes, not the oldest.
        last = int(hello.get("last_note_id") or 0) or max(0, self.store.max_note_id() - 30)
        for note in self.store.notes_after(last):
            if note["from"] != peer_id:
                await self.send(ws, {"type": "NOTE", "note": note})
        try:
            async for raw in ws:
                try:
                    msg = decode(raw)
                except ValueError:
                    continue
                if msg["type"] == "TURN_DONE":
                    self._on_turn_done(peer, msg)
        except ConnectionClosed:
            pass
        finally:
            if self.peers.get(peer_id) is peer:
                del self.peers[peer_id]
                self._fail_pending(peer, "LOST")
                log.info("peer %s disconnected", peer_id)

    def _fail_pending(self, peer: Peer, status: str):
        if peer.pending and not peer.pending[2].done():
            peer.pending[2].set_result({"status": status, "summary": "peer disconnected"})
        peer.pending = None

    def _on_turn_done(self, peer: Peer, msg: dict):
        if not peer.pending:
            log.warning("unexpected TURN_DONE from %s", peer.peer_id)
            return
        sid, n, fut = peer.pending
        if msg.get("session_id") != sid or msg.get("turn") != n or fut.done():
            log.warning("stale TURN_DONE from %s for %s#%s", peer.peer_id,
                        msg.get("session_id"), msg.get("turn"))
            return
        fut.set_result(msg)

    async def note(self, kind: str, peer_id: str, s: Session, n: int, body: str):
        """Team notes are written by the hub from turn data, never relayed agent text."""
        body = " ".join(body.split())[:400]
        note = self.store.add_note(kind, peer_id, s.id, n, body)
        for other in list(self.peers.values()):
            if other.peer_id != peer_id:
                await self.send(other.ws, {"type": "NOTE", "note": note})
        await self.emit(s, "NOTE", note=note)

    async def serve_client(self, ws: ServerConnection):
        await self.send(ws, {"type": "WELCOME", "peers": self.roster()})
        try:
            async for raw in ws:
                try:
                    msg = decode(raw)
                except ValueError:
                    continue
                if msg["type"] == "ORDER":
                    if not getattr(ws, "rt_can_order", False):
                        await self.send(ws, {"type": "REJECTED", "reason":
                                             "this machine's token can't give orders "
                                             "(it joined with a runner-only invite)"})
                        continue
                    await self._on_order(ws, msg)
                elif msg["type"] == "CANCEL":
                    await self._on_cancel(ws, msg)
                elif msg["type"] == "STATUS":
                    await self.send(ws, {
                        "type": "STATUS_REPLY",
                        "peers": self.roster(),
                        "lock_holder": self.lock_holder,
                        "active_sessions": len(self.sessions),
                        "sessions": self.store.recent_sessions(),
                    })
        except ConnectionClosed:
            pass
        finally:
            for s in self.sessions.values():
                s.watchers.discard(ws)

    async def _on_cancel(self, ws, msg: dict):
        if not getattr(ws, "rt_can_order", False):
            await self.send(ws, {"type": "REJECTED", "reason": "this machine's token can't cancel"})
            return
        sid = msg.get("session_id") or (self.lock_holder or {}).get("session_id")
        s = self.sessions.get(sid)
        if s is None:
            await self.send(ws, {"type": "REJECTED", "reason": f"no running session {sid!r}"})
            return
        s.cancelled = True
        for peer in self.peers.values():  # stop the turn in progress, if it is this session's
            if peer.pending and peer.pending[0] == s.id:
                await self.send(peer.ws, {"type": "CANCEL", "session_id": s.id,
                                          "turn": peer.pending[1]})
        log.info("session %s cancelled by a client", s.id)
        await self.send(ws, {"type": "CANCELLED", "session_id": s.id})

    async def _on_order(self, ws, msg: dict):
        mode = msg.get("mode", NOTIFY_ONLY)
        to = msg.get("to")
        task = str(msg.get("task", "")).strip()
        if mode not in MODES or not task:
            await self.send(ws, {"type": "REJECTED", "reason": "need a mode and a task"})
            return
        if to not in self.peers:
            await self.send(ws, {"type": "REJECTED",
                                 "reason": f"peer {to!r} is not connected",
                                 "peers": self.roster()})
            return
        requested = int(msg.get("max_turns") or self.max_turns_ceiling)
        max_turns = 1 if mode == NOTIFY_ONLY else max(1, min(requested, self.max_turns_ceiling))
        session = Session(uuid.uuid4().hex[:12], mode, task, to, max_turns)
        if msg.get("follow", True):
            session.watchers.add(ws)
        self.sessions[session.id] = session
        self.store.new_session(session.id, mode, task, to, max_turns)
        await self.send(ws, {"type": "ACCEPTED", "session_id": session.id,
                             "max_turns": max_turns, "mode": mode})
        log.info("session %s: %s -> %s (max %d turns)", session.id, mode, to, max_turns)
        asyncio.create_task(self.run_session(session))

    # ------------------------------------------------------- session loop
    async def run_session(self, s: Session):
        reason = "max_turns"
        peer_id = s.first_peer
        try:
            for n in range(1, s.max_turns + 1):
                if s.cancelled:
                    reason = "cancelled"
                    break
                result, status = await self._run_turn(s, n, peer_id)
                if s.cancelled:
                    reason = "cancelled"
                    break
                if status in ("TIMEOUT", "LOST", "OFFLINE", ERROR):
                    reason = f"{status.lower()}:{peer_id}"
                    break
                if s.mode == NOTIFY_ONLY:
                    reason = "done"
                    break
                if result.get("status") == DONE:
                    reason = "done"
                    break
                nxt = result.get("next_agent")
                if not nxt:
                    reason = "no_next_agent"
                    break
                peer_id = nxt
        except Exception:
            log.exception("session %s crashed", s.id)
            reason = "hub_error"
        self.store.end_session(s.id, reason)
        log.info("session %s ended: %s", s.id, reason)
        await self.emit(s, "SESSION_END", reason=reason)
        self.sessions.pop(s.id, None)

    async def _run_turn(self, s: Session, n: int, peer_id: str) -> tuple[dict, str]:
        async with self.lock:
            if s.cancelled:  # cancelled while queued for the lock
                return {}, "CANCELLED"
            peer = self.peers.get(peer_id)
            if peer is None:
                await self.emit(s, "TURN_SKIPPED", turn=n, peer_id=peer_id,
                                reason="peer offline or unknown")
                return {}, "OFFLINE"
            fut = asyncio.get_running_loop().create_future()
            peer.pending = (s.id, n, fut)
            turn_id = self.store.start_turn(s.id, n, peer_id)
            self.lock_holder = {"peer_id": peer_id, "session_id": s.id, "turn": n,
                                "since": time.time()}
            turn_msg = {
                "type": "TURN",
                "session_id": s.id,
                "turn": n,
                "max_turns": s.max_turns,
                "mode": s.mode,
                "task": s.task,
                "peers": self.roster(),
                "transcript": self.store.transcript(s.id, self.transcript_turns),
            }
            await self.emit(s, "TURN_STARTED", turn=n, peer_id=peer_id)
            await self.note("STARTED", peer_id, s, n, f"started {s.mode} turn {n}: {s.task[:160]}")
            try:
                if not await self.send(peer.ws, turn_msg):
                    result, status = {}, "LOST"
                else:
                    try:
                        result = await asyncio.wait_for(fut, timeout=self.turn_timeout)
                        status = result.get("status") or ERROR
                    except asyncio.TimeoutError:
                        result, status = {}, "TIMEOUT"
                        await self._stop_runner(peer, s, n, fut)
            finally:
                peer.pending = None
                self.lock_holder = None
            self.store.finish_turn(turn_id, status, result)
            files = result.get("files") or []
            done = f"{status}: {result.get('summary') or ''}"
            if result.get("commit"):
                done += f" [commit {result['commit'][:8]}: {', '.join(files[:8])}]"
            await self.note("DONE", peer_id, s, n, done)
        await self.emit(s, "TURN_DONE", turn=n, peer_id=peer_id, status=status,
                        next_agent=result.get("next_agent"), summary=result.get("summary"),
                        commit=result.get("commit"), files=result.get("files"))
        return result, status

    async def _stop_runner(self, peer: Peer, s: Session, n: int, fut: asyncio.Future):
        """Keep the lock until a timed-out runner has really stopped, so a late push
        can't race the next turn. If it doesn't answer, cut its connection: the
        runner then kills its agent and never pushes without the hub."""
        await self.send(peer.ws, {"type": "CANCEL", "session_id": s.id, "turn": n})
        try:
            await asyncio.wait_for(asyncio.shield(fut), timeout=GRACE)
        except asyncio.TimeoutError:
            log.warning("runner %s ignored CANCEL for %ss; disconnecting it", peer.peer_id, GRACE)
            await peer.ws.close(4008, "turn timed out")


async def serve(secret: str, order_secret: str, host: str, port: int, db: str,
                max_turns: int = 12, turn_timeout: float = 1800, transcript_turns: int = 6,
                ngrok_token: str | None = None, url_file: str | None = None):
    if len(secret) < 16 or len(order_secret) < 16 or secret == order_secret:
        raise SystemExit("hub needs two different tokens of at least 16 characters")
    hub = Hub(secret, order_secret, Store(db), max_turns, turn_timeout, transcript_turns)
    async with ws_serve(hub.handler, host, port, process_request=hub.process_request,
                        ping_interval=20, ping_timeout=20, max_size=8 * 2**20):
        log.info("hub listening on ws://%s:%d (db=%s)", host, port, db)
        listener = None
        if ngrok_token:
            from roundtable.tunnel import open_tunnel
            try:
                listener, url = await open_tunnel(port, ngrok_token)
            except Exception as e:
                raise SystemExit(f"ngrok tunnel failed: {e}")
            log.info("public address (ngrok, TLS): %s", url)
            if url_file:
                with open(url_file, "w", encoding="utf-8") as f:
                    f.write(url)
        await asyncio.Future()
        del listener
