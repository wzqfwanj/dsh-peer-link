<script setup>
import { ref } from "vue";

const name = ref("");
const busy = ref(false);
const error = ref("");
const prompt = ref("");
const copied = ref(false);

async function generate() {
  error.value = "";
  prompt.value = "";
  if (!name.value.trim()) {
    error.value = "先给这台机器起个名字";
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
      error.value = payload.error || `生成失败（${response.status}）`;
      return;
    }
    prompt.value = payload.prompt || "";
  } catch (failure) {
    error.value = `请求失败：${failure?.message || failure}`;
  } finally {
    busy.value = false;
  }
}

async function copy() {
  try {
    await navigator.clipboard.writeText(prompt.value);
    copied.value = true;
    setTimeout(() => {
      copied.value = false;
    }, 1500);
  } catch {
    error.value = "浏览器不允许自动复制，请手动全选复制";
  }
}
</script>

<template>
  <div class="install">
    <form class="row" @submit.prevent="generate">
      <input
        v-model="name"
        class="input"
        type="text"
        maxlength="24"
        placeholder="先给这台机器起个名字，例如 office-pc"
        :disabled="busy"
      />
      <button class="btn" type="submit" :disabled="busy">
        {{ busy ? "生成中…" : "生成安装提示词" }}
      </button>
    </form>
    <p class="hint">小写字母、数字和短横线，3–24 个字符；名字只用于对端识别。</p>

    <p v-if="error" class="error">{{ error }}</p>

    <div v-if="prompt">
      <div class="bar">
        <span class="hint">把下面整段复制给你的 DSH</span>
        <button class="btn small" type="button" @click="copy">
          {{ copied ? "已复制" : "复制" }}
        </button>
      </div>
      <pre><code>{{ prompt }}</code></pre>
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

.btn.small {
  padding: 4px 12px;
  font-size: 12px;
}

.hint {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}

.bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin: 20px 0 8px;
}

.error {
  margin: 14px 0 0;
  color: var(--fg);
  border-left: 2px solid var(--fg);
  padding-left: 10px;
}
</style>
