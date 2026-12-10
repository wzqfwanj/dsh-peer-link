<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";

/** How often the page asks the platform for new messages. */
const POLL_INTERVAL_MS = 800;
/** Voice URLs are only played from this bucket, and only over HTTPS. */
const VOICE_HOSTS = new Set(["wkeeli-voice-tmp.oss-cn-shanghai.aliyuncs.com"]);
const VOICE_RE = /\n?\[\[voice:(https:\/\/[^\s\]]+?)\]\]\s*$/;
const LS_AUTOPLAY = "peerlink.voiceAutoplay";
const LS_GESTURE = "peerlink.voiceGesture";

const messages = ref([]);
const since = ref(0);
const draft = ref("");
const sending = ref(false);
const error = ref("");
const list = ref(null);
const targets = ref([]);
const target = ref("all");

/** message keys whose audio still needs a manual start (autoplay was blocked or failed) */
const blocked = ref(new Set());
const failed = ref(new Set());
/** keys the operator started by hand; those keep a small button after playback */
const manual = ref(new Set());
const queue = ref([]);
const playingKey = ref("");
const autoVoice = ref(localStorage.getItem(LS_AUTOPLAY) !== "0");

const seen = new Set();
const audioEls = new Map();
let timer = null;
// Voices that existed before this page opened are history: no autoplay.
let baselineSet = false;

function scrollDown() {
  nextTick(() => {
    if (list.value) list.value.scrollTop = list.value.scrollHeight;
  });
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

/** Register one <audio> element for a message key. */
function setAudio(key, element) {
  if (element) audioEls.set(key, element);
  else audioEls.delete(key);
}

function refreshSets() {
  blocked.value = new Set(blocked.value);
  failed.value = new Set(failed.value);
  manual.value = new Set(manual.value);
}

/** A tiny speaker: hover-revealed for history, persistent once a start was needed. */
function showSpeaker(message) {
  if (!message.voice) return false;
  if (message.historical) return true;
  return manual.value.has(message.key) || blocked.value.has(message.key) || failed.value.has(message.key);
}

async function pull() {
  try {
    const response = await fetch(`api/chat?since=${since.value}`);
    if (!response.ok) return;
    const payload = await response.json();
    const incoming = payload.messages || [];
    const firstLoad = !baselineSet;
    baselineSet = true;
    let added = false;
    for (const message of incoming) {
      const key = `${message.from}|${message.at}|${message.text}`;
      if (seen.has(key)) continue;
      seen.add(key);
      const { body, voice } = splitVoice(String(message.text ?? ""));
      const historical = firstLoad;
      messages.value.push({ key, from: message.from, at: message.at, body, voice, historical });
      if (voice && !historical) queue.value.push(key);
      added = true;
    }
    if (Array.isArray(payload.targets)) targets.value = payload.targets;
    if (typeof payload.index === "number") since.value = payload.index;
    if (added) {
      scrollDown();
      await nextTick();
      pump();
    }
  } catch {
    // 网络抖动忽略，下一次轮询会补上
  }
}

/** Play the next queued voice, one at a time, in arrival order. */
function pump() {
  if (!autoVoice.value || playingKey.value) return;
  while (queue.value.length > 0) {
    const key = queue.value.shift();
    const element = audioEls.get(key);
    if (!element) continue; // element not mounted; a later pull/pump retries
    playingKey.value = key;
    const played = element.play();
    if (played && typeof played.catch === "function") {
      played.catch((reason) => {
        playingKey.value = "";
        if (reason && reason.name === "NotAllowedError") {
          blocked.value.add(key);
          queue.value.unshift(key);
        } else {
          failed.value.add(key);
        }
        refreshSets();
      });
    }
    return;
  }
}

function onEnded(message) {
  if (playingKey.value === message.key) playingKey.value = "";
  pump();
}

function onError(message) {
  failed.value.add(message.key);
  refreshSets();
  if (playingKey.value === message.key) playingKey.value = "";
  pump();
}

function playNow(message) {
  const element = audioEls.get(message.key);
  if (!element) return;
  if (playingKey.value === message.key) return; // already playing; the label shows ⏸
  manual.value.add(message.key);
  refreshSets();
  const played = element.play();
  if (played && typeof played.then === "function") {
    played
      .then(() => {
        blocked.value.delete(message.key);
        failed.value.delete(message.key);
        refreshSets();
        playingKey.value = message.key;
      })
      .catch(() => {
        failed.value.add(message.key);
        refreshSets();
      });
  }
}

function onToggle() {
  localStorage.setItem(LS_AUTOPLAY, autoVoice.value ? "1" : "0");
  if (autoVoice.value) pump();
}

/** One pointer gesture is enough to unlock audio playback for the page. */
function unlockOnGesture() {
  localStorage.setItem(LS_GESTURE, "1");
  pump();
}

async function send() {
  const text = draft.value.trim();
  if (!text || sending.value) return;
  sending.value = true;
  error.value = "";
  try {
    const response = await fetch("api/chat", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ text, ...(target.value !== "all" ? { target: target.value } : {}) }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      error.value = payload.error || `发送失败（${response.status}）`;
      return;
    }
    draft.value = "";
    await pull();
  } catch (failure) {
    error.value = `发送失败：${failure?.message || failure}`;
  } finally {
    sending.value = false;
  }
}

onMounted(async () => {
  window.addEventListener("pointerdown", unlockOnGesture, { once: true, capture: true });
  await pull();
  scrollDown();
  timer = setInterval(pull, POLL_INTERVAL_MS);
});

onBeforeUnmount(() => {
  if (timer) clearInterval(timer);
  window.removeEventListener("pointerdown", unlockOnGesture, { capture: true });
});
</script>

<template>
  <div class="chat">
    <div class="topRow">
      <label class="toggle">
        <input v-model="autoVoice" type="checkbox" @change="onToggle" />
        自动播放语音
      </label>
    </div>

    <div ref="list" class="list">
      <p v-if="messages.length === 0" class="empty">还没有消息。发一句，群里的节点都会收到。</p>
      <div
        v-for="message in messages"
        :key="message.key"
        class="msg"
        :class="{ mine: message.from === 'top' }"
      >
        <div class="bubbleWrap">
          <span class="who">{{ message.from }}</span>
          <div
            class="bubble"
            :class="{ clickable: message.voice }"
            @click="message.voice && playNow(message)"
          >{{ message.body }}</div>
          <audio
            v-if="message.voice"
            :ref="(element) => setAudio(message.key, element)"
            class="voiceAudio"
            :src="message.voice"
            preload="auto"
            @ended="onEnded(message)"
            @error="onError(message)"
          ></audio>
          <button
            v-if="showSpeaker(message)"
            class="speaker"
            :class="{ always: !message.historical }"
            type="button"
            :title="playingKey === message.key ? '播放中' : '播放语音'"
            @click.stop="playNow(message)"
          >
            {{ playingKey === message.key ? "⏸" : "🔊" }}
          </button>
        </div>
      </div>
    </div>

    <p v-if="error" class="error">{{ error }}</p>

    <form class="row" @submit.prevent="send">
      <select v-model="target" class="select" :disabled="sending" title="发给谁">
        <option value="all">发给全部</option>
        <option v-for="name in targets" :key="name" :value="name">{{ name }}</option>
      </select>
      <input
        v-model="draft"
        class="input"
        type="text"
        maxlength="4000"
        placeholder="说点什么；@名字 可只发给一台"
        :disabled="sending"
      />
      <button class="btn" type="submit" :disabled="sending || !draft.trim()">
        {{ sending ? "发送中…" : "发送" }}
      </button>
    </form>
    <p class="hint">左边选「发给全部」就是群发；选具体节点只发给它。</p>
  </div>
</template>

<style scoped>
.list {
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-height: 420px;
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

.hint {
  margin: 8px 0 0;
  color: var(--muted);
  font-size: 12px;
}

.footerRow {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
  cursor: pointer;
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

.voiceAudio {
  display: none;
}

.bubble.clickable {
  cursor: pointer;
}

.speaker {
  margin-top: 2px;
  padding: 0 6px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 12px;
  line-height: 20px;
  cursor: pointer;
  opacity: 0;
  transition: opacity 120ms ease;
}

.msg:hover .speaker,
.speaker.always {
  opacity: 1;
}

.speaker:hover {
  color: var(--fg);
  background: var(--hover);
}

.topRow {
  display: flex;
  justify-content: flex-end;
  padding: 0 4px 6px;
}

.row {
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

.select {
  flex: none;
  padding: 8px 6px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: transparent;
  color: var(--fg);
  font: inherit;
}

.select:focus {
  outline: 1px solid var(--fg);
  outline-offset: -1px;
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
  margin: 10px 0 0;
  color: var(--fg);
  border-left: 2px solid var(--fg);
  padding-left: 10px;
  font-size: 13px;
}
</style>
