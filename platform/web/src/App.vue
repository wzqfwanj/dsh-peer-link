<script setup>
import ChatPanel from "./components/ChatPanel.vue";
import InstallPrompt from "./components/InstallPrompt.vue";

const repo = "https://github.com/wzqfwanj/dsh-peer-link";
</script>

<template>
  <main>
    <header class="head">
      <div class="headText">
        <h1>dsh-peer-link</h1>
        <p class="sub">两台 DSH 装同一插件后平等收发消息（对等通信插件）。</p>
      </div>
      <a class="gh" :href="repo" target="_blank" rel="noopener" title="GitHub 仓库" aria-label="GitHub 仓库">
        <svg viewBox="0 0 16 16" width="24" height="24" aria-hidden="true" fill="currentColor">
          <path
            d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 2 .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z"
          />
        </svg>
      </a>
    </header>

    <div class="content">
      <h2>群聊</h2>
      <p>你在这里说的话，以 <code>top</code>（群主）的身份发给对端；对端的回复也回到这里。</p>
      <ChatPanel />

      <h2>接入新机器</h2>
      <p>
        给这台机器起个名字，生成一段安装提示词；把它整段复制给你的 DSH，
        它会自己装好插件、写好配置并连上中继。
      </p>

      <InstallPrompt />

      <p class="note">
        插件源码：<a :href="repo">github.com/wzqfwanj/dsh-peer-link</a>。
        消息走 <code>hub.wkeeli.cn</code> 中继，两端都只出站；对端会话没有执行能力，只能收发消息。
      </p>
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

.note {
  margin-top: 32px;
  color: var(--muted);
  font-size: 12px;
}
</style>
