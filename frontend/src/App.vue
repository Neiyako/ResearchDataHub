<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from './api'
import FirstRunWizard from './components/FirstRunWizard.vue'

const nav = [
  { to: '/', label: '首页', group: '工作台' },
  { to: '/downloads', label: '下载中心', group: '工作台' },
  { to: '/assistant', label: 'AI 助手', group: '工作台' },
  { to: '/connections', label: '凭据与连接', group: '配置' },
  { to: '/sources', label: '数据源', group: '配置' },
  { to: '/settings', label: '设置', group: '配置' }
]

const health = ref<string>('连接中…')
const sourcesWarning = ref<string | null>(null)
const version = ref('')

onMounted(async () => {
  try {
    const result = await api.health()
    version.value = result.version
    health.value = '后端已连接'
    const sources = await api.sources()
    sourcesWarning.value = sources.ready ? null : sources.error
  } catch (error) {
    health.value = `后端未连接：${(error as Error).message}`
  }
})

const groups = ['工作台', '执行', '配置']
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar">
      <div class="brand">
        <strong>ResearchDataHub</strong>
        <span>AI plans · RDH executes</span>
      </div>
      <template v-for="group in groups" :key="group">
        <div class="nav-sep">{{ group }}</div>
        <RouterLink
          v-for="item in nav.filter((entry) => entry.group === group)"
          :key="item.to"
          class="nav-link"
          :to="item.to"
        >
          {{ item.label }}
        </RouterLink>
      </template>
      <div style="margin-top: auto; padding: 10px">
        <div class="small muted">{{ health }}</div>
        <div v-if="version" class="small muted mono">v{{ version }}</div>
      </div>
    </aside>

    <main class="main">
      <div v-if="sourcesWarning" class="notice warn" style="margin-bottom: 16px">
        数据源配置未就绪：{{ sourcesWarning }}。规划与执行接口会返回明确错误；查看「数据源」了解修复方式。
      </div>
      <RouterView />
    </main>

    <!-- 首次启动向导：未完成时自动出现，可跳过，状态实时取自后端。 -->
    <FirstRunWizard />
  </div>
</template>
