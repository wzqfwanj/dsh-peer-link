#!/usr/bin/env python3
"""peer-link platform server: registration API, plugin download, static Vue app.

Standard library only, like the hub. The page itself is a Vue 3 + Vite build
(`platform/web`, output in `WEB_DIST`); this process never renders HTML.

Basic auth covers the whole site, including the API. `/v1/*` is not routed here:
Caddy sends the machine API straight to `hub.py`, so this process never sees
messages.

Environment
-----------
PLATFORM_PORT      listen port (default 8766)
PLATFORM_USER      basic-auth user (default "peer")
PLATFORM_PASSWORD  basic-auth password; empty disables auth (local development)
PEERS_FILE         hub peers file (default /etc/dsh-peer-hub/peers.json)
BUNDLE_FILE        plugin zip to serve (default /opt/dsh-peer-platform/dsh-peer-link.zip)
WEB_DIST           built Vue app (default /opt/dsh-peer-platform/web)
HUB_URL            public hub URL used in the generated snippet (default https://hub.wkeeli.cn)
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from typing import Any

VERSION = "0.2.0"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,23}$")
RESERVED = {"platform", "top", "hub", "admin", "system", "peer", "api"}
REGISTER_LIMIT_PER_IP = 10
REGISTER_WINDOW_SECONDS = 3600
MAX_BODY_BYTES = 16384

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".zip": "application/zip",
}


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


class Config:
    def __init__(self) -> None:
        self.port = int(env("PLATFORM_PORT", "8766"))
        self.user = env("PLATFORM_USER", "peer")
        self.password = env("PLATFORM_PASSWORD")
        self.peers_file = env("PEERS_FILE", "/etc/dsh-peer-hub/peers.json")
        self.bundle_file = env("BUNDLE_FILE", "/opt/dsh-peer-platform/dsh-peer-link.zip")
        self.web_dist = Path(env("WEB_DIST", "/opt/dsh-peer-platform/web")).resolve()
        self.hub_url = env("HUB_URL", "https://hub.wkeeli.cn").rstrip("/")
        self.lock = threading.Lock()
        self.register_hits: dict[str, list[float]] = {}
        # Group chat: the page speaks as `top`, the platform's own identity.
        self.chat_hub = env("CHAT_HUB", "http://127.0.0.1:8765").rstrip("/")
        self.chat_peer = env("CHAT_PEER", "top")
        self.chat_token = env("CHAT_TOKEN")
        self.chat_targets = [name.strip() for name in env("CHAT_TARGETS", "local,laptop").split(",") if name.strip()]
        # Durable chat history: the hub drops a message once acked, so this is
        # the only copy that survives a restart.
        self.chat_db = env("CHAT_DB", "/opt/dsh-peer-platform/data/chat.db")
        try:
            self.chat_keep = max(1, int(env("CHAT_KEEP", "2000") or "2000"))
        except ValueError:
            self.chat_keep = 2000


CFG = Config()


class Store:
    """Read-modify-write the hub's peers file, atomically and under a lock."""

    def __init__(self, path: str):
        self.path = path
        self.lock = threading.Lock()

    def read(self) -> dict[str, Any]:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"cannot read {self.path}: {exc}") from None

    def add(self, name: str, token: str) -> bool:
        """Add one peer; false when the name already exists."""
        with self.lock:
            peers = self.read()
            if name in peers:
                return False
            peers[name] = {"token": token}
            tmp = f"{self.path}.tmp-{os.getpid()}"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(peers, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
            return True


STORE = Store(CFG.peers_file)


def slugify(raw: str) -> str:
    value = raw.strip().lower().replace(" ", "-").replace("_", "-")
    value = re.sub(r"[^a-z0-9-]", "", value)
    value = re.sub(r"-{2,}", "-", value).strip("-")
    return value[:24]


def snippet(name: str, token: str) -> str:
    """The config block a new peer can paste as-is."""
    return (
        "- id: peer-link\n"
        "  name: '@local/dsh-peer-link'\n"
        "  config:\n"
        f"    self: {name}\n"
        f"    hubUrl: {CFG.hub_url}\n"
        f"    token: {token}\n"
        "    peers:\n"
        "      top: {}\n"
    )


def install_prompt(name: str, token: str) -> str:
    """A copy-paste prompt that lets the user's own DSH do the installation."""
    return (
        "帮我在这台电脑上安装并配置 DSH 对等通信插件（peer-link），装好后告诉我连接是否成功。\n"
        "\n"
        "1. 获取插件：从 GitHub 克隆 https://github.com/wzqfwanj/dsh-peer-link 到一个稳定目录"
        "（例如 ~/.dsh/plugins/dsh-peer-link）。\n"
        "2. 安装进当前 profile：用 plugin_manager 的 install_bundle 指向该目录"
        "（等价命令：dsh plugin --profile <profile> add <目录>）。\n"
        "3. 在当前 profile 的 cordis.patch.yml 顶层列表追加下面这一段，不要改动文件里已有的行：\n"
        "\n"
        "```yaml\n"
        "- id: peer-link\n"
        "  name: '@local/dsh-peer-link'\n"
        "  config:\n"
        f"    self: {name}\n"
        f"    hubUrl: {CFG.hub_url}\n"
        f"    token: {token}\n"
        "    peers:\n"
        "      top: {}\n"
        "```\n"
        "\n"
        "4. 重载插件（Plugins 页停用再启用，或重启 dsh），然后调用 peer_status 确认 connected 为 true。\n"
        "5. 这个 token 是这台机器的入口凭据：不要提交到仓库，也不要贴到公开渠道。\n"
    )


VOICE_MARK_RE = re.compile(r"\n?\[\[voice:(https://[^\s\]]+?)\]\]\s*$")


def voice_url_of(text: str) -> str | None:
    """The trailing voice marker's URL, kept alongside the raw text."""
    match = VOICE_MARK_RE.search(text)
    return match.group(1) if match else None


class Chat:
    """Group messages, persisted in SQLite when a database path is configured.

    The hub only relays; once a message is acked it is gone from the hub. This
    store is the durable side of the chat: it survives `dsh-peer-web` restarts
    and keeps the monotonic `id` used as the client's `since` cursor.
    """

    def __init__(self, path: str, keep: int, self_peer: str = "top") -> None:
        self.lock = threading.Lock()
        self.cursor = 0
        self.keep = max(1, keep)
        self.self_peer = self_peer
        self.index = 0
        self.messages: list[dict[str, Any]] = []
        self.db: sqlite3.Connection | None = None
        if not path:
            return
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(path, check_same_thread=False)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS messages("
                "id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "sender TEXT NOT NULL,"
                "text TEXT NOT NULL,"
                "at REAL NOT NULL,"
                "audio_url TEXT,"
                "channel TEXT NOT NULL DEFAULT 'all')"
            )
            self.db.commit()
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(messages)")}
            if "channel" not in columns:
                # Legacy rows: a peer's own messages go to that peer's channel;
                # anything sent by the page (no recorded target) falls back to 'all'.
                self.db.execute("ALTER TABLE messages ADD COLUMN channel TEXT NOT NULL DEFAULT 'all'")
                self.db.execute("UPDATE messages SET channel = sender WHERE sender <> ?", (self.self_peer,))
                self.db.commit()
            row = self.db.execute("SELECT COALESCE(MAX(id), 0) FROM messages").fetchone()
            self.index = int(row[0] or 0)
        except (OSError, sqlite3.Error) as exc:
            print(f"[web] chat persistence disabled: {exc!r}", flush=True)
            self.db = None

    def _append_memory(self, sender: str, text: str, at: float, channel: str) -> None:
        self.index += 1
        self.messages.append(
            {
                "id": self.index,
                "from": sender,
                "text": text,
                "at": at,
                "audioUrl": voice_url_of(text),
                "channel": channel,
            }
        )
        if len(self.messages) > self.keep:
            self.messages = self.messages[-self.keep:]

    def append(self, sender: str, text: str, at: float | None = None, channel: str = "all") -> None:
        moment = float(at or time.time())
        with self.lock:
            if self.db is None:
                self._append_memory(sender, text, moment, channel)
                return
            try:
                cursor = self.db.execute(
                    "INSERT INTO messages(sender, text, at, audio_url, channel) VALUES(?,?,?,?,?)",
                    (sender, text, moment, voice_url_of(text), channel),
                )
                self.index = int(cursor.lastrowid or self.index)
                self.db.execute("DELETE FROM messages WHERE id <= ?", (self.index - self.keep,))
                self.db.commit()
            except sqlite3.Error as exc:
                print(f"[web] chat write failed: {exc!r}", flush=True)
                self._append_memory(sender, text, moment, channel)

    def since(self, index: int, channel: str = "all") -> dict[str, Any]:
        index = max(0, index)
        with self.lock:
            if self.db is not None:
                try:
                    rows = self.db.execute(
                        "SELECT id, sender, text, at, audio_url, channel FROM messages"
                        " WHERE channel = ? AND id > ? ORDER BY id ASC LIMIT 500",
                        (channel, index),
                    ).fetchall()
                    return {
                        "channel": channel,
                        "index": rows[-1][0] if rows else index,
                        "messages": [
                            {
                                "id": row[0],
                                "from": row[1],
                                "text": row[2],
                                "at": row[3],
                                "audioUrl": row[4],
                                "channel": row[5],
                            }
                            for row in rows
                        ],
                    }
                except sqlite3.Error as exc:
                    print(f"[web] chat read failed: {exc!r}", flush=True)
            rows = [m for m in self.messages if m["channel"] == channel and m["id"] > index][:500]
            return {
                "channel": channel,
                "index": rows[-1]["id"] if rows else index,
                "messages": rows,
            }


CHAT = Chat(CFG.chat_db, CFG.chat_keep, CFG.chat_peer)


def hub_call(
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 25,
) -> dict[str, Any]:
    """One request to the hub as the page's own peer."""
    if not CFG.chat_token:
        raise RuntimeError("chat is not configured (CHAT_TOKEN missing)")
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(CFG.chat_hub + path, data=data, method="POST" if data else "GET")
    request.add_header("Authorization", f"Bearer {CFG.chat_token}")
    if data:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def chat_poller() -> None:
    """Receive messages addressed to the page's peer and keep them for the UI."""
    if not CFG.chat_token:
        print("[web] chat disabled: no CHAT_TOKEN", flush=True)
        return
    print(f"[web] chat peer={CFG.chat_peer} targets={CFG.chat_targets}", flush=True)
    backoff = 1.0
    while True:
        try:
            payload = hub_call(f"/v1/recv?cursor={CHAT.cursor}&timeout=20", timeout=30)
            backoff = 1.0
            ids = []
            for message in payload.get("messages") or []:
                sender = str(message.get("from") or "?")
                CHAT.append(
                    sender,
                    str(message.get("text") or ""),
                    message.get("ts"),
                    channel=sender if sender != CFG.chat_peer else "all",
                )
                ids.append(message.get("id"))
            if ids:
                try:
                    hub_call("/v1/ack", {"ids": ids, "status": "injected", "sessionId": CFG.chat_peer})
                except (urllib.error.URLError, OSError, ValueError):
                    pass
            cursor = payload.get("cursor")
            if isinstance(cursor, int) and cursor > CHAT.cursor:
                CHAT.cursor = cursor
        except (urllib.error.URLError, OSError, ValueError) as exc:
            print(f"[web] chat poll error {exc!r}", flush=True)
            time.sleep(min(backoff, 10))
            backoff = min(backoff * 2, 30)


def chat_send(text: str, targets: list[str]) -> list[dict[str, Any]]:
    """Send one human message to the given peers, in parallel."""

    def send_one(target: str) -> dict[str, Any]:
        message_id = f"web-{int(time.time() * 1000)}-{secrets.token_hex(3)}"
        try:
            receipt = hub_call(
                "/v1/send",
                {
                    "id": message_id,
                    "from": CFG.chat_peer,
                    "to": target,
                    "thread": "group",
                    "hop": 1,
                    "text": text,
                },
                timeout=20,
            )
            return {"to": target, "delivery": receipt.get("delivery"), "error": receipt.get("error")}
        except (urllib.error.URLError, OSError, ValueError) as exc:
            return {"to": target, "delivery": "error", "error": str(exc)[:200]}

    if not targets:
        return []
    with ThreadPoolExecutor(max_workers=min(4, len(targets))) as pool:
        return list(pool.map(send_one, targets))


TARGET_RE = re.compile(r"^@([a-z0-9-]+)\s+(.*)$", re.S)
LEAD_PARTICLES = ("在吗", "在不在", "呢", "吗", "，", ",", "。", "：", ":", "?", "？")


def route_chat(text: str) -> tuple[list[str], str]:
    """`@name ...` addresses one peer; a message that opens with a peer id does too."""
    match = TARGET_RE.match(text)
    if match:
        name, body = match.group(1), match.group(2).strip()
        if name in CFG.chat_targets and body:
            return [name], body
    for name in CFG.chat_targets:
        if not text.startswith(name):
            continue
        rest = text[len(name):].lstrip()
        if not rest or rest.startswith(LEAD_PARTICLES):
            return [name], text
    return list(CFG.chat_targets), text


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"peer-link-platform/{VERSION}"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        return

    # -- plumbing -----------------------------------------------------
    def _authorized(self) -> bool:
        if not CFG.password:
            return True
        header = self.headers.get("Authorization", "")
        if not header.lower().startswith("basic "):
            return False
        try:
            decoded = base64.b64decode(header[6:].strip()).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return False
        user, _, password = decoded.partition(":")
        return hmac.compare_digest(user, CFG.user) and hmac.compare_digest(password, CFG.password)

    def _send(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            self.close_connection = True

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _require_auth(self) -> bool:
        if self._authorized():
            return True
        self._send(
            401,
            b"unauthorized",
            "text/plain; charset=utf-8",
            {"WWW-Authenticate": 'Basic realm="peer-link platform", charset="UTF-8"'},
        )
        return False

    def _rate_ok(self) -> bool:
        ip = self.client_address[0]
        now = time.time()
        with CFG.lock:
            hits = [t for t in CFG.register_hits.get(ip, []) if now - t < REGISTER_WINDOW_SECONDS]
            if len(hits) >= REGISTER_LIMIT_PER_IP:
                CFG.register_hits[ip] = hits
                return False
            hits.append(now)
            CFG.register_hits[ip] = hits
        return True

    # -- routes -------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        try:
            path = self.path.split("?", 1)[0]
            if path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
                return
            if not self._require_auth():
                return
            if path == "/api/chat":
                query = parse_qs(urlparse(self.path).query)
                try:
                    since = int(query.get("since", ["0"])[0])
                except ValueError:
                    since = 0
                channel = (query.get("channel", ["all"])[0] or "all").strip()
                self._json(200, {**CHAT.since(max(0, since), channel), "targets": CFG.chat_targets})
                return
            if path in ("/", "/index.html"):
                self._serve_file(CFG.web_dist / "index.html", ".html")
                return
            if path == "/downloads/dsh-peer-link.zip":
                self._serve_file(Path(CFG.bundle_file), ".zip", filename="dsh-peer-link.zip")
                return
            self._serve_static(path)
        except Exception as exc:  # noqa: BLE001 - a page error must not kill the server
            print(f"[web] error {exc!r}", flush=True)
            self._json(500, {"error": "internal error"})

    def do_POST(self) -> None:  # noqa: N802
        try:
            if not self._require_auth():
                return
            path = self.path.split("?", 1)[0]
            if path == "/api/chat":
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > MAX_BODY_BYTES:
                    self._json(400, {"error": "invalid body"})
                    return
                try:
                    payload = json.loads(self.rfile.read(length).decode("utf-8", "replace"))
                except json.JSONDecodeError:
                    self._json(400, {"error": "invalid json"})
                    return
                text = payload.get("text") if isinstance(payload, dict) else ""
                if not isinstance(text, str) or not text.strip():
                    self._json(400, {"error": "消息不能为空"})
                    return
                text = text.strip()[:4000]
                # An explicit picker target wins over the text heuristics.
                requested = payload.get("target") if isinstance(payload, dict) else ""
                if isinstance(requested, str) and requested in CFG.chat_targets:
                    targets, body = [requested], text
                else:
                    targets, body = route_chat(text)
                channel = targets[0] if len(targets) == 1 else "all"
                CHAT.append(CFG.chat_peer, text, channel=channel)
                delivered = chat_send(body, targets)
                print(f"[web] chat sent to {[d['to'] for d in delivered]} channel={channel}", flush=True)
                self._json(200, {"ok": True, "delivered": delivered, "targets": targets, "channel": channel})
                return
            if self.path.split("?", 1)[0] != "/api/register":
                self._json(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY_BYTES:
                self._json(400, {"error": "invalid body"})
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8", "replace"))
            except json.JSONDecodeError:
                self._json(400, {"error": "invalid json"})
                return
            raw_name = payload.get("name") if isinstance(payload, dict) else ""
            name = slugify(str(raw_name or ""))
            if name:
                if not NAME_RE.match(name):
                    self._json(400, {"error": "名字只能是小写字母、数字和短横线，3–24 个字符"})
                    return
                if name in RESERVED:
                    self._json(400, {"error": f"“{name}” 是保留名，换一个"})
                    return
            if not self._rate_ok():
                self._json(429, {"error": "注册太频繁，请稍后再试"})
                return
            token = secrets.token_hex(32)
            if name:
                if not STORE.add(name, token):
                    self._json(409, {
                        "error": f"“{name}” 已被占用（多半是这台机器之前注册过）。换一个名字；"
                                 f"如果它就是本机，直接用它已有的 token，不用重新注册",
                    })
                    return
            else:
                # No name given: mint a short one. Nobody has to type anything.
                for _ in range(6):
                    candidate = "pc-" + secrets.token_hex(3)
                    if STORE.add(candidate, token):
                        name = candidate
                        break
                if not name:
                    self._json(409, {"error": "生成失败，请重试"})
                    return
            print(f"[web] registered peer={name}", flush=True)
            self._json(200, {
                "peer": name,
                "token": token,
                "prompt": install_prompt(name, token),
                "snippet": snippet(name, token),
            })
        except Exception as exc:  # noqa: BLE001
            print(f"[web] error {exc!r}", flush=True)
            self._json(500, {"error": "internal error"})

    def _serve_static(self, path: str) -> None:
        """Serve one file from WEB_DIST, refusing anything outside it."""
        relative = path.lstrip("/")
        target = (CFG.web_dist / relative).resolve()
        try:
            target.relative_to(CFG.web_dist)
        except ValueError:
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        self._serve_file(target, target.suffix.lower())

    def _serve_file(self, target: Path, suffix: str, filename: str | None = None) -> None:
        try:
            data = target.read_bytes()
        except OSError:
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        extra = {"Content-Disposition": f'attachment; filename="{filename}"'} if filename else None
        self._send(200, data, CONTENT_TYPES.get(suffix, "application/octet-stream"), extra)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass
    server = ThreadingHTTPServer(("127.0.0.1", CFG.port), Handler)
    server.daemon_threads = True
    port = server.server_address[1]
    threading.Thread(target=chat_poller, daemon=True).start()
    print(
        json.dumps(
            {
                "event": "listening",
                "port": port,
                "auth": bool(CFG.password),
                "peers_file": CFG.peers_file,
                "bundle": CFG.bundle_file,
                "web_dist": str(CFG.web_dist),
                "hub": CFG.hub_url,
                "chat_peer": CFG.chat_peer,
                "chat_targets": CFG.chat_targets,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
