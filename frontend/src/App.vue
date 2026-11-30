<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from './api'

const health = ref<string>('连接中…')
const version = ref('')

onMounted(async () => {
  try {
    const result = await api.health()
    version.value = result.version
    health.value = '后端已连接'
  } catch (error) {
    health.value = `后端未连接：${(error as Error).message}`
  }
})
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar">
      <div class="brand">
        <strong>ResearchDataHub</strong>
        <span>下载中心</span>
      </div>
      <div class="nav-sep">工作台</div>
      <RouterLink class="nav-link" to="/downloads">下载中心</RouterLink>
      <RouterLink class="nav-link" to="/system">Agent 集成</RouterLink>
      <div style="margin-top: auto; padding: 10px">
        <div class="small muted">{{ health }}</div>
        <div v-if="version" class="small muted mono">v{{ version }}</div>
      </div>
    </aside>

    <main class="main">
      <RouterView />
    </main>
  </div>
</template>
