<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from "vue";

/** How often the page asks the platform for new messages of the active channel. */
const POLL_INTERVAL_MS = 800;
/** Voice URLs are only played from this bucket, and only over HTTPS. */
const VOICE_HOSTS = new Set(["wkeeli-voice-tmp.oss-cn-shanghai.aliyuncs.com"]);
const VOICE_RE = /\n?\[\[voice:(https:\/\/[^\s\]]+?)\]\]\s*$/;
const LS_GESTURE = "peerlink.voiceGesture";

const peers = ref([]);
const active = ref("");
const threads = reactive({});
const playing = ref("");
const error = ref("");
const list = ref(null);
const dragging = ref(false);
const sending = ref(false);

/** key -> <audio>; keys are channel-scoped so channels never share a player. */
const audioEls = new Map();
/** voice keys waiting to be played, in arrival order */
const queue = ref([]);
/** message ids already queued for autoplay, so a late TTS update never replays */
const playedIds = new Set();
let timer = null;

// ---- voice mode: continuous listening, one auto-send per spoken sentence ----
const speechSupported = ref(false); // Web Speech API available
const listening = ref(false); // recognition running
let recognition = null;

const voiceMode = ref(false);
const voiceBusy = ref(false);
const voiceQueue = [];
let voiceStopping = false;
let voiceRetries = 0;
let voiceRestartTimer = null;
let voiceSeen = new Set();
let voiceErrors = 0;
let lastVoiceSent = "";
let lastVoiceSentAt = 0;
let wakeLock = null;
// Voice typing isolation: interim text must never overwrite what the user types.
let voiceDirty = false; // user focused/edited the composer since the voice segment started
let voiceAutoDraft = ""; // last value the voice interim wrote into the draft

// Broadcast is disabled: the "全部" tab is shown but inert, and real peer
// channels follow it.
const channels = computed(() => [
  { key: "all", label: "全部", disabled: true },
  ...peers.value.map((peer) => ({ key: peer, label: peer, disabled: false })),
]);
const thread = computed(() => ensureThread(active.value));

function ensureThread(channel) {
  if (!threads[channel]) {
    threads[channel] = {
      messages: [],
      since: 0,
      loaded: false,
      draft: "",
      seen: new Set(),
      audioSince: 0,
      // images attached to the draft, in upload order
      images: [],
      // number of in-flight uploads (placeholders in the tray)
      uploads: 0,
    };
  }
  return threads[channel];
}

function scrollDown() {
  nextTick(() => {
    if (list.value) list.value.scrollTop = list.value.scrollHeight;
  });
}

/** True while the reader is at (or near) the bottom of the transcript. */
function isNearBottom(threshold = 48) {
  const element = list.value;
  if (!element) return true;
  return element.scrollHeight - element.scrollTop - element.clientHeight <= threshold;
}

/**
 * Split a trailing [[voice:URL]] marker from a message.
 * The marker is always stripped for display; the URL is returned only when it
 * is HTTPS and its host is whitelisted.
 */
function splitVoice(text) {
  const match = VOICE_RE.exec(text);
  if (!match) return { body: text, voice: "" };
  const body = text.slice(0, match.index).trimEnd();
  let voice = "";
  try {
    const url = new URL(match[1]);
    if (url.protocol === "https:" && VOICE_HOSTS.has(url.hostname)) voice = url.href;
  } catch {
    voice = "";
  }
  return { body, voice };
}

const IMAGE_RE = /\[\[image:(https?:\/\/[^\s\]]+?)\]\]/g;
const SPEAK_RE = /\[\[speak:[\s\S]*?\]\]/g;
const IMAGE_ORIGIN_ALLOW = new Set(["hub.wkeeli.cn"]);

/** [[speak:...]] is a TTS-only hint; it never shows in the transcript. */
function stripSpeak(text) {
  return text.replace(SPEAK_RE, "").replace(/[ \t]{2,}/g, " ").trim();
}

/** Only same-hub /api/images URLs are rendered, so a peer cannot plant a tracker. */
function safeImageUrl(raw) {
  try {
    const url = new URL(raw);
    if (url.protocol !== "https:") return "";
    if (url.origin !== location.origin && !IMAGE_ORIGIN_ALLOW.has(url.hostname)) return "";
    if (!url.pathname.startsWith("/api/images/")) return "";
    return url.href;
  } catch {
    return "";
  }
}

/** Split [[image:URL]] markers from the body; markers are always hidden. */
function splitImages(text) {
  const images = [];
  const body = text
    .replace(IMAGE_RE, (_match, raw) => {
      const safe = safeImageUrl(raw);
      if (safe) images.push(safe);
      return "";
    })
    .replace(/[ \t]{2,}/g, " ")
    .trim();
  return { body, images };
}

// ---- linkify: only http(s) URLs, trailing punctuation stays as plain text ----
const LINK_RE = /https?:\/\/[^\s<>"']+/g;
const LINK_TRAILING_RE = /[.,;:!?，。；：！？、）】》」』"'”’)\]]+$/;
const linkPartsCache = new WeakMap();

function shortenLink(url) {
  if (url.length <= 60) return url;
  return `${url.slice(0, 38)}…${url.slice(-16)}`;
}

/** Split visible text into text/link parts; links keep the full href in title. */
function linkify(body) {
  const source = String(body || "");
  const parts = [];
  let cursor = 0;
  for (const match of source.matchAll(LINK_RE)) {
    const raw = match[0];
    const trailingMatch = raw.match(LINK_TRAILING_RE);
    const trailing = trailingMatch ? trailingMatch[0] : "";
    const url = trailing ? raw.slice(0, -trailing.length) : raw;
    if (!url) continue;
    const start = typeof match.index === "number" ? match.index : 0;
    if (start > cursor) parts.push({ type: "text", text: source.slice(cursor, start) });
    parts.push({ type: "link", href: url, label: shortenLink(url) });
    if (trailing) parts.push({ type: "text", text: trailing });
    cursor = start + raw.length;
  }
  if (cursor < source.length) parts.push({ type: "text", text: source.slice(cursor) });
  if (parts.length === 0) parts.push({ type: "text", text: source });
  return parts;
}

/** Always open a chat link in a new tab; never replace the hub page. */
function openExternalLink(event, href) {
  const url = String(href || "");
  if (!/^https?:\/\//i.test(url)) return;
  // Modified / middle clicks keep the browser's native behaviour.
  if (event && (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)) return;
  if (event) event.preventDefault();
  let opened = null;
  try {
    opened = window.open(url, "_blank", "noopener,noreferrer");
  } catch {
    opened = null;
  }
  if (opened) return;
  // Popup blocked (some embedded webviews always block): ask before navigating.
  if (window.confirm(`新标签页被浏览器拦截，是否在当前页面打开？\n${url}`)) {
    window.location.href = url;
  }
}

function linkParts(message) {
  let parts = linkPartsCache.get(message);
  if (!parts) {
    parts = linkify(message.body || "");
    linkPartsCache.set(message, parts);
  }
  return parts;
}

function keyOf(channel, message) {
  return `${channel}|${message.from}|${message.at}|${message.text}`;
}

function appendMessage(target, channel, message, historical) {
  const key = keyOf(channel, message);
  if (target.seen.has(key)) return false;
  target.seen.add(key);
  const { body, voice } = splitVoice(String(message.text ?? ""));
  const { body: text, images } = splitImages(stripSpeak(body));
  const audioUrl = typeof message.audioUrl === "string" ? message.audioUrl : "";
  const voiceUrl = voice || audioUrl;
  target.messages.push({
    key,
    id: message.id,
    channel,
    from: message.from,
    at: message.at,
    body: text,
    voice: voiceUrl,
    images,
    historical,
  });
  if (voiceUrl && !historical) queueVoice(message.id, key);
  return true;
}

/** Queue one autoplay attempt per message id. */
function queueVoice(id, key) {
  if (id === undefined || playedIds.has(id)) return;
  playedIds.add(id);
  queue.value.push(key);
}

function stopAudio() {
  for (const element of audioEls.values()) {
    try {
      element.pause();
    } catch {
      // ignore
    }
  }
  audioEls.clear();
  queue.value = [];
  playing.value = "";
}

async function loadChannel(channel) {
  if (!channel) return;
  const target = ensureThread(channel);
  stopAudio();
  target.messages = [];
  target.seen = new Set();
  target.since = 0;
  target.loaded = false;
  try {
    const response = await fetch(`api/chat?since=0&channel=${encodeURIComponent(channel)}`);
    if (!response.ok) return;
    const payload = await response.json();
    if (Array.isArray(payload.targets)) peers.value = payload.targets;
    for (const message of payload.messages || []) appendMessage(target, channel, message, true);
    target.since = typeof payload.index === "number" ? payload.index : 0;
    target.audioSince = typeof payload.now === "number" ? payload.now : Date.now() / 1000;
    target.loaded = true;
    scrollDown();
  } catch {
    // next poll retries
  }
}

async function pollChannel(channel) {
  if (!channel) return;
  const target = ensureThread(channel);
  if (!target.loaded) return;
  try {
    const response = await fetch(`api/chat?since=${target.since}&channel=${encodeURIComponent(channel)}`);
    if (!response.ok) return;
    const payload = await response.json();
    // Only follow the tail when the reader already is there; otherwise leave
    // the scroll position alone so browsing history is not interrupted.
    const wasAtBottom = channel === active.value && isNearBottom();
    let added = false;
    for (const message of payload.messages || []) added = appendMessage(target, channel, message, false) || added;
    if (typeof payload.index === "number") target.since = payload.index;
    if (added && channel === active.value) {
      if (wasAtBottom) scrollDown();
      await nextTick();
      pump();
    }
    await pullAudioUpdates(target, channel);
  } catch {
    // network hiccup: the next tick retries
  }
}

/** Pick up late auto-TTS results and attach them to already-rendered messages. */
async function pullAudioUpdates(target, channel) {
  try {
    const response = await fetch(
      `api/audio_updates?channel=${encodeURIComponent(channel)}&since_ts=${target.audioSince || 0}`,
    );
    if (!response.ok) return;
    const payload = await response.json();
    if (typeof payload.now === "number") target.audioSince = payload.now;
    let changed = false;
    for (const update of payload.updates || []) {
      const message = target.messages.find((item) => item.id === update.id);
      if (!message || message.voice || !update.url) continue;
      message.voice = update.url;
      changed = true;
      if (channel === active.value && !message.historical) queueVoice(message.id, message.key);
    }
    if (changed && channel === active.value) {
      await nextTick();
      pump();
    }
  } catch {
    // next poll retries
  }
}

async function switchChannel(channel) {
  if (!channel || channel === "all") return; // broadcast stays disabled
  if (channel === active.value) return;
  active.value = channel;
  error.value = "";
  await loadChannel(channel);
}

/** Register one <audio> element for a message key. */
function setAudio(key, element) {
  if (element) audioEls.set(key, element);
  else audioEls.delete(key);
}

/** Play the next queued voice, one at a time, in arrival order. */
async function pump() {
  if (playing.value) return;
  while (queue.value.length > 0) {
    const key = queue.value.shift();
    const element = audioEls.get(key);
    if (!element) continue; // element not mounted yet; a later poll retries
    playing.value = key;
    const played = element.play();
    if (played && typeof played.catch === "function") {
      // No visible control: a refused or broken autoplay just stays silent and
      // the reader can click the bubble to play it.
      played.catch(() => {
        playing.value = "";
      });
    }
    return;
  }
}

function onEnded(message) {
  if (playing.value === message.key) playing.value = "";
  pump();
}

function onError(message) {
  if (playing.value === message.key) playing.value = "";
  pump();
}

/** One pointer gesture is enough to unlock audio playback for the page. */
function unlockOnGesture() {
  localStorage.setItem(LS_GESTURE, "1");
  pump();
}

/** Max images attached to one outgoing message. */
const MAX_DRAFT_IMAGES = 4;

/** Upload one image into the active thread's attachment tray. */
async function uploadImage(file) {
  const target = thread.value;
  if (!file) return;
  if (!/^image\/(png|jpeg|webp|gif)$/.test(file.type)) {
    error.value = "仅支持 png/jpeg/webp/gif";
    return;
  }
  if (file.size > 5 * 1024 * 1024) {
    error.value = "图片不能超过 5MB";
    return;
  }
  if (target.images.length + target.uploads >= MAX_DRAFT_IMAGES) {
    error.value = `一条消息最多 ${MAX_DRAFT_IMAGES} 张图片`;
    return;
  }
  target.uploads += 1;
  error.value = "";
  try {
    const data = new FormData();
    data.append("file", file, file.name || "image.png");
    const response = await fetch("api/images", { method: "POST", body: data });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      error.value = payload.error || `图片上传失败（${response.status}）`;
      return;
    }
    if (target.images.length < MAX_DRAFT_IMAGES) {
      target.images.push({
        url: new URL(payload.url, location.origin).href,
        name: file.name || "图片",
      });
    }
  } catch (failure) {
    error.value = `图片上传失败：${failure?.message || failure}`;
  } finally {
    target.uploads = Math.max(0, target.uploads - 1);
  }
}

function removeImage(index) {
  thread.value.images.splice(index, 1);
}

/** Paste anywhere in the panel: screenshots and copied images go straight to the tray. */
function onPaste(event) {
  const files = [];
  for (const item of event.clipboardData?.items || []) {
    if (item.type && item.type.startsWith("image/")) {
      const file = item.getAsFile();
      if (file) files.push(file);
    }
  }
  if (files.length) {
    event.preventDefault();
    for (const file of files) uploadImage(file);
  }
}

let dragDepth = 0;

function carriesFiles(event) {
  return Array.from(event.dataTransfer?.types || []).includes("Files");
}

function onDragEnter(event) {
  if (!carriesFiles(event)) return;
  event.preventDefault();
  dragDepth += 1;
  dragging.value = true;
}

function onDragOver(event) {
  if (!carriesFiles(event)) return;
  event.preventDefault();
  if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
}

function onDragLeave(event) {
  if (!carriesFiles(event)) return;
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0) dragging.value = false;
}

function onDrop(event) {
  if (!carriesFiles(event)) return;
  event.preventDefault();
  dragDepth = 0;
  dragging.value = false;
  const files = Array.from(event.dataTransfer?.files || []);
  const images = files.filter((file) => file.type && file.type.startsWith("image/"));
  if (!images.length) {
    error.value = "只能拖入图片文件（png/jpeg/webp/gif）";
    return;
  }
  for (const file of images) uploadImage(file);
}

async function send() {
  if (sending.value) return; // a double click must not post the same message twice
  const target = thread.value;
  const draft = target.draft.trim();
  // One message carries the text and every attached image together.
  const markers = target.images.map((image) => `[[image:${image.url}]]`).join(" ");
  const text = [draft, markers].filter(Boolean).join(" ");
  if (!text) return;
  const channel = active.value;
  if (!channel) {
    error.value = "还没有可发送的通道";
    return;
  }
  error.value = "";
  sending.value = true;
  try {
    const response = await fetch("api/chat", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ text, target: channel }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      error.value = payload.error || `发送失败（${response.status}）`;
      return;
    }
    target.draft = "";
    target.images = [];
    if (voiceMode.value) {
      voiceDirty = false;
      voiceAutoDraft = "";
    }
    await pollChannel(channel);
    scrollDown();
  } catch (failure) {
    error.value = `发送失败：${failure?.message || failure}`;
  } finally {
    sending.value = false;
  }
}

/** Discover peers once, then open the first one; there is no broadcast channel. */
async function bootstrap() {
  try {
    const response = await fetch("api/chat?since=0&channel=__none__");
    if (response.ok) {
      const payload = await response.json();
      if (Array.isArray(payload.targets)) peers.value = payload.targets;
    }
  } catch {
    // fall through: the poll loop retries with whatever we have
  }
  if (!active.value && peers.value.length) active.value = peers.value[0];
  if (active.value) await loadChannel(active.value);
  timer = setInterval(() => {
    if (active.value) pollChannel(active.value);
  }, POLL_INTERVAL_MS);
}

function applyVoiceTranscript(event) {
  let interim = "";
  for (let index = 0; index < event.results.length; index += 1) {
    const result = event.results[index];
    if (!result || !result[0]) continue;
    if (result.isFinal) {
      if (voiceSeen.has(index)) continue;
      voiceSeen.add(index);
      voiceErrors = 0;
      queueVoiceSend(result[0].transcript);
    } else {
      interim += result[0].transcript;
    }
  }
  // Only show interim text while the field still belongs to the voice segment.
  // As soon as the user focuses/types, keep their own text untouched.
  if (!voiceDirty && (thread.value.draft === voiceAutoDraft || thread.value.draft === "")) {
    thread.value.draft = interim;
    voiceAutoDraft = interim;
  }
}

/** Voice-mode problems stay silent on the page; log for debugging only. */
function voiceLog(message) {
  if (message) console.debug("[voice]", message);
}

function onVoiceUserEdit() {
  if (!voiceMode.value) return;
  // The user took over the composer: stop injecting interim text from now on.
  voiceDirty = true;
  voiceAutoDraft = "";
}

function onVoiceUserBlur() {
  if (!voiceMode.value) return;
  if (thread.value.draft.trim()) return;
  voiceDirty = false;
  voiceAutoDraft = "";
}

function queueVoiceSend(rawText) {
  const text = String(rawText || "")
    .replace(/\s+/g, " ")
    .trim();
  if (!text) return; // never send empty finals
  const now = Date.now();
  if (text === lastVoiceSent && now - lastVoiceSentAt < 2000) return; // dedupe
  voiceQueue.push(text);
  drainVoiceQueue();
}

async function drainVoiceQueue() {
  if (voiceBusy.value) return; // one in flight; new finals queue up
  voiceBusy.value = true;
  try {
    while (voiceQueue.length > 0 && voiceMode.value) {
      const text = voiceQueue.shift();
      const channel = active.value;
      if (!channel) break;
      lastVoiceSent = text;
      lastVoiceSentAt = Date.now();
      try {
        const response = await fetch("api/chat", {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ text, target: channel }),
        });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) {
          voiceLog(`send failed: ${response.status} ${payload.error || ""}`);
          continue;
        }
        if (!voiceDirty) {
          thread.value.draft = "";
          voiceAutoDraft = "";
        }
        await pollChannel(channel);
        scrollDown();
      } catch {
        voiceLog("send failed: network");
      }
    }
  } finally {
    voiceBusy.value = false;
  }
}

async function acquireWakeLock() {
  if (wakeLock || !("wakeLock" in navigator)) return;
  try {
    wakeLock = await navigator.wakeLock.request("screen");
    wakeLock.addEventListener("release", () => {
      wakeLock = null;
    });
  } catch {
    wakeLock = null; // unsupported or refused: voice mode still works
  }
}

async function releaseWakeLock() {
  if (!wakeLock) return;
  try {
    await wakeLock.release();
  } catch {
    // already released
  }
  wakeLock = null;
}

function startVoiceRecognition() {
  if (!recognition || !voiceMode.value) return;
  clearTimeout(voiceRestartTimer);
  try {
    recognition.start();
  } catch {
    // start() throws while the previous session is still closing
    scheduleVoiceRestart(400);
  }
}

function scheduleVoiceRestart(delay) {
  if (!voiceMode.value) return;
  clearTimeout(voiceRestartTimer);
  voiceRestartTimer = setTimeout(() => {
    if (!voiceMode.value) return;
    voiceRetries += 1;
    if (voiceRetries > 3) {
      voiceLog("restart limit reached, voice mode off");
      stopVoiceMode();
      return;
    }
    startVoiceRecognition();
  }, delay);
}

function startVoiceMode() {
  if (!speechSupported.value || !recognition) {
    voiceLog("voice mode unsupported");
    return;
  }
  if (voiceMode.value) return;
  voiceMode.value = true;
  voiceStopping = false;
  voiceRetries = 0;
  voiceSeen = new Set();
  voiceQueue.length = 0;
  voiceDirty = thread.value.draft.trim() !== "";
  voiceAutoDraft = "";
  recognition.continuous = true;
  recognition.interimResults = true;
  acquireWakeLock();
  if (listening.value) {
    try {
      recognition.abort();
    } catch {
      // ignore
    }
  }
  startVoiceRecognition();
}

function stopVoiceMode() {
  if (!voiceMode.value) return;
  voiceMode.value = false;
  voiceStopping = true;
  voiceQueue.length = 0;
  clearTimeout(voiceRestartTimer);
  voiceSeen = new Set();
  voiceDirty = false;
  voiceAutoDraft = "";
  releaseWakeLock();
  if (recognition) {
    try {
      recognition.continuous = false;
      recognition.abort();
    } catch {
      // ignore
    }
  }
}

function toggleVoiceMode() {
  if (voiceMode.value) {
    stopVoiceMode();
    voiceLog("voice mode off");
  }
  else startVoiceMode();
}

/** Voice mode keeps listening in the background; resuming the tab re-arms it. */
function onVisibilityChange() {
  if (!document.hidden) {
    if (voiceMode.value) {
      acquireWakeLock();
      if (!listening.value) startVoiceRecognition();
    }
  }
}

function setupSpeech() {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) return; // unsupported browsers keep the button hidden
  recognition = new Recognition();
  recognition.lang = "zh-CN";
  recognition.interimResults = true;
  recognition.continuous = false;
  recognition.onstart = () => {
    listening.value = true;
    if (voiceMode.value) {
      voiceRetries = 0;
      voiceSeen = new Set();
    }
  };
  recognition.onend = () => {
    listening.value = false;
    if (voiceMode.value && !voiceStopping) scheduleVoiceRestart(300);
  };
  recognition.onresult = applyVoiceTranscript;
  recognition.onerror = (event) => {
    listening.value = false;
    if (event.error === "aborted") return;
    if (voiceMode.value) {
      if (event.error === "no-speech") return; // onend restarts quietly
      if (event.error === "not-allowed") {
        voiceLog("mic permission denied, voice mode off");
        stopVoiceMode();
        return;
      }
      if (event.error === "network" || event.error === "service-not-allowed") {
        voiceErrors += 1;
        if (voiceErrors > 3) {
          voiceLog("network error, voice mode off");
          stopVoiceMode();
        } else {
          voiceLog("network error, retrying");
        }
        return;
      }
      voiceLog("recognition error, retrying");
      return;
    }
    voiceLog("recognition error");
  };
  speechSupported.value = true;
}

onMounted(() => {
  setupSpeech();
  window.addEventListener("pointerdown", unlockOnGesture, { once: true, capture: true });
  document.addEventListener("visibilitychange", onVisibilityChange);
  return bootstrap();
});

onBeforeUnmount(() => {
  if (timer) clearInterval(timer);
  if (voiceMode.value) stopVoiceMode();
  releaseWakeLock();
  clearTimeout(voiceRestartTimer);
  document.removeEventListener("visibilitychange", onVisibilityChange);
  if (recognition) {
    try {
      recognition.abort();
    } catch {
      // ignore
    }
  }
  window.removeEventListener("pointerdown", unlockOnGesture, { capture: true });
});
</script>

<template>
  <div
    class="chat"
    :class="{ dragging }"
    @paste="onPaste"
    @dragenter="onDragEnter"
    @dragover="onDragOver"
    @dragleave="onDragLeave"
    @drop="onDrop"
  >
    <div class="topRow">
      <div class="tabsWrap">
        <div class="tabs" role="group" aria-label="聊天对象">
          <button
            v-for="channel in channels"
            :key="channel.key"
            class="tab"
            :class="{ on: !channel.disabled && channel.key === active }"
            type="button"
            :disabled="channel.disabled"
            :aria-disabled="channel.disabled ? 'true' : 'false'"
            :aria-pressed="!channel.disabled && channel.key === active"
            :title="channel.disabled ? '群发已禁用' : undefined"
            @click="switchChannel(channel.key)"
          >
            {{ channel.label }}
          </button>
        </div>
      </div>
    </div>

    <div ref="list" class="list">
      <p v-if="thread.messages.length === 0" class="empty">
        这个通道还没有消息。发一句，只发给 {{ active }}。
      </p>
      <div
        v-for="message in thread.messages"
        :key="message.key"
        class="msg"
        :class="{ mine: message.from === 'top' }"
      >
        <div class="bubbleWrap">
          <span class="who">{{ message.from }}</span>
          <div class="bubble">
            <template v-if="message.body">
              <template v-for="(part, index) in linkParts(message)" :key="index">
                <a
                  v-if="part.type === 'link'"
                  class="bubbleLink"
                  :href="part.href"
                  :title="part.href"
                  target="_blank"
                  rel="noopener noreferrer"
                  @click="openExternalLink($event, part.href)"
                >{{ part.label }}</a>
                <span v-else>{{ part.text }}</span>
              </template>
            </template>
            <a
              v-for="(image, index) in message.images"
              :key="index"
              class="imageLink"
              :href="image"
              target="_blank"
              rel="noreferrer"
              @click.stop
            >
              <img class="chatImage" :src="image" alt="图片" loading="lazy" />
            </a>
          </div>
          <audio
            v-if="message.voice"
            :ref="(element) => setAudio(message.key, element)"
            class="voiceAudio"
            :src="message.voice"
            preload="none"
            @ended="onEnded(message)"
            @error="onError(message)"
          ></audio>
        </div>
      </div>
    </div>

    <p v-if="error" class="error">{{ error }}</p>

    <div v-if="thread.images.length || thread.uploads" class="attachRow">
      <div v-for="(image, index) in thread.images" :key="image.url" class="chip">
        <img class="chipImg" :src="image.url" :alt="image.name" />
        <button
          class="chipRemove"
          type="button"
          :title="`移除第 ${index + 1} 张图片`"
          @click="removeImage(index)"
        >
          ×
        </button>
      </div>
      <div v-for="n in thread.uploads" :key="`upload-${n}`" class="chip chipLoading">上传中…</div>
    </div>

    <form class="row" @submit.prevent="send">
      <input
        v-model="thread.draft"
        class="input"
        type="text"
        maxlength="4000"
        :placeholder="`说点什么，只发给 ${active}`"
        @input="onVoiceUserEdit"
        @focus="onVoiceUserEdit"
        @blur="onVoiceUserBlur"
      />
      <button
        v-if="speechSupported"
        class="voiceModeBtn"
        :class="{ on: voiceMode }"
        type="button"
        :aria-pressed="voiceMode ? 'true' : 'false'"
        :title="voiceMode ? '关闭语音模式' : '开启语音模式'"
        @click="toggleVoiceMode"
      >
        <span class="voiceDot" aria-hidden="true"></span>
        语音模式
      </button>
      <button
        class="btn"
        type="submit"
        :disabled="sending || (!thread.draft.trim() && thread.images.length === 0)"
      >
        {{ sending ? "发送中…" : "发送" }}
      </button>
    </form>
  </div>
</template>

<style scoped>
.chat {
  /* Fixed panel: the page never grows with messages and never scrolls because
     of this component; the transcript scrolls inside. */
  --chat-width: min(900px, calc(100vw - 32px));
  --chat-height: min(640px, calc(100vh - 160px));
  position: relative;
  display: flex;
  flex-direction: column;
  width: var(--chat-width);
  max-width: 100%;
  height: var(--chat-height);
  max-height: var(--chat-height);
  margin: 0 auto;
  overflow: hidden;
}

.list {
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
  overflow-y: auto;
  padding: 12px 4px;
  scrollbar-width: none;
  -ms-overflow-style: none;
}

.list::-webkit-scrollbar {
  display: none;
}

.empty {
  margin: 10px 0;
  color: var(--muted);
  font-size: 12px;
}

.topRow {
  flex: none;
  position: sticky;
  top: 0;
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 0 4px 6px;
}

.tabsWrap {
  flex: 1 1 auto;
  min-width: 0;
  overflow-x: auto;
  scrollbar-width: none;
  -ms-overflow-style: none;
}

.tabsWrap::-webkit-scrollbar {
  display: none;
}

/* Segmented control tuned for the dark page: a translucent track with a
   slightly brighter active seat. Local variables keep the tuning in one place. */
.tabs {
  --seg-track: rgba(255, 255, 255, 0.06);
  --seg-border: rgba(255, 255, 255, 0.08);
  --seg-fg: #9aa0a6;
  --seg-fg-hover: #e6e6e6;
  --seg-hover-bg: rgba(255, 255, 255, 0.05);
  --seg-active-bg: rgba(255, 255, 255, 0.14);
  display: inline-flex;
  gap: 2px;
  padding: 3px;
  border: 1px solid var(--seg-border);
  border-radius: 10px;
  background: var(--seg-track);
  white-space: nowrap;
}

.tab {
  appearance: none;
  -webkit-appearance: none;
  border: 0;
  padding: 4px 10px;
  border-radius: 8px;
  background: transparent;
  color: var(--seg-fg);
  font: inherit;
  font-size: 12px;
  line-height: 1.2;
  cursor: pointer;
  transition: background-color 120ms ease, color 120ms ease, box-shadow 120ms ease;
}

.tab:hover:not(.on) {
  background: var(--seg-hover-bg);
  color: var(--seg-fg-hover);
}

/* The broadcast tab is visible but inert. */
.tab:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.tab:disabled:hover {
  background: transparent;
  color: var(--seg-fg);
}

.tab.on {
  background: var(--seg-active-bg);
  color: #ffffff;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.06);
}

.tab:focus-visible {
  outline: 2px solid rgba(255, 255, 255, 0.5);
  outline-offset: 2px;
}

.msg {
  display: flex;
  justify-content: flex-start;
}

.msg.mine {
  justify-content: flex-end;
}

.bubbleWrap {
  display: flex;
  flex-direction: column;
  gap: 3px;
  max-width: 78%;
  align-items: flex-start;
}

.msg.mine .bubbleWrap {
  align-items: flex-end;
}

.who {
  color: var(--muted);
  font-size: 11px;
  padding: 0 2px;
}

.bubble {
  padding: 8px 12px;
  border-radius: 10px;
  background: var(--hover);
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-word;
}

.msg.mine .bubble {
  background: var(--line);
}

/* Links inside a bubble: same near-white as the body text with a translucent
   white underline so they read as clickable without a second accent colour.
   Wrapping is allowed so the whole visible label stays clickable. */
.bubbleLink {
  color: var(--fg);
  text-decoration: underline;
  text-decoration-color: rgba(255, 255, 255, 0.55);
  text-decoration-thickness: 1px;
  text-underline-offset: 2px;
  word-break: break-all;
}

.bubbleLink:hover,
.bubbleLink:focus-visible {
  color: var(--fg);
  text-decoration-color: rgba(255, 255, 255, 0.95);
  outline: none;
}

.imageLink {
  display: block;
}

.chatImage {
  display: block;
  max-height: 240px;
  max-width: 100%;
  margin-top: 6px;
  border-radius: 8px;
  cursor: zoom-in;
}

.attachRow {
  flex: none;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 4px 4px 8px;
}

.chip {
  position: relative;
  width: 64px;
  height: 64px;
  border: 1px solid var(--line);
  border-radius: 8px;
  overflow: hidden;
  background: var(--hover);
}

.chipImg {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.chipRemove {
  position: absolute;
  top: 2px;
  right: 2px;
  width: 18px;
  height: 18px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: rgba(0, 0, 0, 0.55);
  color: #fff;
  font-size: 12px;
  line-height: 18px;
  text-align: center;
  cursor: pointer;
}

.chipLoading {
  display: flex;
  align-items: center;
  justify-content: center;
  border-style: dashed;
  color: var(--muted);
  font-size: 11px;
}

.chat.dragging {
  outline: 2px dashed var(--muted);
  outline-offset: -8px;
  border-radius: 12px;
}

.chat.dragging::after {
  content: "松手添加图片";
  position: absolute;
  inset: auto 0 46% 0;
  text-align: center;
  color: var(--muted);
  font-size: 12px;
  pointer-events: none;
}

.voiceAudio {
  display: none;
}

/* The only visible play control: a fallback when the browser refused autoplay. */
.row {
  flex: none;
  display: flex;
  gap: 10px;
  margin-top: 10px;
}

.input {
  flex: 1 1 auto;
  min-width: 0;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: transparent;
  color: var(--fg);
  font: inherit;
}

.input::placeholder {
  color: var(--muted);
}

.input:focus {
  outline: 1px solid var(--fg);
  outline-offset: -1px;
}

.btn {
  padding: 8px 18px;
  border: 1px solid var(--fg);
  border-radius: 6px;
  background: transparent;
  color: var(--fg);
  font: inherit;
  cursor: pointer;
}

.btn:hover:not(:disabled) {
  background: var(--hover);
}

.btn:disabled {
  color: var(--muted);
  border-color: var(--line);
  cursor: default;
}

.error {
  flex: none;
  margin: 10px 0 0;
  color: var(--fg);
  border-left: 2px solid var(--fg);
  padding-left: 10px;
  font-size: 13px;
}

/* ---- voice mode ---- */
@keyframes micPulse {
  0%,
  100% {
    box-shadow: 0 0 0 0 rgba(242, 243, 245, 0.35);
  }
  50% {
    box-shadow: 0 0 0 5px rgba(242, 243, 245, 0);
  }
}

/* voice mode: continuous listening + auto-send one message per sentence */
.voiceModeBtn {
  flex: none;
  align-self: stretch;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 0 12px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
  transition: color 120ms ease, background-color 120ms ease, border-color 120ms ease;
}

.voiceModeBtn:hover {
  color: var(--fg);
  border-color: var(--fg);
  background: var(--hover);
}

.voiceModeBtn.on {
  color: var(--fg);
  border-color: var(--fg);
  background: var(--hover);
  animation: micPulse 1.4s ease-in-out infinite;
}

.voiceDot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  opacity: 0.5;
}

.voiceModeBtn.on .voiceDot {
  opacity: 1;
}

@media (max-width: 599px) {
  .voiceModeBtn {
    padding: 0 8px;
    font-size: 11px;
  }

  .chat {
    --chat-width: calc(100vw - 16px);
    --chat-height: 70vh;
  }
}
</style>
