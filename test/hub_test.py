#!/usr/bin/env python3
"""Protocol tests for hub/hub.py.

Runs the real relay as a subprocess on an ephemeral port and talks to it
over HTTP, so the tests cover the wire contract rather than internals.

    python test/hub_test.py -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HUB = os.path.join(os.path.dirname(HERE), "hub", "hub.py")
PYTHON = sys.executable


class HubProcess:
    """One relay subprocess plus the tiny HTTP client the tests need."""

    def __init__(self, peers_file: str | None = None, **flags: object):
        args = [PYTHON, HUB]
        if peers_file:
            args.extend(["--peers", peers_file])
        else:
            args.extend(["--peer", "home-pc=token-home", "--peer", "laptop=token-laptop"])
        for key, value in flags.items():
            args.extend([f"--{key.replace('_', '-')}", str(value)])
        self.proc = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        line = self.proc.stdout.readline()
        if not line:
            stderr = self.proc.stderr.read()
            raise RuntimeError(f"hub did not start: {stderr}")
        hello = json.loads(line)
        assert hello["event"] == "listening", hello
        self.port = hello["port"]
        self.base = f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        for pipe in (self.proc.stdout, self.proc.stderr):
            if pipe is not None:
                pipe.close()

    def raw(self, method: str, path: str, data: bytes, token: str | None = "token-home"):
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if token is not None:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def call(self, method: str, path: str, body: dict | None = None, token: str | None = "token-home"):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if token is not None:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))


def envelope(**overrides: object) -> dict:
    base = {
        "id": "msg-" + str(time.time_ns()),
        "from": "home-pc",
        "to": "laptop",
        "thread": "t1",
        "hop": 1,
        "text": "hello",
    }
    base.update(overrides)
    return base


class HubTestCase(unittest.TestCase):
    flags: dict = {}

    def setUp(self) -> None:
        self.hub = HubProcess(**self.flags)
        self.addCleanup(self.hub.close)

    def send(self, **overrides: object):
        # `from` is a Python keyword, so tests spell it `from_`.
        if "from_" in overrides:
            overrides["from"] = overrides.pop("from_")
        return self.hub.call("POST", "/v1/send", envelope(**overrides))

    def recv(self, cursor: int = 0, token: str = "token-laptop", timeout: float = 0.2):
        return self.hub.call("GET", f"/v1/recv?cursor={cursor}&timeout={timeout}", token=token)

    def ack(self, ids: list[str], status: str = "injected", session_id: str = "session-1"):
        return self.hub.call("POST", "/v1/ack", {"ids": ids, "status": status, "sessionId": session_id}, token="token-laptop")


class AuthTests(HubTestCase):
    flags = {"ack_wait": 0}
    def test_healthz_reports_peers(self) -> None:
        status, payload = self.hub.call("GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["you"], "home-pc")
        self.assertEqual(set(payload["peers"]), {"home-pc", "laptop"})

    def test_missing_token_is_rejected(self) -> None:
        status, payload = self.hub.call("GET", "/healthz", token=None)
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"], "unauthorized")

    def test_unknown_token_is_rejected(self) -> None:
        status, _ = self.hub.call("GET", "/healthz", token="nope")
        self.assertEqual(status, 401)

    def test_from_must_match_token_identity(self) -> None:
        """A peer holding its own token cannot speak as another peer."""
        status, payload = self.send(from_="laptop")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"], "from-mismatch")


class SendTests(HubTestCase):
    flags = {"ack_wait": 0}
    def test_send_then_recv_then_ack(self) -> None:
        msg = envelope()
        status, payload = self.send(text="ping from A")
        self.assertEqual(status, 200)
        self.assertEqual(payload["delivery"], "queued")

        status, received = self.recv()
        self.assertEqual(status, 200)
        self.assertEqual(len(received["messages"]), 1)
        got = received["messages"][0]
        self.assertEqual(got["text"], "ping from A")
        self.assertEqual(got["from"], "home-pc")
        self.assertEqual(got["hop"], 1)

        cursor = received["cursor"]
        status, acked = self.ack([got["id"]])
        self.assertEqual(status, 200)
        self.assertEqual(acked["acked"], 1)

        status, again = self.recv(cursor=cursor)
        self.assertEqual(again["messages"], [])

    def test_unacked_message_is_redelivered(self) -> None:
        """At-least-once: a receiver that dies before acking sees the message again."""
        self.send(text="redeliver me")
        _, first = self.recv(cursor=0)
        self.assertEqual(len(first["messages"]), 1)
        _, second = self.recv(cursor=0)
        self.assertEqual(len(second["messages"]), 1)
        self.assertEqual(second["messages"][0]["id"], first["messages"][0]["id"])

    def test_duplicate_id_is_not_queued_twice(self) -> None:
        msg = envelope(text="only once")
        _, first = self.send(**msg)
        self.assertEqual(first["delivery"], "queued")
        _, second = self.send(**msg)
        self.assertEqual(second["delivery"], "duplicate")

        _, received = self.recv()
        self.assertEqual(len(received["messages"]), 1)

    def test_unknown_peer_is_rejected(self) -> None:
        status, payload = self.send(to="ghost")
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"], "unknown-peer")

    def test_self_send_is_rejected(self) -> None:
        status, _ = self.send(to="home-pc")
        self.assertEqual(status, 400)

    def test_empty_text_is_rejected(self) -> None:
        status, _ = self.send(text="   ")
        self.assertEqual(status, 400)

    def test_bad_id_is_rejected(self) -> None:
        status, _ = self.send(id="x")
        self.assertEqual(status, 400)

    def test_hop_limit_is_enforced(self) -> None:
        status, payload = self.send(hop=7)
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "hop-limit")

    def test_hop_at_limit_is_accepted(self) -> None:
        status, _ = self.send(hop=6)
        self.assertEqual(status, 200)

    def test_invalid_thread_is_rejected(self) -> None:
        status, payload = self.send(thread="has space")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "bad-request")


class SizeTests(HubTestCase):
    flags = {"max_bytes": 32, "ack_wait": 0}

    def test_oversized_text_is_rejected(self) -> None:
        status, payload = self.send(text="x" * 33)
        self.assertEqual(status, 413)
        self.assertEqual(payload["error"], "too-large")

    def test_text_at_limit_is_accepted(self) -> None:
        status, _ = self.send(text="x" * 32)
        self.assertEqual(status, 200)


class RateTests(HubTestCase):
    flags = {"rate": 2, "rate_window": 60, "ack_wait": 0}

    def test_token_bucket_refuses_the_third_message(self) -> None:
        self.assertEqual(self.send()[0], 200)
        self.assertEqual(self.send()[0], 200)
        status, payload = self.send()
        self.assertEqual(status, 429)
        self.assertEqual(payload["error"], "rate-limited")


class AckWaitTests(HubTestCase):
    flags = {"ack_wait": 5}

    def test_send_reports_delivered_after_receiver_acks(self) -> None:
        result: dict = {}

        def sender() -> None:
            result["value"] = self.send(text="needs ack")

        worker = threading.Thread(target=sender)
        worker.start()

        deadline = time.time() + 3
        message = None
        while time.time() < deadline and message is None:
            _, received = self.recv(timeout=0.2)
            if received["messages"]:
                message = received["messages"][0]
        self.assertIsNotNone(message, "receiver never saw the message")
        self.ack([message["id"]], session_id="session-42")

        worker.join(timeout=6)
        self.assertFalse(worker.is_alive(), "sender did not return after ack")
        status, payload = result["value"]
        self.assertEqual(status, 200)
        self.assertEqual(payload["delivery"], "delivered")
        self.assertEqual(payload["sessionId"], "session-42")

    def test_send_reports_nack_after_failed_injection(self) -> None:
        result: dict = {}

        def sender() -> None:
            result["value"] = self.send(text="cannot inject")

        worker = threading.Thread(target=sender)
        worker.start()

        message = None
        deadline = time.time() + 3
        while time.time() < deadline and message is None:
            _, received = self.recv(timeout=0.2)
            if received["messages"]:
                message = received["messages"][0]
        self.assertIsNotNone(message)
        self.ack([message["id"]], status="failed")
        worker.join(timeout=6)

        _, payload = result["value"]
        self.assertEqual(payload["delivery"], "nack")

    def test_send_falls_back_to_queued_without_ack(self) -> None:
        status, payload = self.send(text="nobody home")
        self.assertEqual(status, 200)
        self.assertEqual(payload["delivery"], "queued")


class LongPollTests(HubTestCase):
    # ack_wait 0 keeps the sender non-blocking; this class measures the poller.
    flags = {"ack_wait": 0}

    def test_long_poll_wakes_up_when_a_message_arrives(self) -> None:
        received: dict = {}

        def waiter() -> None:
            received["value"] = self.recv(timeout=5)
            received["at"] = time.time()

        worker = threading.Thread(target=waiter)
        started = time.time()
        worker.start()
        time.sleep(0.4)
        self.send(text="wake up")
        worker.join(timeout=6)

        self.assertFalse(worker.is_alive())
        status, payload = received["value"]
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["messages"]), 1)
        elapsed = received["at"] - started
        self.assertLess(elapsed, 3.0, f"long poll waited {elapsed:.2f}s instead of waking")

    def test_long_poll_returns_empty_on_timeout(self) -> None:
        started = time.time()
        status, payload = self.recv(timeout=0.3)
        elapsed = time.time() - started
        self.assertEqual(status, 200)
        self.assertEqual(payload["messages"], [])
        self.assertGreaterEqual(elapsed, 0.25)


class RobustnessTests(HubTestCase):
    flags = {"ack_wait": 0, "max_poll": 2}

    def test_unknown_route_is_404(self) -> None:
        status, payload = self.hub.call("GET", "/v1/nope")
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"], "not-found")

    def test_malformed_json_is_rejected(self) -> None:
        status, payload = self.hub.raw("POST", "/v1/send", b"{not json")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "bad-request")

    def test_non_object_body_is_rejected(self) -> None:
        status, payload = self.hub.raw("POST", "/v1/send", b"[1,2,3]")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "bad-request")

    def test_empty_ack_ids_are_rejected(self) -> None:
        status, payload = self.hub.call("POST", "/v1/ack", {"ids": []})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "bad-request")

    def test_ack_of_unknown_id_is_reported(self) -> None:
        status, payload = self.hub.call("POST", "/v1/ack", {"ids": ["nope-123456"], "status": "injected"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["unknown"], 1)
        self.assertEqual(payload["acked"], 0)

    def test_non_numeric_cursor_is_rejected(self) -> None:
        status, payload = self.hub.call("GET", "/v1/recv?cursor=abc&timeout=0")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "bad-request")

    def test_healthz_exposes_queue_depth_and_instance(self) -> None:
        self.send(text="queued for laptop")
        status, payload = self.hub.call("GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(payload["peers"]["laptop"]["queued"], 1)
        self.assertIsInstance(payload["instance"], str)
        self.assertGreaterEqual(len(payload["instance"]), 8)

    def test_long_poll_timeout_is_clamped(self) -> None:
        """A client asking for an hour must not pin a hub thread for an hour."""
        started = time.time()
        status, payload = self.hub.call("GET", "/v1/recv?cursor=0&timeout=3600", token="token-laptop")
        elapsed = time.time() - started
        self.assertEqual(status, 200)
        self.assertEqual(payload["messages"], [])
        self.assertLess(elapsed, 5, f"hub ignored --max-poll (waited {elapsed:.1f}s)")


class QueueLimitTests(HubTestCase):
    flags = {"ack_wait": 0, "max_queue": 2}

    def test_queue_full_drops_the_oldest(self) -> None:
        for index in range(3):
            status, _ = self.send(text=f"m{index}")
            self.assertEqual(status, 200)
        status, received = self.recv()
        self.assertEqual(status, 200)
        self.assertEqual([message["text"] for message in received["messages"]], ["m1", "m2"])


class TtlTests(HubTestCase):
    # 0.0003 h ≈ 1.08 s
    flags = {"ack_wait": 0, "ttl_hours": 0.0003}

    def test_expired_messages_are_dropped(self) -> None:
        self.send(text="stale")
        time.sleep(1.3)
        status, received = self.recv()
        self.assertEqual(status, 200)
        self.assertEqual(received["messages"], [])


class PollLimitTests(HubTestCase):
    flags = {"ack_wait": 0, "max_polls": 1}

    def test_concurrent_polls_are_capped(self) -> None:
        """A leaked poll must not pin unbounded hub threads."""
        first: dict = {}

        def hold() -> None:
            first["value"] = self.recv(cursor=0, timeout=2)

        worker = threading.Thread(target=hold)
        worker.start()
        time.sleep(0.4)
        status, payload = self.recv(cursor=0, timeout=0.1)
        self.assertEqual(status, 429)
        self.assertEqual(payload["error"], "too-many-polls")
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(first["value"][0], 200)


class PeersFileTests(unittest.TestCase):
    def test_peers_file_accepts_bare_and_object_tokens(self) -> None:
        """The deployment shape: a JSON file, tokens as strings or {token}."""
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        try:
            json.dump({"home-pc": {"token": "file-token-a"}, "laptop": "file-token-b"}, handle)
            handle.close()
            hub = HubProcess(peers_file=handle.name, ack_wait=0)
            self.addCleanup(hub.close)

            status, payload = hub.call("GET", "/healthz", token="file-token-a")
            self.assertEqual(status, 200)
            self.assertEqual(payload["you"], "home-pc")

            status, _ = hub.call("POST", "/v1/send", envelope(), token="file-token-b")
            self.assertEqual(status, 403, "the file token still decides identity")

            status, sent = hub.call("POST", "/v1/send", envelope(), token="file-token-a")
            self.assertEqual(status, 200)
            self.assertEqual(sent["delivery"], "queued")
        finally:
            os.unlink(handle.name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
