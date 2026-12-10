#!/usr/bin/env python3
"""peer-hub: the relay for two DSH instances that talk to each other.

Single file, Python 3.10+, standard library only: no venv, no pip, no
build step.  Both peers connect *outbound* (HTTP long poll), so neither
machine needs a public address or an inbound port.

Semantics
---------
* ``Bearer <token>`` authenticates a peer.  The token decides *who you
  are*; the envelope's ``from`` must equal that identity, otherwise any
  peer holding its own token could impersonate another one.
* Every peer owns an in-memory queue.  A message stays queued until the
  receiver acks it, so a receiver that crashes before acking gets it
  again on the next poll (at-least-once; receivers dedupe by ``id``).
* ``cursor`` is a monotonically increasing sequence number per hub, not
  per peer.
* The hub enforces the three guards the Harness does not provide: hop
  limit, per-sender token bucket, maximum body size.
* State is in memory: a hub restart drops queued messages.  That is the
  documented trade-off for M0-M2; attach SQLite when it starts to hurt.

Endpoints
---------
``GET  /healthz``                    peer table, queue depth, version
``POST /v1/send``                    deliver (waiting briefly for ack)
``GET  /v1/recv?cursor=N&timeout=S`` long poll for new messages
``POST /v1/ack``                     receiver confirms injection
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import signal
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

VERSION = "0.1.0"

ID_RE = re.compile(r"^[A-Za-z0-9._:-]{6,128}$")
THREAD_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
MAX_REQUEST_BYTES = 1024 * 1024


def now() -> float:
    return time.time()


def log(event: str, **fields: Any) -> None:
    """One machine-readable line per event; greppable long after the fact."""
    record = {"ts": round(now(), 3), "event": event, **fields}
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    with _LOG_LOCK:
        print(line, flush=True)
        if _LOG_FILE is not None:
            try:
                _LOG_FILE.write(line + "\n")
                _LOG_FILE.flush()
            except OSError:
                pass


_LOG_LOCK = threading.Lock()
_LOG_FILE = None


class Message:
    """One envelope in flight."""

    __slots__ = ("seq", "id", "src", "dst", "thread", "hop", "text", "ts", "event", "result")

    def __init__(self, seq: int, id: str, src: str, dst: str, thread: str, hop: int, text: str, ts: float):
        self.seq = seq
        self.id = id
        self.src = src
        self.dst = dst
        self.thread = thread
        self.hop = hop
        self.text = text
        self.ts = ts
        self.event = threading.Event()
        self.result: dict[str, Any] | None = None

    def wire(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "id": self.id,
            "from": self.src,
            "to": self.dst,
            "thread": self.thread,
            "hop": self.hop,
            "text": self.text,
            "ts": self.ts,
        }


class Peer:
    """One authenticated endpoint."""

    def __init__(self, name: str, token: str, burst: float):
        self.name = name
        self.token = token
        self.queue: dict[int, Message] = {}
        self.by_id: dict[str, Message] = {}
        self.last_seen = 0.0
        self.cursor_hint = 0
        self.polls = 0
        self.bucket = float(burst)
        self.bucket_refilled = time.monotonic()
        self.cond = threading.Condition()


class ProtocolError(Exception):
    def __init__(self, status: int, code: str, detail: str):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


class Hub:
    def __init__(self, peers: dict[str, str], options: argparse.Namespace):
        self.lock = threading.RLock()
        self.options = options
        self.peers: dict[str, Peer] = {}
        self.by_token: dict[str, Peer] = {}
        for name, token in peers.items():
            peer = Peer(name, token, options.rate)
            # Every peer's condition shares the hub lock, so a mutation and
            # the wake-up that follows it are one critical section.
            peer.cond = threading.Condition(self.lock)
            self.peers[name] = peer
            self.by_token[token] = peer
        self.seq = 0
        # Identifies this process. Clients persist their cursor, but the queue is
        # in memory, so a restart resets sequence numbers: a client that kept its
        # old cursor would never see anything again. The instance id lets a client
        # notice the reset instead of silently starving.
        self.instance = uuid.uuid4().hex[:16]
        self.seen: dict[str, tuple[float, dict[str, Any]]] = {}
        # mtime of the peers file this process last loaded; a change means the
        # platform registered or revoked a peer and the next request reloads.
        try:
            self._peers_mtime = os.stat(options.peers).st_mtime_ns if options.peers else None
        except OSError:
            self._peers_mtime = None

    # -- auth ---------------------------------------------------------
    def sync_peers(self) -> None:
        """Reload the peers file when it changes, so registration needs no restart."""
        path = self.options.peers
        if not path:
            return
        try:
            mtime = os.stat(path).st_mtime_ns
        except OSError:
            return
        if mtime == self._peers_mtime:
            return
        try:
            configured = load_peers(path)
        except (SystemExit, OSError, ValueError) as exc:
            # Do not record the mtime: a transient read failure must be retried
            # on the next request instead of permanently ignoring the change.
            log("peers-reload-failed", error=str(exc))
            return
        self._peers_mtime = mtime
        with self.lock:
            for name, token in configured.items():
                peer = self.peers.get(name)
                if peer is None:
                    peer = Peer(name, token, self.options.rate)
                    peer.cond = threading.Condition(self.lock)
                    self.peers[name] = peer
                    log("peer-registered", peer=name)
                elif not hmac.compare_digest(peer.token, token):
                    peer.token = token
                    log("peer-token-rotated", peer=name)
            for name in [name for name in self.peers if name not in configured]:
                del self.peers[name]
                log("peer-removed", peer=name)
            self.by_token = {peer.token: peer for peer in self.peers.values()}
            log("peers-reloaded", peers=sorted(configured))

    def authenticate(self, header: str | None) -> Peer:
        if not header or not header.lower().startswith("bearer "):
            raise ProtocolError(401, "unauthorized", "missing bearer token")
        token = header[7:].strip()
        peer = None
        for candidate in self.peers.values():
            if hmac.compare_digest(candidate.token, token):
                peer = candidate
                break
        if peer is None:
            raise ProtocolError(401, "unauthorized", "unknown token")
        return peer

    # -- rate limit ---------------------------------------------------
    def charge(self, peer: Peer) -> None:
        """Token bucket: refuses the send when the bucket is empty."""
        window = max(1.0, float(self.options.rate_window))
        capacity = float(self.options.rate)
        elapsed = time.monotonic() - peer.bucket_refilled
        peer.bucket = min(capacity, peer.bucket + elapsed * (capacity / window))
        peer.bucket_refilled = time.monotonic()
        if peer.bucket < 1.0:
            retry = (1.0 - peer.bucket) * (window / capacity)
            raise ProtocolError(429, "rate-limited", f"try again in {retry:.1f}s")
        peer.bucket -= 1.0

    # -- queue --------------------------------------------------------
    def _expire_locked(self, peer: Peer) -> None:
        ttl = self.options.ttl_hours * 3600
        if ttl <= 0:
            return
        cutoff = now() - ttl
        for seq in [seq for seq, msg in peer.queue.items() if msg.ts < cutoff]:
            msg = peer.queue.pop(seq)
            peer.by_id.pop(msg.id, None)
            log("drop", peer=peer.name, id=msg.id, reason="ttl")

    def _remember_locked(self, msg: Message) -> None:
        if self.options.ack_wait >= 0:
            self.seen[msg.id] = (now(), {"seq": msg.seq, "to": msg.dst, "thread": msg.thread, "hop": msg.hop})
        if len(self.seen) > self.options.dedupe:
            cutoff = len(self.seen) - self.options.dedupe
            for stale in list(self.seen)[:cutoff]:
                self.seen.pop(stale, None)

    # -- operations ---------------------------------------------------
    def send(self, sender: Peer, envelope: dict[str, Any]) -> dict[str, Any]:
        msg_id = envelope.get("id")
        if not isinstance(msg_id, str) or not ID_RE.match(msg_id):
            raise ProtocolError(400, "bad-request", "id must be 6-128 chars of [A-Za-z0-9._:-]")
        src = envelope.get("from")
        if src != sender.name:
            raise ProtocolError(403, "from-mismatch", f"token belongs to {sender.name!r}, envelope says {src!r}")
        dst = envelope.get("to")
        target = self.peers.get(dst) if isinstance(dst, str) else None
        if target is None:
            raise ProtocolError(404, "unknown-peer", f"no peer named {dst!r}")
        if target is sender:
            raise ProtocolError(400, "bad-request", "a peer cannot send to itself")

        text = envelope.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ProtocolError(400, "bad-request", "text must be a non-empty string")
        size = len(text.encode("utf-8"))
        if size > self.options.max_bytes:
            raise ProtocolError(413, "too-large", f"{size} bytes exceeds {self.options.max_bytes}")

        hop_raw = envelope.get("hop", 1)
        if not isinstance(hop_raw, int) or hop_raw < 1:
            raise ProtocolError(400, "bad-request", "hop must be a positive integer")
        if hop_raw > self.options.max_hop:
            raise ProtocolError(400, "hop-limit", f"hop {hop_raw} exceeds {self.options.max_hop}")

        thread = envelope.get("thread") or "default"
        if not isinstance(thread, str) or not THREAD_RE.match(thread):
            raise ProtocolError(400, "bad-request", "thread must be 1-128 chars of [A-Za-z0-9._:-]")

        with self.lock:
            duplicate = self.seen.get(msg_id)
            if duplicate is not None:
                log("duplicate", peer=sender.name, id=msg_id, to=dst)
                return {"ok": True, "id": msg_id, "delivery": "duplicate", "queued": len(target.queue)}

            self.charge(sender)

            self.seq += 1
            msg = Message(self.seq, msg_id, sender.name, dst, thread, hop_raw, text, now())
            target.queue[msg.seq] = msg
            target.by_id[msg.id] = msg
            self._remember_locked(msg)
            while len(target.queue) > self.options.max_queue:
                oldest = min(target.queue)
                dropped = target.queue.pop(oldest)
                target.by_id.pop(dropped.id, None)
                log("drop", peer=dst, id=dropped.id, reason="queue-full")
            target.cond.notify_all()
            log("send", peer=sender.name, to=dst, id=msg_id, hop=hop_raw, bytes=size, seq=msg.seq, queued=len(target.queue))

        if self.options.ack_wait <= 0:
            return {"ok": True, "id": msg_id, "delivery": "queued", "queued": len(target.queue)}

        msg.event.wait(self.options.ack_wait)
        with self.lock:
            result = msg.result
            queued = len(target.queue)
        if result is None:
            return {"ok": True, "id": msg_id, "delivery": "queued", "queued": queued}
        if result.get("status") == "injected":
            return {
                "ok": True,
                "id": msg_id,
                "delivery": "delivered",
                "sessionId": result.get("sessionId"),
                "queued": queued,
            }
        return {
            "ok": True,
            "id": msg_id,
            "delivery": "nack",
            "error": result.get("error") or "injection failed",
            "queued": queued,
        }

    def recv(self, peer: Peer, cursor: int, timeout: float) -> dict[str, Any]:
        # A misbehaving client that leaks polls instead of replacing them would
        # otherwise pin one hub thread per leak for the whole poll timeout.
        with self.lock:
            if peer.polls >= self.options.max_polls:
                raise ProtocolError(429, "too-many-polls", f"at most {self.options.max_polls} concurrent polls per peer")
            peer.polls += 1
        try:
            return self._recv_locked(peer, cursor, timeout)
        finally:
            with self.lock:
                peer.polls -= 1

    def _recv_locked(self, peer: Peer, cursor: int, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.0, timeout)
        with self.lock:
            while True:
                peer.last_seen = now()
                self._expire_locked(peer)
                batch = [peer.queue[seq] for seq in sorted(peer.queue) if seq > cursor]
                if batch:
                    peer.cursor_hint = batch[-1].seq
                    for msg in batch:
                        log("recv", peer=peer.name, id=msg.id, hop=msg.hop, seq=msg.seq)
                    return {
                        "ok": True,
                        "messages": [msg.wire() for msg in batch],
                        "cursor": batch[-1].seq,
                        "queued": len(peer.queue),
                        "instance": self.instance,
                    }
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return {"ok": True, "messages": [], "cursor": cursor, "queued": len(peer.queue), "instance": self.instance}
                peer.cond.wait(remaining)

    def ack(self, peer: Peer, ids: list[str], status: str, session_id: str | None, error: str | None) -> dict[str, Any]:
        acked = 0
        unknown = 0
        with self.lock:
            for msg_id in ids:
                msg = peer.by_id.pop(msg_id, None)
                if msg is None:
                    unknown += 1
                    continue
                peer.queue.pop(msg.seq, None)
                msg.result = {"status": status, "sessionId": session_id, "error": error}
                msg.event.set()
                acked += 1
            log("ack", peer=peer.name, ids=len(ids), status=status, session_id=session_id, acked=acked, unknown=unknown)
        return {"ok": True, "acked": acked, "unknown": unknown}

    def health(self, viewer: Peer) -> dict[str, Any]:
        with self.lock:
            table = {}
            t = now()
            for peer in self.peers.values():
                table[peer.name] = {
                    "online": bool(peer.last_seen and t - peer.last_seen < self.options.presence_window),
                    "queued": len(peer.queue),
                    "last_seen": round(peer.last_seen, 3) if peer.last_seen else None,
                }
            return {
                "ok": True,
                "version": VERSION,
                "instance": self.instance,
                "now": round(t, 3),
                "you": viewer.name,
                "peers": table,
            }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"peer-hub/{VERSION}"

    # Silence the default stderr access log; every meaningful event is logged
    # by Hub with structured fields instead.
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        return

    # -- plumbing -----------------------------------------------------
    @property
    def hub(self) -> Hub:
        return self.server.hub  # type: ignore[attr-defined]

    def _body(self) -> dict[str, Any]:
        length_raw = self.headers.get("Content-Length")
        if not length_raw:
            raise ProtocolError(411, "bad-request", "Content-Length required")
        try:
            length = int(length_raw)
        except ValueError:
            raise ProtocolError(400, "bad-request", "invalid Content-Length") from None
        if length < 0 or length > MAX_REQUEST_BYTES:
            raise ProtocolError(413, "too-large", f"body exceeds {MAX_REQUEST_BYTES} bytes")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProtocolError(400, "bad-request", f"invalid JSON body: {exc}") from None
        if not isinstance(parsed, dict):
            raise ProtocolError(400, "bad-request", "body must be a JSON object")
        return parsed

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            # The client vanished, which is routine: a peer aborts its long poll
            # on shutdown or on a network change. Never let that reach
            # socketserver's traceback printer.
            self.close_connection = True

    def _fail(self, exc: ProtocolError) -> None:
        log("reject", code=exc.code, detail=exc.detail)
        self._send(exc.status, {"ok": False, "error": exc.code, "detail": exc.detail})

    def _dispatch(self, method: str) -> None:
        try:
            self.hub.sync_peers()
            if method == "GET":
                self._get()
            else:
                self._post()
        except ProtocolError as exc:
            self._fail(exc)
        except OSError:
            self.close_connection = True
        except Exception as exc:  # noqa: BLE001 - a relay must not die on one bad request
            log("error", error=repr(exc))
            self._send(500, {"ok": False, "error": "internal", "detail": repr(exc)})

    # -- routes -------------------------------------------------------
    def _get(self) -> None:
        url = urlparse(self.path)
        peer = self.hub.authenticate(self.headers.get("Authorization"))
        if url.path == "/healthz":
            self._send(200, self.hub.health(peer))
            return
        if url.path == "/v1/recv":
            query = parse_qs(url.query)
            try:
                cursor = int(query.get("cursor", ["0"])[0])
                timeout = float(query.get("timeout", ["25"])[0])
            except ValueError:
                raise ProtocolError(400, "bad-request", "cursor/timeout must be numbers") from None
            timeout = min(max(timeout, 0.0), float(self.hub.options.max_poll))
            self._send(200, self.hub.recv(peer, cursor, timeout))
            return
        raise ProtocolError(404, "not-found", f"no route for {url.path}")

    def _post(self) -> None:
        url = urlparse(self.path)
        peer = self.hub.authenticate(self.headers.get("Authorization"))
        if url.path == "/v1/send":
            envelope = self._body()
            self._send(200, self.hub.send(peer, envelope))
            return
        if url.path == "/v1/ack":
            body = self._body()
            ids = body.get("ids")
            if not isinstance(ids, list) or not ids or not all(isinstance(item, str) for item in ids):
                raise ProtocolError(400, "bad-request", "ids must be a non-empty string array")
            status = body.get("status") or "injected"
            if status not in ("injected", "failed"):
                raise ProtocolError(400, "bad-request", "status must be injected or failed")
            session_id = body.get("sessionId")
            if session_id is not None and not isinstance(session_id, str):
                raise ProtocolError(400, "bad-request", "sessionId must be a string")
            error = body.get("error")
            if error is not None and not isinstance(error, str):
                raise ProtocolError(400, "bad-request", "error must be a string")
            self._send(200, self.hub.ack(peer, ids, status, session_id, error))
            return
        raise ProtocolError(404, "not-found", f"no route for {url.path}")

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], hub: Hub):
        self.hub = hub
        super().__init__(address, Handler)


# -- configuration ----------------------------------------------------
def load_peers(path: str | None) -> dict[str, str]:
    """Read ``{"name": "token"}`` or ``{"name": {"token": "..."}}``."""
    if not path:
        return {}
    with open(path, "r", encoding="utf-8") as handle:
        raw = json.load(handle)
    if not isinstance(raw, dict):
        raise SystemExit(f"{path}: peers file must be a JSON object")
    peers: dict[str, str] = {}
    for name, value in raw.items():
        token = value.get("token") if isinstance(value, dict) else value
        if not isinstance(token, str) or not token.strip():
            raise SystemExit(f"{path}: peer {name!r} has no usable token")
        peers[str(name)] = token.strip()
    return peers


def parse_peer_args(items: list[str] | None) -> dict[str, str]:
    peers: dict[str, str] = {}
    for item in items or []:
        name, _, token = item.partition("=")
        if not name or not token:
            raise SystemExit(f"--peer expects NAME=TOKEN, got {item!r}")
        peers[name] = token
    return peers


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DSH peer-link relay")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default: loopback only)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--peers", help="JSON file with peer tokens")
    parser.add_argument("--peer", action="append", metavar="NAME=TOKEN", help="inline peer token (repeatable)")
    parser.add_argument("--max-hop", type=int, default=6)
    parser.add_argument("--max-bytes", type=int, default=32 * 1024)
    parser.add_argument("--max-queue", type=int, default=200)
    parser.add_argument("--ttl-hours", type=float, default=168.0)
    parser.add_argument("--rate", type=int, default=20, help="messages allowed per window, per sender")
    parser.add_argument("--rate-window", type=float, default=600.0)
    parser.add_argument("--ack-wait", type=float, default=8.0, help="seconds /v1/send waits for an ack (0 = do not wait)")
    parser.add_argument("--max-poll", type=float, default=30.0)
    parser.add_argument("--max-polls", type=int, default=4, help="concurrent long polls allowed per peer")
    parser.add_argument("--presence-window", type=float, default=60.0)
    parser.add_argument("--dedupe", type=int, default=1000)
    parser.add_argument("--log", help="also append structured logs to this file")
    return parser


def main(argv: list[str] | None = None) -> int:
    global _LOG_FILE
    options = build_parser().parse_args(argv)
    peers = {**load_peers(options.peers), **parse_peer_args(options.peer)}
    if not peers:
        raise SystemExit("no peers configured: pass --peers FILE or --peer NAME=TOKEN")
    if options.log:
        _LOG_FILE = open(options.log, "a", encoding="utf-8")  # noqa: SIM115 - closed on exit

    hub = Hub(peers, options)
    server = Server((options.host, options.port), hub)
    port = server.server_address[1]
    log("listening", host=options.host, port=port, peers=sorted(peers), version=VERSION)

    def stop(_signum: int, _frame: Any) -> None:
        log("shutdown", reason="signal")
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, stop)
        except (ValueError, OSError):
            pass

    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if _LOG_FILE is not None:
            _LOG_FILE.close()
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass
    raise SystemExit(main())
