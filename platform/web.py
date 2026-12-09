#!/usr/bin/env python3
"""peer-link platform web app: landing page, plugin download, peer registration.

Standard library only, like the hub. Runs behind Caddy on its own loopback port;
the relay API (`/v1/*`) is routed to `hub.py` instead, so this process never
sees messages.

The whole site sits behind HTTP Basic auth (the deployment constraint): the
download and the registration form are for people the operator gave the
password to. Registration writes a fresh peer id + token into the hub's peers
file; `hub.py` reloads that file on its next request, so no restart is needed.

Environment
-----------
PLATFORM_PORT      listen port (default 8766)
PLATFORM_USER      basic-auth user (default "peer")
PLATFORM_PASSWORD  basic-auth password; empty disables auth (local development)
PEERS_FILE         hub peers file (default /etc/dsh-peer-hub/peers.json)
BUNDLE_FILE        plugin zip to serve (default /opt/dsh-peer-platform/dsh-peer-link.zip)
HUB_URL            public hub URL used in the generated snippets (default https://hub.wkeeli.cn)
"""

from __future__ import annotations

import base64
import hmac
import html
import json
import os
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs

VERSION = "0.1.0"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,23}$")
RESERVED = {"platform", "top", "hub", "admin", "system", "peer", "api"}
REGISTER_LIMIT_PER_IP = 10
REGISTER_WINDOW_SECONDS = 3600


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


class Config:
    def __init__(self) -> None:
        self.port = int(env("PLATFORM_PORT", "8766"))
        self.user = env("PLATFORM_USER", "peer")
        self.password = env("PLATFORM_PASSWORD")
        self.peers_file = env("PEERS_FILE", "/etc/dsh-peer-hub/peers.json")
        self.bundle_file = env("BUNDLE_FILE", "/opt/dsh-peer-platform/dsh-peer-link.zip")
        self.hub_url = env("HUB_URL", "https://hub.wkeeli.cn").rstrip("/")
        self.lock = threading.Lock()
        self.register_hits: dict[str, list[float]] = {}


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


PAGE_STYLE = """
:root { color-scheme: light dark; --fg:#1a1a1a; --muted:#5b6472; --line:#d8dee9; --bg:#fff; --accent:#2f6fed; --panel:#f6f8fb; }
@media (prefers-color-scheme: dark) { :root { --fg:#e8eaed; --muted:#9aa4b2; --line:#2c333d; --bg:#12161c; --accent:#6ea0ff; --panel:#1a2029; } }
* { box-sizing: border-box; }
body { margin:0; font: 15px/1.65 -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif; color:var(--fg); background:var(--bg); }
main { max-width: 760px; margin: 0 auto; padding: 40px 20px 80px; }
h1 { font-size: 26px; margin: 0 0 6px; }
h2 { font-size: 17px; margin: 32px 0 10px; }
p, li { color: var(--fg); }
.muted { color: var(--muted); }
code, pre { font-family: ui-monospace, Consolas, monospace; font-size: 13px; }
pre { background: var(--panel); border:1px solid var(--line); border-radius:8px; padding:14px; overflow-x:auto; }
a.btn, button { display:inline-block; background:var(--accent); color:#fff; border:0; border-radius:8px; padding:10px 18px; font-size:15px; text-decoration:none; cursor:pointer; }
form { display:flex; gap:10px; flex-wrap:wrap; margin:14px 0; }
input[type=text] { flex:1 1 220px; padding:10px 12px; border:1px solid var(--line); border-radius:8px; background:var(--bg); color:var(--fg); font-size:15px; }
.card { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:16px 18px; }
.token { word-break: break-all; }
ol { padding-left: 22px; }
footer { margin-top:48px; color:var(--muted); font-size:13px; }
""".strip()


def page(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title><style>{PAGE_STYLE}</style></head>
<body><main>{body}</main></body></html>"""


def landing() -> str:
    return page("DSH 对等通信", f"""
<h1>DSH 对等通信</h1>
<p class="muted">两台装好 DeepSeek Harness 的电脑，装上同一个插件，就能平等地互相发消息；平台自己也是一个可以对话的智能体。</p>

<h2>怎么用</h2>
<ol>
  <li>下载插件，装进 DSH 的 profile：<br><a class="btn" href="/downloads/dsh-peer-link.zip">下载 dsh-peer-link.zip</a></li>
  <li>在下面注册一个名字，拿到 <code>peer id</code> 和 token（只显示这一次）。</li>
  <li>把生成的配置粘进 <code>cordis.patch.yml</code>，重启或用 Plugins 页启用。</li>
</ol>

<h2>注册</h2>
<div class="card">
  <form method="post" action="/register">
    <input type="text" name="name" maxlength="24" placeholder="给这台电脑起个名字，例如 home-pc" required>
    <button type="submit">注册</button>
  </form>
  <p class="muted">名字只能是小写字母、数字和短横线，3–24 个字符。注册后立刻生效，不需要重启中继。</p>
</div>

<h2>两台机器怎么互通</h2>
<p>每台机器注册自己的名字，装同一个插件，然后把对方的名字填进 <code>peers</code>。谁能给谁发消息由各自的 <code>peers</code> 决定：名单里没有的机器发不进来。</p>

<h2>平台智能体</h2>
<p>配置里保留 <code>top: {{}}</code>，这台机器就能和平台对话——它的 peer id 是 <code>top</code>，是一个没有工具的对话智能体，只负责回答和转达，不会在你的机器上执行任何操作。</p>

<h2>边界</h2>
<ul>
  <li>消息在服务器上是明文（TLS 在服务器终止），中继能看到内容。</li>
  <li>收到的 <code>[peer:…]</code> 消息来自另一台机器，不是本机用户的授权。</li>
  <li>平台智能体有每日条数上限；对端频繁发消息会被限流。</li>
</ul>
<footer>peer-link {VERSION} · 中继与平台均为单文件 Python，无第三方依赖。</footer>
""")


def registered(name: str, token: str) -> str:
    block = html.escape(snippet(name, token))
    return page("注册成功", f"""
<h1>注册成功</h1>
<p>你的 peer id 是 <code>{html.escape(name)}</code>。下面是 token 和可以直接粘贴的配置——<strong>token 只显示这一次</strong>，丢了只能重新注册一个名字。</p>

<h2>配置</h2>
<pre>{block}</pre>

<h2>接下来</h2>
<ol>
  <li>插件下载：<a href="/downloads/dsh-peer-link.zip">dsh-peer-link.zip</a>，装进 DSH 的 profile。</li>
  <li>把上面这段加进 profile 的 <code>cordis.patch.yml</code>（<code>- insert:</code> 列表里），保存后插件会重新加载。</li>
  <li>另一台机器重复注册和安装，把对方的名字加进彼此的 <code>peers</code>。</li>
  <li>在会话里让 agent 调 <code>peer_send</code>，或直接和 <code>platform</code> 对话。</li>
</ol>

<h2>注意</h2>
<ul>
  <li>这个 token 等于这台机器的入口凭据，泄露了要立刻来换一个新名字。</li>
  <li>不要把它提交到公开仓库。</li>
</ul>
<p><a class="btn" href="/">回到首页</a></p>
""")


def error_page(message: str, status: int) -> tuple[int, str]:
    return status, page("出错了", f"<h1>出错了</h1><p>{html.escape(message)}</p><p><a href=\"/\">返回首页</a></p>")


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

    def _html(self, status: int, markup: str) -> None:
        self._send(status, markup.encode("utf-8"), "text/html; charset=utf-8")

    def _require_auth(self) -> bool:
        if self._authorized():
            return True
        self._send(
            401,
            page("需要密码", "<h1>需要密码</h1><p>这个站点需要访问密码。</p>").encode("utf-8"),
            "text/html; charset=utf-8",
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
            if path in ("/", "/index.html"):
                self._html(200, landing())
                return
            if path == "/downloads/dsh-peer-link.zip":
                self._serve_bundle()
                return
            self._html(404, page("没有这个页面", "<h1>没有这个页面</h1><p><a href=\"/\">回首页</a></p>"))
        except Exception as exc:  # noqa: BLE001 - a page error must not kill the server
            print(f"[web] error {exc!r}", flush=True)
            self._html(500, page("服务器错误", "<h1>服务器错误</h1>"))

    def do_POST(self) -> None:  # noqa: N802
        try:
            if not self._require_auth():
                return
            if self.path.split("?", 1)[0] != "/register":
                self._html(404, page("没有这个页面", "<h1>没有这个页面</h1>"))
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 4096:
                self._html(400, page("请求无效", "<h1>请求无效</h1>"))
                return
            form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
            raw_name = (form.get("name") or [""])[0]
            name = slugify(raw_name)
            if not NAME_RE.match(name):
                status, markup = error_page("名字只能是小写字母、数字和短横线，3–24 个字符。", 400)
                self._html(status, markup)
                return
            if name in RESERVED:
                status, markup = error_page(f"“{name}” 是保留名，换一个。", 400)
                self._html(status, markup)
                return
            if not self._rate_ok():
                status, markup = error_page("注册太频繁，请稍后再试。", 429)
                self._html(status, markup)
                return
            token = secrets.token_hex(32)
            if not STORE.add(name, token):
                status, markup = error_page(f"“{name}” 已经被占用了，换一个名字。", 409)
                self._html(status, markup)
                return
            print(f"[web] registered peer={name}", flush=True)
            self._html(201, registered(name, token))
        except Exception as exc:  # noqa: BLE001
            print(f"[web] error {exc!r}", flush=True)
            self._html(500, page("服务器错误", "<h1>服务器错误</h1>"))

    def _serve_bundle(self) -> None:
        try:
            with open(CFG.bundle_file, "rb") as handle:
                data = handle.read()
        except OSError:
            self._html(404, page("还没有打包", "<h1>插件包还没生成</h1><p>稍后再试。</p>"))
            return
        self._send(
            200,
            data,
            "application/zip",
            {"Content-Disposition": 'attachment; filename="dsh-peer-link.zip"'},
        )


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass
    server = ThreadingHTTPServer(("127.0.0.1", CFG.port), Handler)
    server.daemon_threads = True
    port = server.server_address[1]
    print(
        json.dumps(
            {
                "event": "listening",
                "port": port,
                "auth": bool(CFG.password),
                "peers_file": CFG.peers_file,
                "bundle": CFG.bundle_file,
                "hub": CFG.hub_url,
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
