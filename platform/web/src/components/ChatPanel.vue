<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";

const messages = ref([]);
const since = ref(0);
const draft = ref("");
const sending = ref(false);
const error = ref("");
const list = ref(null);
const targets = ref([]);
const target = ref("all");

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
    if (Array.isArray(payload.targets)) targets.value = payload.targets;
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
      <p v-if="messages.length === 0" class="empty">还没有消息。发一句，群里的节点都会收到。</p>
      <div
        v-for="(message, index) in messages"
        :key="index"
        class="msg"
        :class="{ mine: message.from === 'top' }"
      >
        <div class="bubbleWrap">
          <span class="who">{{ message.from }}</span>
          <div class="bubble">{{ message.text }}</div>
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

.hint {
  margin: 8px 0 0;
  color: var(--muted);
  font-size: 12px;
}

.error {
  margin: 10px 0 0;
  color: var(--fg);
  border-left: 2px solid var(--fg);
  padding-left: 10px;
  font-size: 13px;
}
</style>
