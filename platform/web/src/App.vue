<script setup>
import ChatPanel from "./components/ChatPanel.vue";
import InstallPrompt from "./components/InstallPrompt.vue";

const repo = "https://github.com/wzqfwanj/dsh-peer-link";
</script>

<template>
  <main>
    <header class="head">
      <div class="headText">
        <h1>对等通信</h1>
        <p class="sub">两台 DSH 装同一插件，即可平等收发消息。</p>
      </div>
      <a class="gh" :href="repo" target="_blank" rel="noopener" title="GitHub 仓库" aria-label="GitHub 仓库">
        <svg viewBox="0 0 16 16" width="24" height="24" aria-hidden="true" fill="currentColor">
          <path
            d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 2 .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z"
          />
        </svg>
      </a>
    </header>

    <div class="content layout">
      <section class="chatCol">
        <h2>聊天</h2>
        <p>你在这里以 <code>top</code> 的身份和选中的节点对话；切换顶部标签选择对象，回复也回到这里。</p>
        <ChatPanel />
      </section>

      <aside class="sideCol">
        <section class="card">
          <h2>接入新机器</h2>
          <InstallPrompt />
        </section>
      </aside>
    </div>
  </main>
</template>

<style scoped>
.head {
  position: sticky;
  top: 0;
  z-index: 5;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 28px;
  padding: 12px 0 10px;
  background: var(--bg);
}

.headText {
  min-width: 0;
}

.gh {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  margin-top: 2px;
  border-radius: 6px;
  color: var(--muted);
  transition: color 120ms ease, background-color 120ms ease;
}

.gh:hover {
  color: var(--fg);
  background: var(--hover);
}

.gh svg {
  display: block;
  width: 24px;
  height: 24px;
}

/* Two columns: chat on the left, the join card as a right sidebar. */
.layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 260px;
  gap: 24px;
  align-items: start;
}

.chatCol {
  min-width: 0;
}

.sideCol {
  min-width: 0;
  position: sticky;
  top: 96px;
}

.card {
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: rgba(255, 255, 255, 0.03);
}

.card h2 {
  margin: 0 0 8px;
  font-size: 14px;
}

/* The card is narrow: stack the controls, keep fixed control heights. */
.sideCol :deep(.install) {
  margin: 0;
}

.sideCol :deep(.row) {
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
  margin: 0 0 8px;
}

.sideCol :deep(.input) {
  flex: none;
  width: 100%;
  height: 36px;
  box-sizing: border-box;
  padding: 0 10px;
}

.sideCol :deep(.row .btn) {
  width: 100%;
  height: 36px;
  padding: 0 12px;
  font-size: 13px;
}

.sideCol :deep(.bar) {
  flex-wrap: wrap;
  margin: 10px 0 6px;
}

.sideCol :deep(pre) {
  max-height: 120px;
  overflow: auto;
  margin: 0;
  padding: 8px 10px;
  font-size: 12px;
}

.sideCol :deep(pre code) {
  font-size: 12px;
}

@media (max-width: 899px) {
  .layout {
    grid-template-columns: minmax(0, 1fr);
    gap: 28px;
  }

  .sideCol {
    position: static;
  }
}
</style>
