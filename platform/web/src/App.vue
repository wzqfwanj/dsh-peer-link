<script setup>
import ChatPanel from "./components/ChatPanel.vue";
import InstallPrompt from "./components/InstallPrompt.vue";
</script>

<template>
  <main>
    <header class="head">
      <div>
        <h1>对等通信</h1>
        <p class="sub">两台 DSH 装同一插件后平等收发消息。</p>
      </div>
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
        插件源码：<a href="https://github.com/wzqfwanj/dsh-peer-link">github.com/wzqfwanj/dsh-peer-link</a>。
        消息走 <code>hub.wkeeli.cn</code> 中继，两端都只出站；对端会话没有执行能力，只能收发消息。
      </p>
    </div>
  </main>
</template>

<style scoped>
.note {
  margin-top: 32px;
  color: var(--muted);
  font-size: 12px;
}
</style>
