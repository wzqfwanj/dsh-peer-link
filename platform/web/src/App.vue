<script setup>
import { nextTick, onBeforeUnmount, ref } from "vue";
import ChatPanel from "./components/ChatPanel.vue";
import InstallPrompt from "./components/InstallPrompt.vue";

const repo = "https://github.com/wzqfwanj/dsh-peer-link";

const adminOpen = ref(false);
const adminButton = ref(null);
const modalClose = ref(null);

function onKeydown(event) {
  if (event.key === "Escape") closeAdmin();
}

function openAdmin() {
  adminOpen.value = true;
  document.body.style.overflow = "hidden";
  document.addEventListener("keydown", onKeydown);
  nextTick(() => modalClose.value?.focus());
}

function closeAdmin() {
  if (!adminOpen.value) return;
  adminOpen.value = false;
  document.body.style.overflow = "";
  document.removeEventListener("keydown", onKeydown);
  nextTick(() => adminButton.value?.focus());
}

onBeforeUnmount(() => {
  document.removeEventListener("keydown", onKeydown);
  document.body.style.overflow = "";
});
</script>

<template>
  <main>
    <header class="nav">
      <div class="brand">
        <h1>对等通信</h1>
      </div>
      <nav class="navActions">
        <button ref="adminButton" class="navLink" type="button" @click="openAdmin">管理</button>
        <a class="gh" :href="repo" target="_blank" rel="noopener" title="GitHub 仓库" aria-label="GitHub 仓库">
          <svg viewBox="0 0 16 16" width="24" height="24" aria-hidden="true" fill="currentColor">
            <path
              d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 2 .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z"
            />
          </svg>
        </a>
      </nav>
    </header>

    <div class="content chatArea">
      <ChatPanel />
    </div>

    <Teleport to="body">
      <Transition name="modal">
        <div v-if="adminOpen" class="overlay" @click.self="closeAdmin">
          <div class="dialog" role="dialog" aria-modal="true" aria-labelledby="admin-title">
            <div class="dialogHead">
              <h2 id="admin-title">接入新机器</h2>
              <button ref="modalClose" class="closeBtn" type="button" aria-label="关闭" @click="closeAdmin">
                ×
              </button>
            </div>
            <InstallPrompt />
          </div>
        </div>
      </Transition>
    </Teleport>
  </main>
</template>

<style scoped>
/* ---------- navbar ---------- */
.nav {
  position: sticky;
  top: 0;
  z-index: 20;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 14px 0;
  border-bottom: 1px solid var(--line);
  background: var(--bg);
}

.brand {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}

.brand h1 {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
  letter-spacing: 0.2px;
  white-space: nowrap;
}

.navActions {
  flex: none;
  display: flex;
  align-items: center;
  gap: 14px;
}

.navLink {
  padding: 4px 6px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font: inherit;
  font-size: 14px;
  cursor: pointer;
  transition: color 120ms ease, background-color 120ms ease;
}

.navLink:hover,
.navLink:focus-visible {
  color: var(--fg);
  background: var(--hover);
  outline: none;
}

.gh {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border-radius: 6px;
  color: var(--muted);
  transition: color 120ms ease, background-color 120ms ease;
}

.gh:hover,
.gh:focus-visible {
  color: var(--fg);
  background: var(--hover);
  outline: none;
}

.gh svg {
  display: block;
  width: 24px;
  height: 24px;
}

/* ---------- content ---------- */
/* Fill the space below the sticky navbar (60px) minus the page's bottom padding
   (64px) and centre the chat panel in it; 124px = 60 + 64.
   The larger bottom padding lifts the optically centred panel by ~68px:
   flex centring splits the padding difference ((160 - 24) / 2). */
.chatArea {
  display: flex;
  justify-content: center;
  align-items: center;
  min-height: calc(100vh - 124px);
  min-height: calc(100dvh - 124px);
  padding-top: 24px;
  padding-bottom: 160px;
}

/* ---------- admin dialog ---------- */
.overlay {
  position: fixed;
  inset: 0;
  z-index: 100;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
  background: rgba(0, 0, 0, 0.55);
}

.dialog {
  width: min(420px, 92vw);
  max-height: 82vh;
  overflow: auto;
  padding: 16px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--bg);
  box-shadow: 0 24px 64px rgba(0, 0, 0, 0.45);
}

.dialogHead {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.dialogHead h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
}

.closeBtn {
  flex: none;
  width: 28px;
  height: 28px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
}

.closeBtn:hover,
.closeBtn:focus-visible {
  color: var(--fg);
  background: var(--hover);
  outline: none;
}

.dialog :deep(.install) {
  margin: 0;
}

.dialog :deep(.row) {
  margin: 0 0 10px;
}

.dialog :deep(pre) {
  max-height: 180px;
  overflow: auto;
  margin: 8px 0 0;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--hover);
  font-size: 12px;
  line-height: 1.5;
}

.dialog :deep(pre code) {
  padding: 0;
  background: transparent;
  font-size: 12px;
}

/* Transition: fade the overlay, nudge the card. */
.modal-enter-active,
.modal-leave-active {
  transition: opacity 140ms ease;
}

.modal-enter-active .dialog,
.modal-leave-active .dialog {
  transition: transform 140ms ease, opacity 140ms ease;
}

.modal-enter-from,
.modal-leave-to {
  opacity: 0;
}

.modal-enter-from .dialog,
.modal-leave-to .dialog {
  transform: translateY(6px) scale(0.98);
  opacity: 0;
}

@media (max-width: 640px) {
  .navActions {
    gap: 10px;
  }

  /* Not enough room to centre: go back to top-aligned with a small gap. */
  .chatArea {
    min-height: 0;
    align-items: flex-start;
    padding-top: 24px;
    padding-bottom: 0;
  }
}
</style>
