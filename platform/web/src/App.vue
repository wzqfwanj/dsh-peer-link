<script setup>
import RegisterForm from "./components/RegisterForm.vue";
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
      <p><a href="downloads/dsh-peer-link.zip">下载插件 dsh-peer-link.zip</a></p>

      <RegisterForm />

      <p class="note">
        把生成的配置粘进 DSH 的 <code>cordis.patch.yml</code>，保存即生效。消息走
        <code>hub.wkeeli.cn</code> 中继，两端都只出站；对端会话没有执行能力，只能收发消息。
      </p>
    </div>
  </main>
</template>

<style scoped>
.note {
  margin-top: 28px;
  color: var(--muted);
  font-size: 12px;
}
</style>
