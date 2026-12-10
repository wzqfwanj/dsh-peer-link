<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";

const messages = ref([]);
const since = ref(0);
const draft = ref("");
const sending = ref(false);
const error = ref("");
const list = ref(null);

let timer = null;

function scrollDown() {
  nextTick(() => {
    if (list.value) list.value.scrollTop = list.value.scrollHeight;
  });
}

async function pull() {
  try {
    const response = await fetch(`api/chat?since=${since.value}`);
    if (!response.ok) return;
    const payload = await response.json();
    const incoming = payload.messages || [];
    if (incoming.length) {
      messages.value.push(...incoming);
      scrollDown();
    }
    if (typeof payload.index === "number") since.value = payload.index;
  } catch {
    // 网络抖动忽略，下一次轮询会补上
  }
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
      body: JSON.stringify({ text }),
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
  await pull();
  scrollDown();
  timer = setInterval(pull, 2500);
});

onBeforeUnmount(() => {
  if (timer) clearInterval(timer);
});
</script>

<template>
  <div class="chat">
    <div ref="list" class="list">
      <p v-if="messages.length === 0" class="empty">还没有消息。发一句，三个 peer 都会收到。</p>
      <div v-for="(message, index) in messages" :key="index" class="msg" :class="{ mine: message.from === 'web' }">
        <span class="who">{{ message.from === "top" ? "我（top）" : message.from }}</span>
        <span class="text">{{ message.text }}</span>
      </div>
    </div>

    <p v-if="error" class="error">{{ error }}</p>

    <form class="row" @submit.prevent="send">
      <input
        v-model="draft"
        class="input"
        type="text"
        maxlength="4000"
        placeholder="以 top 的身份说点什么；@local / @laptop 可只发给一台"
        :disabled="sending"
      />
      <button class="btn" type="submit" :disabled="sending || !draft.trim()">
        {{ sending ? "发送中…" : "发送" }}
      </button>
    </form>
    <p class="hint">你在这里说的话，对端看到的是 [peer:top]；不加 @ 就发给全部。</p>
  </div>
</template>

<style scoped>
.list {
  max-height: 360px;
  overflow-y: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 8px 12px;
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

.msg {
  display: flex;
  gap: 10px;
  padding: 7px 0;
  border-bottom: 1px solid var(--line);
  font-size: 13px;
  line-height: 1.6;
}

.msg:last-child {
  border-bottom: none;
}

.who {
  flex: none;
  min-width: 56px;
  color: var(--muted);
  font-size: 12px;
}

.mine .who {
  color: var(--fg);
}

.text {
  min-width: 0;
  white-space: pre-wrap;
  word-break: break-word;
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
