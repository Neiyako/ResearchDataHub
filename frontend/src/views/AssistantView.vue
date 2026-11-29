<script setup lang="ts">
// AI 助手页：Vue 只负责挂载点与页面骨架，聊天界面由官方 DeepSeek chat-demo
// 的 React 实现负责（见 docs/architecture/DEEPSEEK_CHAT_INTEGRATION.md）。
// 样式统一层在官方样式之后加载，确保配色与 RDH 工作台一致。
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { mountChat, unmountChat } from '../chat/vendor/main'
import '../chat/rdh-theme.css'

const host = ref<HTMLElement | null>(null)

onMounted(() => {
  if (host.value) {
    mountChat(host.value)
  }
})

onBeforeUnmount(() => {
  unmountChat()
})
</script>

<template>
  <div ref="host" class="chat-island rdh-chat-island" />
</template>

<style scoped>
.chat-island {
  position: relative;
  height: calc(100vh - 32px);
  min-height: 520px;
  border-radius: 12px;
  overflow: hidden;
  background: var(--surface);
  border: 1px solid var(--line);
}
</style>
