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
import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import struct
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
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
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
        # Chat images: bytes on local disk plus HMAC-signed read URLs so a peer's
        # DSH can fetch them without the SSO cookie.
        self.image_dir = Path(env("IMAGE_DIR", "/opt/dsh-peer-platform/data/images")).resolve()
        self.image_secret = env("IMAGE_SIGN_SECRET")
        try:
            self.image_ttl = max(60, int(env("IMAGE_TTL_SECONDS", "604800") or "604800"))
        except ValueError:
            self.image_ttl = 604800
        # Server-side TTS for inbound peer messages (Qwen-Omni-Realtime).
        self.dashscope_key = env("DASHSCOPE_API_KEY")
        self.dashscope_workspace = env("DASHSCOPE_WORKSPACE_ID")
        self.tts_model = env("TTS_MODEL", "qwen3.5-omni-plus-realtime")
        self.tts_voice = env("TTS_VOICE", "Tina")
        try:
            self.tts_max_chars = max(20, int(env("TTS_MAX_CHARS", "600") or "600"))
        except ValueError:
            self.tts_max_chars = 600
        try:
            self.tts_fallback_chars = max(20, int(env("TTS_FALLBACK_CHARS", "120") or "120"))
        except ValueError:
            self.tts_fallback_chars = 120
        try:
            self.tts_timeout = max(5, int(env("TTS_TIMEOUT_SECONDS", "45") or "45"))
        except ValueError:
            self.tts_timeout = 45
        self.audio_dir = Path(env("AUDIO_DIR", "/opt/dsh-peer-platform/data/audio")).resolve()
        self.audio_secret = env("AUDIO_SIGN_SECRET")
        try:
            self.audio_ttl = max(60, int(env("AUDIO_TTL_SECONDS", "604800") or "604800"))
        except ValueError:
            self.audio_ttl = 604800
        # Server-side ASR fallback for the voice input: Qwen3-ASR-Flash over the
        # DashScope HTTP API (reuses the same key/workspace as TTS). Audio is kept
        # in memory only and is never written to disk.
        self.asr_model = env("ASR_MODEL", "qwen3-asr-flash")
        try:
            self.asr_timeout = max(5, int(env("ASR_TIMEOUT_SECONDS", "30") or "30"))
        except ValueError:
            self.asr_timeout = 30
        try:
            self.asr_max_bytes = max(128 * 1024, int(env("ASR_MAX_BYTES", "2097152") or "2097152"))
        except ValueError:
            self.asr_max_bytes = 2 * 1024 * 1024
        # Cost switch: server-side auto TTS is OFF unless TTS_ENABLED=1. History
        # audio and /api/voice keep working either way; nothing is synthesized.
        self.tts_switch = env("TTS_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")

    @property
    def tts_available(self) -> bool:
        """DashScope credentials + audio signing key are configured."""
        return bool(self.dashscope_key and self.dashscope_workspace and self.audio_secret)

    @property
    def tts_enabled(self) -> bool:
        """Synthesis is allowed: configured AND explicitly switched on."""
        return self.tts_available and self.tts_switch

    @property
    def asr_enabled(self) -> bool:
        return bool(self.dashscope_key and self.dashscope_workspace)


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
        "帮我在这台电脑上安装并配置 dsh-peer-link 插件（DSH 对等通信插件），装好后告诉我连接是否成功。\n"
        "\n"
        "1. 获取插件：git clone https://github.com/wzqfwanj/dsh-peer-link 到稳定目录"
        "（例如 ~/.dsh/plugins/dsh-peer-link-src）。仓库里的插件 bundle 是其中的 dsh-peer-link/ 子目录；"
        "也可以直接用仓库内 platform/dist/dsh-peer-link.zip 解压出同名目录。\n"
        "2. 安装进当前 profile：用 plugin_manager 的 install_bundle 指向该 bundle 目录"
        "（等价命令：dsh plugin --profile <profile> add <clone>/dsh-peer-link）。\n"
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
SPEAK_MARK_RE = re.compile(r"\[\[speak:(.*?)\]\]", re.S)
IMAGE_MARK_RE = re.compile(r"\[\[image:(https?://[^\s\]]+?)\]\]")

IMAGE_MAX_BYTES = 5 * 1024 * 1024
IMAGE_MEDIA_EXT = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
}
IMAGE_NAME_RE = re.compile(r"^[0-9a-f]{32}\.(png|jpg|gif|webp)$")


def voice_url_of(text: str) -> str | None:
    """The trailing voice marker's URL, kept alongside the raw text."""
    match = VOICE_MARK_RE.search(text)
    return match.group(1) if match else None


def image_url_of(text: str) -> str | None:
    """The first image marker's URL, kept alongside the raw text."""
    match = IMAGE_MARK_RE.search(text)
    return match.group(1) if match else None


def image_media_type(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _png_size(data: bytes) -> tuple[int, int]:
    if len(data) >= 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    return 0, 0


def _gif_size(data: bytes) -> tuple[int, int]:
    if len(data) >= 10:
        return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
    return 0, 0


def _jpeg_size(data: bytes) -> tuple[int, int]:
    index = 2
    while index + 9 < len(data):
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        length = int.from_bytes(data[index + 2:index + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            height = int.from_bytes(data[index + 5:index + 7], "big")
            width = int.from_bytes(data[index + 7:index + 9], "big")
            return width, height
        if length < 2:
            break
        index += 2 + length
    return 0, 0


def _webp_size(data: bytes) -> tuple[int, int]:
    if len(data) >= 30 and data[12:16] == b"VP8X":
        return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
    return 0, 0


def image_dimensions(data: bytes, media: str) -> tuple[int, int]:
    if media == "image/png":
        return _png_size(data)
    if media == "image/gif":
        return _gif_size(data)
    if media == "image/jpeg":
        return _jpeg_size(data)
    if media == "image/webp":
        return _webp_size(data)
    return 0, 0


def _strip_jpeg(data: bytes) -> bytes:
    if not data.startswith(b"\xff\xd8"):
        return data
    out = bytearray(b"\xff\xd8")
    index = 2
    while index + 4 <= len(data):
        if data[index] != 0xFF:
            break
        marker = data[index + 1]
        if marker == 0xDA:  # start of scan: the compressed payload is copied verbatim
            out += data[index:]
            return bytes(out)
        length = int.from_bytes(data[index + 2:index + 4], "big")
        if length < 2 or index + 2 + length > len(data):
            break
        if marker not in (0xE1, 0xED):  # drop APP1 (EXIF/XMP) and APP13 (IPTC)
            out += data[index:index + 2 + length]
        index += 2 + length
    return bytes(out)


def _strip_png(data: bytes) -> bytes:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data
    out = bytearray(data[:8])
    index = 8
    while index + 8 <= len(data):
        length = int.from_bytes(data[index:index + 4], "big")
        ctype = data[index + 4:index + 8]
        chunk = data[index:index + 12 + length]
        if ctype not in (b"eXIf", b"tEXt", b"iTXt", b"zTXt"):
            out += chunk
        if ctype == b"IEND":
            break
        index += 12 + length
    return bytes(out)


def _strip_webp(data: bytes) -> bytes:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return data
    out = bytearray(b"RIFF\x00\x00\x00\x00WEBP")
    index = 12
    while index + 8 <= len(data):
        fourcc = data[index:index + 4]
        size = int.from_bytes(data[index + 4:index + 8], "little")
        padded = index + 8 + size + (size & 1)
        chunk = data[index:padded]
        if fourcc not in (b"EXIF", b"XMP "):
            out += chunk
        index = padded
    out[4:8] = (len(out) - 8).to_bytes(4, "little")
    return bytes(out)


def strip_image_metadata(data: bytes, media: str) -> bytes:
    try:
        if media == "image/jpeg":
            return _strip_jpeg(data)
        if media == "image/png":
            return _strip_png(data)
        if media == "image/webp":
            return _strip_webp(data)
    except (IndexError, ValueError):
        return data
    return data


def parse_multipart_file(body: bytes, content_type: str) -> bytes | None:
    match = re.search(r'boundary="?([^";]+)"?', content_type or "")
    if not match:
        return None
    boundary = b"--" + match.group(1).encode("latin-1")
    for part in body.split(boundary):
        if b"\r\n\r\n" not in part:
            continue
        head, payload = part.split(b"\r\n\r\n", 1)
        if b"filename=" not in head.lower():
            continue
        return payload
    return None


def image_signature(name: str, exp: int) -> str:
    if not CFG.image_secret:
        return ""
    return hmac.new(CFG.image_secret.encode("utf-8"), f"{name}.{exp}".encode("utf-8"), hashlib.sha256).hexdigest()


AUDIO_NAME_RE = re.compile(r"^\d+\.wav$")


def audio_signature(name: str, exp: int) -> str:
    if not CFG.audio_secret:
        return ""
    return hmac.new(CFG.audio_secret.encode("utf-8"), f"{name}.{exp}".encode("utf-8"), hashlib.sha256).hexdigest()


def pcm_to_wav(pcm: bytes, rate: int = 24000) -> bytes:
    """Wrap 24 kHz mono 16-bit PCM into a WAV container."""
    return (
        struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            36 + len(pcm),
            b"WAVE",
            b"fmt ",
            16,
            1,
            1,
            rate,
            rate * 2,
            2,
            16,
            b"data",
            len(pcm),
        )
        + pcm
    )


def _strip_marks(text: str) -> str:
    """Remove every marker and collapse whitespace."""
    cleaned = IMAGE_MARK_RE.sub(" ", text)
    cleaned = VOICE_MARK_RE.sub(" ", cleaned)
    cleaned = SPEAK_MARK_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\[\[[^\]]*\]\]", " ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def speech_text(text: str) -> tuple[str, str]:
    """Pick what to read aloud and clamp it.

    Short messages read their visible body verbatim, even when a `[[speak:...]]`
    marker is present: for a one-liner the spoken and visible text should match.
    Only when the body is longer than `TTS_FALLBACK_CHARS` does a `[[speak:...]]`
    marker take over (that is the whole point of the marker: a short summary for
    a long message). Long messages without the marker are truncated to
    `TTS_FALLBACK_CHARS` so the voice does not take seconds on every reply.
    """
    body = _strip_marks(text)
    match = SPEAK_MARK_RE.search(text)
    if match and len(body) > CFG.tts_fallback_chars:
        spoken = _strip_marks(match.group(1))[: CFG.tts_max_chars]
        if spoken:
            return spoken, "speak"
    return body[: CFG.tts_fallback_chars], "body"


async def synthesize_pcm(text: str) -> bytes:
    """One short Qwen-Omni-Realtime turn, returning raw PCM bytes."""
    import websockets  # imported lazily so a missing dep only disables TTS

    url = (
        f"wss://{CFG.dashscope_workspace}.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime"
        f"?model={CFG.tts_model}"
    )
    session = {
        "modalities": ["text", "audio"],
        "voice": CFG.tts_voice,
        "audio": {"output": {"format": {"type": "pcm", "sample_rate": 24000}}},
        "instructions": "你是一个纯朗读器，只把用户给到的文字原样朗读出来，不要增加、删减或改写任何内容。",
        "turn_detection": None,
    }
    pcm = bytearray()
    deadline = time.time() + CFG.tts_timeout
    async with websockets.connect(
        url,
        additional_headers={"Authorization": f"Bearer {CFG.dashscope_key}"},
        max_size=None,
        open_timeout=10,
    ) as socket:
        while time.time() < deadline:
            remaining = max(1.0, min(10.0, deadline - time.time()))
            raw = await asyncio.wait_for(socket.recv(), timeout=remaining)
            event = json.loads(raw)
            kind = event.get("type")
            if kind == "session.created":
                await socket.send(json.dumps({"type": "session.update", "session": session}))
            elif kind == "session.updated":
                await socket.send(
                    json.dumps(
                        {
                            "type": "conversation.item.create",
                            "item": {
                                "type": "message",
                                "role": "user",
                                "content": [{"type": "input_text", "text": text}],
                            },
                        }
                    )
                )
                await socket.send(json.dumps({"type": "response.create"}))
            elif kind == "response.audio.delta":
                pcm += base64.b64decode(event.get("delta", ""))
            elif kind == "response.done":
                break
            elif kind == "error":
                raise RuntimeError(f"realtime error: {json.dumps(event, ensure_ascii=False)[:300]}")
    return bytes(pcm)


def tts_worker(message_id: int) -> None:
    """Synthesize one stored peer message and attach the signed WAV to it."""
    if not CFG.tts_enabled:
        # Cost switch is off: skip before touching DashScope (no request, no fee).
        print(f"[tts] disabled id={message_id}", flush=True)
        return
    started = time.time()
    try:
        message = CHAT.get(message_id)
        if not message:
            return
        raw_text = str(message.get("text") or "")
        if voice_url_of(raw_text):
            return  # an explicit [[voice:URL]] marker wins; nothing to synthesize
        text, source = speech_text(raw_text)
        if not text:
            return
        pcm = asyncio.run(synthesize_pcm(text))
        if not pcm:
            print(f"[tts] id={message_id} produced no audio", flush=True)
            return
        wav = pcm_to_wav(pcm)
        name = f"{message_id}.wav"
        CFG.audio_dir.mkdir(parents=True, exist_ok=True)
        (CFG.audio_dir / name).write_bytes(wav)
        exp = int(time.time()) + CFG.audio_ttl
        url = f"/api/voice/{name}?exp={exp}&sig={audio_signature(name, exp)}"
        CHAT.set_audio_url(message_id, url)
        print(
            f"[tts] id={message_id} ok {len(wav)} bytes in {time.time() - started:.2f}s"
            f" source={source} spoken={len(text)}",
            flush=True,
        )
    except Exception as exc:  # noqa: BLE001 - TTS must never break the chat
        print(f"[tts] id={message_id} failed after {time.time() - started:.2f}s: {exc!r}", flush=True)


ASR_MAX_SECONDS = 60


def asr_endpoint() -> str:
    return (
        f"https://{CFG.dashscope_workspace}.cn-beijing.maas.aliyuncs.com"
        "/compatible-mode/v1/chat/completions"
    )


def transcribe_wav(wav_bytes: bytes) -> tuple[str, float]:
    """Send one WAV (<= ASR_MAX_BYTES) to Qwen3-ASR-Flash and return its text.

    The audio exists only in this process: it is base64-inlined into the request
    and dropped afterwards, nothing is written to disk.
    """
    if not CFG.asr_enabled:
        raise RuntimeError("asr-not-configured")
    if not wav_bytes or len(wav_bytes) > CFG.asr_max_bytes:
        raise ValueError("audio-too-large")
    started = time.time()
    audio_uri = "data:audio/wav;base64," + base64.b64encode(wav_bytes).decode("ascii")
    body = json.dumps(
        {
            "model": CFG.asr_model,
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "input_audio", "input_audio": {"data": audio_uri}}],
                }
            ],
            "asr_options": {"language": "zh", "enable_itn": False},
            "stream": False,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        asr_endpoint(),
        data=body,
        headers={
            "Authorization": f"Bearer {CFG.dashscope_key}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=CFG.asr_timeout) as response:
        payload = json.loads(response.read().decode("utf-8", "replace"))
    text = ""
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if choices:
        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            text = "".join(
                str(part.get("text") or "") for part in content if isinstance(part, dict)
            ).strip()
    return text, time.time() - started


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
        self.hub_seen: set[str] = set()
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
                "audio_updated_at REAL,"
                "image_url TEXT,"
                "hub_id TEXT,"
                "channel TEXT NOT NULL DEFAULT 'all')"
            )
            self.db.commit()
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(messages)")}
            if "hub_id" not in columns:
                self.db.execute("ALTER TABLE messages ADD COLUMN hub_id TEXT")
                self.db.commit()
            # Idempotency: hub deliveries are at-least-once while unacked, so the
            # same hub id must never become a second row.
            self.db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_hub_id ON messages(hub_id)"
                " WHERE hub_id IS NOT NULL"
            )
            self.db.commit()
            if "audio_updated_at" not in columns:
                self.db.execute("ALTER TABLE messages ADD COLUMN audio_updated_at REAL")
                self.db.commit()
            if "image_url" not in columns:
                self.db.execute("ALTER TABLE messages ADD COLUMN image_url TEXT")
                self.db.commit()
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

    def _append_memory(
        self, sender: str, text: str, at: float, channel: str, hub_id: str | None = None
    ) -> dict[str, Any] | None:
        if hub_id and hub_id in self.hub_seen:
            return None
        if hub_id:
            self.hub_seen.add(hub_id)
            if len(self.hub_seen) > 2000:
                self.hub_seen.clear()
        self.index += 1
        record = {
            "id": self.index,
            "from": sender,
            "text": text,
            "at": at,
            "audioUrl": voice_url_of(text),
            "imageUrl": image_url_of(text),
            "channel": channel,
        }
        self.messages.append(record)
        if len(self.messages) > self.keep:
            self.messages = self.messages[-self.keep:]
        return record

    def append(
        self,
        sender: str,
        text: str,
        at: float | None = None,
        channel: str = "all",
        hub_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Append one message; returns None when this hub id was already stored."""
        moment = float(at or time.time())
        with self.lock:
            if self.db is None:
                return self._append_memory(sender, text, moment, channel, hub_id)
            try:
                cursor = self.db.execute(
                    "INSERT INTO messages(sender, text, at, audio_url, image_url, hub_id, channel)"
                    " VALUES(?,?,?,?,?,?,?)",
                    (sender, text, moment, voice_url_of(text), image_url_of(text), hub_id, channel),
                )
                self.index = int(cursor.lastrowid or self.index)
                self.db.execute("DELETE FROM messages WHERE id <= ?", (self.index - self.keep,))
                self.db.commit()
            except sqlite3.IntegrityError:
                self.db.rollback()
                return None
            except sqlite3.Error as exc:
                print(f"[web] chat write failed: {exc!r}", flush=True)
                return self._append_memory(sender, text, moment, channel, hub_id)
            return {
                "id": self.index,
                "from": sender,
                "text": text,
                "at": moment,
                "audioUrl": voice_url_of(text),
                "imageUrl": image_url_of(text),
                "channel": channel,
            }

    def prune_missing_media(self, audio_dir: Path, image_dir: Path) -> dict[str, int]:
        """Clear signed media URLs whose local file disappeared (cleanup/restore).

        A dangling `/api/voice/<id>.wav` or `/api/images/<name>` would make the
        browser fail that media forever, so drop the reference instead.
        """
        cleared = {"audio": 0, "image": 0}
        with self.lock:
            if self.db is None:
                return cleared
            try:
                rows = self.db.execute(
                    "SELECT id, audio_url, image_url FROM messages"
                    " WHERE audio_url LIKE '%/api/voice/%' OR image_url LIKE '%/api/images/%'"
                ).fetchall()
                for message_id, audio_url, image_url in rows:
                    if audio_url and "/api/voice/" in audio_url:
                        name = urlparse(audio_url).path.rsplit("/", 1)[-1]
                        if name and not (audio_dir / name).is_file():
                            self.db.execute(
                                "UPDATE messages SET audio_url = NULL, audio_updated_at = NULL WHERE id = ?",
                                (message_id,),
                            )
                            cleared["audio"] += 1
                    if image_url and "/api/images/" in image_url:
                        name = urlparse(image_url).path.rsplit("/", 1)[-1]
                        if name and not (image_dir / name).is_file():
                            self.db.execute(
                                "UPDATE messages SET image_url = NULL WHERE id = ?",
                                (message_id,),
                            )
                            cleared["image"] += 1
                self.db.commit()
            except (sqlite3.Error, OSError) as exc:
                print(f"[web] media prune failed: {exc!r}", flush=True)
        return cleared

    def get(self, message_id: int) -> dict[str, Any] | None:
        with self.lock:
            if self.db is not None:
                try:
                    row = self.db.execute(
                        "SELECT id, sender, text, at, audio_url, image_url, channel FROM messages WHERE id = ?",
                        (message_id,),
                    ).fetchone()
                    if row is None:
                        return None
                    return {
                        "id": row[0],
                        "from": row[1],
                        "text": row[2],
                        "at": row[3],
                        "audioUrl": row[4],
                        "imageUrl": row[5],
                        "channel": row[6],
                    }
                except sqlite3.Error as exc:
                    print(f"[web] chat read failed: {exc!r}", flush=True)
            for message in self.messages:
                if message["id"] == message_id:
                    return message
            return None

    def set_audio_url(self, message_id: int, url: str) -> None:
        moment = time.time()
        with self.lock:
            if self.db is None:
                for message in self.messages:
                    if message["id"] == message_id:
                        message["audioUrl"] = url
                        message["audioUpdatedAt"] = moment
                return
            try:
                self.db.execute(
                    "UPDATE messages SET audio_url = ?, audio_updated_at = ? WHERE id = ?",
                    (url, moment, message_id),
                )
                self.db.commit()
            except sqlite3.Error as exc:
                print(f"[web] chat audio update failed: {exc!r}", flush=True)

    def audio_updates(self, channel: str, since_ts: float) -> dict[str, Any]:
        now = time.time()
        with self.lock:
            if self.db is not None:
                try:
                    rows = self.db.execute(
                        "SELECT id, audio_url, audio_updated_at FROM messages"
                        " WHERE channel = ? AND audio_url IS NOT NULL AND audio_updated_at IS NOT NULL"
                        " AND audio_updated_at > ? ORDER BY id ASC LIMIT 200",
                        (channel, float(since_ts)),
                    ).fetchall()
                    return {
                        "channel": channel,
                        "now": now,
                        "updates": [{"id": row[0], "url": row[1], "ts": row[2]} for row in rows],
                    }
                except sqlite3.Error as exc:
                    print(f"[web] audio update read failed: {exc!r}", flush=True)
            updates = [
                {"id": m["id"], "url": m["audioUrl"], "ts": m.get("audioUpdatedAt", 0)}
                for m in self.messages
                if m["channel"] == channel
                and m["audioUrl"]
                and m.get("audioUpdatedAt")
                and m["audioUpdatedAt"] > since_ts
            ]
            return {"channel": channel, "now": now, "updates": updates[:200]}

    def since(self, index: int, channel: str = "all") -> dict[str, Any]:
        index = max(0, index)
        with self.lock:
            if self.db is not None:
                try:
                    rows = self.db.execute(
                        "SELECT id, sender, text, at, audio_url, image_url, channel FROM messages"
                        " WHERE channel = ? AND id > ? ORDER BY id ASC LIMIT 500",
                        (channel, index),
                    ).fetchall()
                    return {
                        "channel": channel,
                        "now": time.time(),
                        "index": rows[-1][0] if rows else index,
                        "messages": [
                            {
                                "id": row[0],
                                "from": row[1],
                                "text": row[2],
                                "at": row[3],
                                "audioUrl": row[4],
                                "imageUrl": row[5],
                                "channel": row[6],
                            }
                            for row in rows
                        ],
                    }
                except sqlite3.Error as exc:
                    print(f"[web] chat read failed: {exc!r}", flush=True)
            rows = [m for m in self.messages if m["channel"] == channel and m["id"] > index][:500]
            return {
                "channel": channel,
                "now": time.time(),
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
                hub_id = str(message.get("id") or "") or None
                record = CHAT.append(
                    sender,
                    str(message.get("text") or ""),
                    message.get("ts"),
                    channel=sender if sender != CFG.chat_peer else "all",
                    hub_id=hub_id,
                )
                if record is None:
                    # Already stored: a redelivered envelope, not a new message.
                    print(f"[web] duplicate delivery skipped id={hub_id}", flush=True)
                    ids.append(message.get("id"))
                    continue
                # Text lands first; the voice is attached by a background worker so
                # a slow TTS call never delays the message itself.
                if (
                    CFG.tts_available
                    and sender != CFG.chat_peer
                    and str(record.get("text") or "").strip()
                ):
                    threading.Thread(target=tts_worker, args=(record["id"],), daemon=True).start()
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
            # Image reads authenticate with the HMAC signature in the URL, not the
            # page's SSO/Basic auth: a peer's DSH fetches them without a browser.
            if path.startswith("/api/images/"):
                self._serve_image(path)
                return
            if path.startswith("/api/voice/"):
                self._serve_voice(path)
                return
            if not self._require_auth():
                return
            if path == "/api/audio_updates":
                query = parse_qs(urlparse(self.path).query)
                channel = (query.get("channel", ["all"])[0] or "all").strip()
                try:
                    since_ts = float(query.get("since_ts", ["0"])[0])
                except ValueError:
                    since_ts = 0.0
                self._json(200, CHAT.audio_updates(channel, since_ts))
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
            if path == "/api/asr":
                self._handle_asr()
                return
            if path == "/api/images":
                self._handle_image_upload()
                return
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
                # Broadcast is disabled: every message must name exactly one peer.
                requested = payload.get("target") if isinstance(payload, dict) else ""
                if not isinstance(requested, str) or requested not in CFG.chat_targets:
                    self._json(
                        400,
                        {
                            "error": "broadcast-disabled",
                            "detail": "target 必填，且只能是配置里的单个 peer（已禁用群发/全部通道）",
                        },
                    )
                    return
                channel = requested
                CHAT.append(CFG.chat_peer, text, channel=channel)
                delivered = chat_send(text, [requested])
                print(f"[web] chat sent to {[d['to'] for d in delivered]} channel={channel}", flush=True)
                self._json(200, {"ok": True, "delivered": delivered, "targets": [requested], "channel": channel})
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

    def _handle_asr(self) -> None:
        """Transcribe one uploaded WAV in memory (no disk, no retention)."""
        if not CFG.asr_enabled:
            self._json(503, {"error": "服务端语音识别未配置（缺 DASHSCOPE_API_KEY/WORKSPACE）"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > CFG.asr_max_bytes + 65536:
            self._json(413, {"error": f"录音太大（上限 {CFG.asr_max_bytes // (1024 * 1024)}MB）"})
            return
        body = self.rfile.read(length)
        audio = parse_multipart_file(body, self.headers.get("Content-Type", ""))
        if not audio:
            self._json(400, {"error": "缺少录音文件"})
            return
        if len(audio) < 44 or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
            self._json(415, {"error": "仅支持 WAV 录音"})
            return
        if len(audio) > CFG.asr_max_bytes:
            self._json(413, {"error": f"录音太大（上限 {CFG.asr_max_bytes // (1024 * 1024)}MB）"})
            return
        try:
            text, elapsed = transcribe_wav(audio)
        except ValueError:
            self._json(413, {"error": f"录音太大（上限 {CFG.asr_max_bytes // (1024 * 1024)}MB）"})
            return
        except Exception as exc:  # noqa: BLE001 - a failed ASR must not kill the page
            print(f"[asr] failed bytes={len(audio)} {exc!r}", flush=True)
            self._json(502, {"error": "语音识别失败，请重试"})
            return
        print(
            f"[asr] ok bytes={len(audio)} elapsed={elapsed:.2f}s chars={len(text)}",
            flush=True,
        )
        self._json(200, {"text": text, "elapsed": round(elapsed, 2)})

    def _handle_image_upload(self) -> None:
        """Accept one multipart image, strip metadata, persist and sign its URL."""
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > IMAGE_MAX_BYTES + 65536:
            self._json(413, {"error": "图片太大（上限 5MB）"})
            return
        body = self.rfile.read(length)
        file_bytes = parse_multipart_file(body, self.headers.get("Content-Type", ""))
        if not file_bytes:
            self._json(400, {"error": "缺少图片文件"})
            return
        media = image_media_type(file_bytes)
        if not media:
            self._json(415, {"error": "仅支持 png/jpeg/webp/gif"})
            return
        if not CFG.image_secret:
            self._json(503, {"error": "图片服务未配置签名密钥"})
            return
        cleaned = strip_image_metadata(file_bytes, media)
        if len(cleaned) > IMAGE_MAX_BYTES:
            self._json(413, {"error": "图片太大（上限 5MB）"})
            return
        name = secrets.token_hex(16) + "." + IMAGE_MEDIA_EXT[media]
        try:
            CFG.image_dir.mkdir(parents=True, exist_ok=True)
            (CFG.image_dir / name).write_bytes(cleaned)
        except OSError as exc:
            print(f"[web] image write failed: {exc!r}", flush=True)
            self._json(500, {"error": "图片保存失败"})
            return
        width, height = image_dimensions(cleaned, media)
        exp = int(time.time()) + CFG.image_ttl
        signature = image_signature(name, exp)
        self._json(
            200,
            {
                "id": name.rsplit(".", 1)[0],
                "url": f"/api/images/{name}?exp={exp}&sig={signature}",
                "width": width,
                "height": height,
                "mediaType": media,
                "bytes": len(cleaned),
            },
        )

    def _serve_image(self, path: str) -> None:
        """Serve one signed image; unsigned or expired URLs are refused."""
        query = parse_qs(urlparse(self.path).query)
        name = path.rsplit("/", 1)[-1]
        try:
            exp = int(query.get("exp", ["0"])[0])
        except ValueError:
            exp = 0
        signature = (query.get("sig", [""])[0] or "").strip()
        if not IMAGE_NAME_RE.match(name) or not CFG.image_secret:
            self._json(403, {"error": "forbidden"})
            return
        if exp < int(time.time()):
            self._json(403, {"error": "expired"})
            return
        if not signature or not hmac.compare_digest(image_signature(name, exp), signature):
            self._json(403, {"error": "forbidden"})
            return
        target = (CFG.image_dir / name).resolve()
        try:
            target.relative_to(CFG.image_dir)
        except ValueError:
            self._json(403, {"error": "forbidden"})
            return
        if not target.is_file():
            self._json(404, {"error": "not found"})
            return
        media = CONTENT_TYPES.get("." + name.rsplit(".", 1)[-1], "application/octet-stream")
        self._serve_media(target, media)

    def _serve_voice(self, path: str) -> None:
        """Serve one signed auto-TTS WAV; unsigned or expired URLs are refused."""
        query = parse_qs(urlparse(self.path).query)
        name = path.rsplit("/", 1)[-1]
        try:
            exp = int(query.get("exp", ["0"])[0])
        except ValueError:
            exp = 0
        signature = (query.get("sig", [""])[0] or "").strip()
        if not AUDIO_NAME_RE.match(name) or not CFG.audio_secret:
            self._json(403, {"error": "forbidden"})
            return
        if exp < int(time.time()):
            self._json(403, {"error": "expired"})
            return
        if not signature or not hmac.compare_digest(audio_signature(name, exp), signature):
            self._json(403, {"error": "forbidden"})
            return
        target = (CFG.audio_dir / name).resolve()
        try:
            target.relative_to(CFG.audio_dir)
        except ValueError:
            self._json(403, {"error": "forbidden"})
            return
        if not target.is_file():
            self._json(404, {"error": "not found"})
            return
        self._serve_media(target, "audio/wav")

    def _serve_media(self, target: Path, content_type: str) -> None:
        """Serve a media file with byte-range support (browsers request ranges)."""
        try:
            data = target.read_bytes()
        except OSError:
            self._json(404, {"error": "not found"})
            return
        total = len(data)
        start, end, status = 0, total - 1, 200
        header = (self.headers.get("Range") or "").strip()
        if header.startswith("bytes=") and total > 0:
            spec = header[len("bytes="):].split(",")[0].strip()
            try:
                if spec.startswith("-"):
                    length = int(spec[1:])
                    if length > 0:
                        start = max(0, total - length)
                else:
                    first, _, last = spec.partition("-")
                    start = int(first) if first else 0
                    if last:
                        end = min(total - 1, int(last))
            except ValueError:
                start, end = 0, total - 1
            if start >= total:
                self._send(416, b"", content_type, {"Content-Range": f"bytes */{total}"})
                return
            status = 206
        extra = {"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=3600"}
        if status == 206:
            extra["Content-Range"] = f"bytes {start}-{end}/{total}"
        self._send(status, data[start:end + 1], content_type, extra)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass
    server = ThreadingHTTPServer(("127.0.0.1", CFG.port), Handler)
    server.daemon_threads = True
    port = server.server_address[1]
    threading.Thread(target=chat_poller, daemon=True).start()
    pruned = CHAT.prune_missing_media(CFG.audio_dir, CFG.image_dir)
    if pruned["audio"] or pruned["image"]:
        print(json.dumps({"event": "media-prune", **pruned}, ensure_ascii=False), flush=True)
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
                "tts": CFG.tts_enabled,
                "tts_configured": CFG.tts_available,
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
