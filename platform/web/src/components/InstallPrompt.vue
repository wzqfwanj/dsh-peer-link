<script setup>
import { computed, ref } from "vue";

const name = ref("");
const prompt = ref("");
const busy = ref(false);
const copying = ref(false);
const error = ref("");

const generated = computed(() => prompt.value !== "");

async function generate() {
  const value = name.value.trim();
  if (!value) {
    error.value = "先给这台机器起个名字";
    return;
  }
  busy.value = true;
  error.value = "";
  try {
    const response = await fetch("api/register", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ name: value }),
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
  } catch {
    error.value = "浏览器不允许自动复制，请手动全选复制";
    return;
  }
  error.value = "";
  copying.value = true;
  setTimeout(() => {
    copying.value = false;
    // Back to the name input; the button becomes 生成 again for a retry.
    prompt.value = "";
  }, 1500);
}

function act() {
  if (busy.value || copying.value) return;
  if (generated.value) copy();
  else generate();
}
</script>

<template>
  <div class="install">
    <form class="row" @submit.prevent="act">
      <input
        v-if="!generated"
        v-model="name"
        class="input"
        type="text"
        maxlength="24"
        placeholder="先给这台机器起个名字，例如 office-pc"
        :disabled="busy"
      />
      <input
        v-else
        class="input readonly"
        type="text"
        :value="prompt"
        :title="prompt"
        readonly
        aria-label="安装提示词（悬停查看全文）"
      />
      <button class="btn" type="button" :disabled="busy || copying" @click="act">
        {{ busy ? "生成中…" : copying ? "已复制" : generated ? "复制" : "生成" }}
      </button>
    </form>

    <p v-if="error" class="error">{{ error }}</p>
  </div>
</template>

<style scoped>
.row {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin: 0;
}

/* The dialog card is surface-2; the field sits one layer below it. */
.input {
  flex: 1 1 200px;
  min-width: 0;
  padding: 9px 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius-input);
  background: var(--surface-1);
  color: var(--text-primary);
  font: inherit;
  transition: border-color var(--ease), box-shadow var(--ease);
}

.input.readonly {
  background: var(--bg);
  color: var(--text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  cursor: default;
}

.input::placeholder {
  color: var(--text-muted);
}

.input:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}

/* Primary button: accent fill with a dark label. */
.btn {
  padding: 9px 20px;
  border: 1px solid transparent;
  border-radius: var(--radius-button);
  background: var(--accent);
  color: var(--accent-contrast);
  font: inherit;
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
  transition: filter var(--ease), background-color var(--ease), color var(--ease);
}

.btn:hover:not(:disabled) {
  filter: brightness(1.07);
}

.btn:active:not(:disabled) {
  filter: brightness(0.95);
}

.btn:disabled {
  border-color: var(--border);
  background: var(--surface-3);
  color: var(--text-muted);
  cursor: default;
}

.error {
  margin: 10px 0 0;
  color: var(--text-primary);
  border-left: 2px solid var(--accent);
  padding-left: 10px;
  font-size: 13px;
}
</style>
