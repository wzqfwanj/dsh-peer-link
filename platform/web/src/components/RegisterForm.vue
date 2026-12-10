<script setup>
import { ref } from "vue";

const busy = ref(false);
const error = ref("");
const result = ref(null);

async function generate() {
  error.value = "";
  result.value = null;
  busy.value = true;
  try {
    const response = await fetch("api/register", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: "{}",
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      error.value = payload.error || `生成失败（${response.status}）`;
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
  <div class="generate">
    <button class="btn" type="button" :disabled="busy" @click="generate">
      {{ busy ? "生成中…" : "生成这台电脑的配置" }}
    </button>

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
.generate {
  margin: 14px 0;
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
  margin: 14px 0 0;
  color: var(--fg);
  border-left: 2px solid var(--fg);
  padding-left: 10px;
}

.result {
  margin-top: 14px;
}

.result code {
  word-break: break-all;
}
</style>
