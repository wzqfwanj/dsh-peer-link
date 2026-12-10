#!/usr/bin/env python3
"""Integration test for the public platform: web registration + dynamic peers + agent.

Starts four real processes and one fake model endpoint:

  hub.py      the relay
  web.py      landing page / download / registration
  agent.py    the platform agent (peer `platform`)
  fake LLM    an OpenAI-compatible /chat/completions stub

and checks the path a visitor takes: register → hub accepts the new token
without a restart → message the platform → get an answer back.

    python test/platform_test.py -v
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PYTHON = sys.executable
HUB = os.path.join(ROOT, "hub", "hub.py")
WEB = os.path.join(ROOT, "platform", "web.py")
AGENT = os.path.join(ROOT, "platform", "agent.py")

TOKEN_RE = re.compile(r"token: ([0-9a-f]{64})")


def start(args: list[str], env: dict[str, str], expect: str = "listening") -> tuple[subprocess.Popen, dict]:
    proc = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
        env={**os.environ, **env},
    )
    deadline = time.time() + 15
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if record.get("event") == expect:
            return proc, record
    stderr = proc.stderr.read() if proc.stderr else ""
    proc.kill()
    raise RuntimeError(f"process did not report {expect}: {stderr}")


def stop(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    for pipe in (proc.stdout, proc.stderr):
        if pipe is not None:
            pipe.close()


class FakeLlm(BaseHTTPRequestHandler):
    """Minimal OpenAI-compatible chat endpoint."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # noqa: D102 - silence
        return

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        user = ""
        for message in body.get("messages", []):
            if message.get("role") == "user":
                user = message.get("content", "")
        reply = {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "model": body.get("model", "deepseek-chat"),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": f"我是平台智能体，收到了：{user[-40:]}"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        data = json.dumps(reply).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class PlatformTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="platform-test-")
        self.peers_file = os.path.join(self.tmp, "peers.json")
        with open(self.peers_file, "w", encoding="utf-8") as handle:
            json.dump({"platform": {"token": "platform-token-" + "0" * 32}}, handle)
        self.bundle = os.path.join(self.tmp, "dsh-peer-link.zip")
        with open(self.bundle, "wb") as handle:
            handle.write(b"PK\x03\x04fake-bundle")

        self.hub, hub_info = start(
            [PYTHON, HUB, "--peers", self.peers_file, "--port", "0", "--ack-wait", "5"],
            {},
        )
        self.addCleanup(stop, self.hub)
        self.hub_url = f"http://127.0.0.1:{hub_info['port']}"

        self.web, web_info = start(
            [PYTHON, WEB],
            {
                "PLATFORM_PORT": "0",
                "PEERS_FILE": self.peers_file,
                "BUNDLE_FILE": self.bundle,
                "WEB_DIST": os.path.join(ROOT, "platform", "web", "dist"),
                "HUB_URL": "https://hub.example.test",
                "PLATFORM_PASSWORD": "",
            },
        )
        self.addCleanup(stop, self.web)
        self.web_url = f"http://127.0.0.1:{web_info['port']}"

        self.llm = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlm)
        self.llm.daemon_threads = True
        threading.Thread(target=self.llm.serve_forever, daemon=True).start()
        self.addCleanup(self.llm.server_close)
        self.addCleanup(self.llm.shutdown)

        self.agent, _ = start(
            [PYTHON, AGENT],
            {
                "PEERS_FILE": self.peers_file,
                "PLATFORM_HUB_URL": self.hub_url,
                "PLATFORM_PEER_ID": "platform",
                "DEEPSEEK_BASE_URL": f"http://127.0.0.1:{self.llm.server_address[1]}",
                "DEEPSEEK_API_KEY": "test-key",
                "DEEPSEEK_MODEL": "deepseek-chat",
                "AGENT_MAX_PER_PEER": "5",
            },
            expect="start",
        )
        self.addCleanup(stop, self.agent)

    # -- helpers ------------------------------------------------------
    def get(self, url: str, headers: dict | None = None, timeout: int = 20):
        request = urllib.request.Request(url, headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read(), dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def register(self, name: str | None = None):
        body = {} if name is None else {"name": name}
        data = json.dumps(body).encode()
        request = urllib.request.Request(self.web_url + "/api/register", data=data, method="POST")
        request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    def hub_call(self, path: str, token: str, payload: dict | None = None):
        data = json.dumps(payload).encode() if payload else None
        request = urllib.request.Request(self.hub_url + path, data=data, method="POST" if data else "GET")
        request.add_header("Authorization", f"Bearer {token}")
        if data:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=40) as response:
                return response.status, json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode())

    # -- tests --------------------------------------------------------
    def test_landing_page_and_download(self) -> None:
        status, body, _ = self.get(self.web_url + "/")
        self.assertEqual(status, 200)
        self.assertIn("<title>dsh-peer-link</title>".encode(), body)
        self.assertIn(b'<div id="app">', body)

        # The built bundle is what renders the page; it must name the repo.
        asset = re.search(rb'src="\./(assets/[^"]+\.js)"', body)
        self.assertIsNotNone(asset, "index.html must reference the built JS entry")
        status, script, _ = self.get(self.web_url + "/" + asset.group(1).decode())
        self.assertEqual(status, 200)
        self.assertIn(b"github.com/wzqfwanj/dsh-peer-link", script)

        status, body, headers = self.get(self.web_url + "/downloads/dsh-peer-link.zip")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "application/zip")
        self.assertTrue(body.startswith(b"PK"))

    def test_registration_creates_a_live_peer(self) -> None:
        status, payload = self.register("alice")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["peer"], "alice")
        token = payload["token"]
        self.assertRegex(token, r"^[0-9a-f]{64}$")
        self.assertIn("self: alice", payload["snippet"])
        self.assertIn("top: {}", payload["snippet"])

        # The page hands out a prompt, not a YAML blob: it must carry the repo,
        # the identity and the token, so the user's own DSH can install it.
        prompt = payload["prompt"]
        self.assertIn("https://github.com/wzqfwanj/dsh-peer-link", prompt)
        self.assertIn("self: alice", prompt)
        self.assertIn("hubUrl: https://hub.example.test", prompt)
        self.assertIn(payload["token"], prompt)
        self.assertIn("peer_status", prompt)

        # The hub must accept the brand-new token without a restart.
        status, health = self.hub_call("/healthz", token)
        self.assertEqual(status, 200)
        self.assertEqual(health["you"], "alice")

        # A duplicate name is refused; a reserved name is refused.
        status, _ = self.register("alice")
        self.assertEqual(status, 409)
        status, _ = self.register("platform")
        self.assertEqual(status, 400)

    def test_generate_without_a_name(self) -> None:
        """The page asks for nothing: one click mints a peer."""
        status, payload = self.register()
        self.assertEqual(status, 200, payload)
        self.assertRegex(payload["peer"], r"^pc-[0-9a-f]{6}$")
        self.assertIn(f"self: {payload['peer']}", payload["snippet"])

    def test_message_reaches_the_platform_agent_and_comes_back(self) -> None:
        status, payload = self.register("bob")
        self.assertEqual(status, 200)
        token = payload["token"]

        status, sent = self.hub_call(
            "/v1/send",
            token,
            {"id": "bob-test-0001", "from": "bob", "to": "platform", "thread": "t1", "hop": 1, "text": "你好，平台在吗"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(sent["delivery"], "delivered", sent)

        status, batch = self.hub_call("/v1/recv?cursor=0&timeout=3", token)
        self.assertEqual(status, 200)
        self.assertTrue(batch["messages"], "the platform agent must answer")
        reply = batch["messages"][0]
        self.assertEqual(reply["from"], "platform")
        self.assertEqual(reply["hop"], 2)
        self.assertIn("我是平台智能体", reply["text"])

    def test_basic_auth_protects_the_site(self) -> None:
        proc, info = start(
            [PYTHON, WEB],
            {
                "PLATFORM_PORT": "0",
                "PEERS_FILE": self.peers_file,
                "BUNDLE_FILE": self.bundle,
                "WEB_DIST": os.path.join(ROOT, "platform", "web", "dist"),
                "PLATFORM_PASSWORD": "s3cret",
                "PLATFORM_USER": "peer",
            },
        )
        self.addCleanup(stop, proc)
        url = f"http://127.0.0.1:{info['port']}/"
        status, body, headers = self.get(url)
        self.assertEqual(status, 401)
        self.assertIn("Basic", headers.get("WWW-Authenticate", ""))

        import base64

        credentials = base64.b64encode(b"peer:s3cret").decode()
        status, body, _ = self.get(url, {"Authorization": f"Basic {credentials}"})
        self.assertEqual(status, 200)

        bad = base64.b64encode(b"peer:wrong").decode()
        status, _, _ = self.get(url, {"Authorization": f"Basic {bad}"})
        self.assertEqual(status, 401)


if __name__ == "__main__":
    unittest.main(verbosity=2)
