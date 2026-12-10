<script setup>
import { ref } from "vue";

const name = ref("");
const busy = ref(false);
const error = ref("");
const result = ref(null);

async function submit() {
  error.value = "";
  result.value = null;
  if (!name.value.trim()) {
    error.value = "请先填一个名字";
    return;
  }
  busy.value = true;
  try {
    const response = await fetch("api/register", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ name: name.value.trim() }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      error.value = payload.error || `注册失败（${response.status}）`;
      return;
    }
    result.value = payload;
  } catch (failure) {
    error.value = `请求失败：${failure?.message || failure}`;
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="register">
    <form class="row" @submit.prevent="submit">
      <input
        v-model="name"
        class="input"
        type="text"
        maxlength="24"
        placeholder="给这台电脑起个名字，例如 office-pc"
        :disabled="busy"
      />
      <button class="btn" type="submit" :disabled="busy">
        {{ busy ? "注册中…" : "注册" }}
      </button>
    </form>
    <p class="hint">只能是小写字母、数字和短横线，3–24 个字符；注册后立刻生效。</p>

    <p v-if="error" class="error">{{ error }}</p>

    <div v-if="result" class="result">
      <p>
        peer id：<code>{{ result.peer }}</code>，token 只显示这一次。
      </p>
      <pre><code>{{ result.snippet }}</code></pre>
    </div>
  </div>
</template>

<style scoped>
.row {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  margin: 14px 0 8px;
}

.input {
  flex: 1 1 220px;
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

.hint {
  margin: 0 0 14px;
  color: var(--muted);
  font-size: 12px;
}

.error {
  margin: 0 0 14px;
  color: var(--fg);
  border-left: 2px solid var(--fg);
  padding-left: 10px;
}

.result {
  margin-top: 8px;
}

.result code {
  word-break: break-all;
}
</style>
