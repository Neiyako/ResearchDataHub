<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api, formatBytes, formatDuration, formatRate } from '../api'
import type { DashboardResponse } from '../types'

const data = ref<DashboardResponse | null>(null)
const error = ref<string | null>(null)
let timer: number | undefined

async function load() {
  try {
    data.value = await api.dashboard()
    error.value = null
  } catch (err) {
    error.value = (err as Error).message
  }
}

onMounted(() => {
  load()
  timer = window.setInterval(load, 3000)
})
onBeforeUnmount(() => window.clearInterval(timer))

const downloads = computed(() => data.value?.downloads)
const storage = computed(() => data.value?.storage)
const progress = computed(() => {
  const snapshot = downloads.value
  if (!snapshot || !snapshot.expected_bytes) return 0
  return Math.min(100, (snapshot.completed_bytes / snapshot.expected_bytes) * 100)
})

const sourceSummary = computed(() => {
  const items = data.value?.sources ?? []
  return {
    total: items.length,
    healthy: items.filter((item) => !item.paused && !item.circuit_open && item.health === 'HEALTHY').length,
    paused: items.filter((item) => item.paused).length,
    issues: items.filter((item) => item.circuit_open || item.health === 'DEGRADED').length
  }
})

function healthClass(state: string, paused: boolean, circuit: boolean) {
  if (paused) return 'muted'
  if (circuit) return 'err'
  if (state === 'HEALTHY') return 'ok'
  if (state === 'DEGRADED') return 'warn'
  return 'muted'
}

function healthLabel(state: string, paused: boolean, circuit: boolean) {
  if (paused) return '已暂停'
  if (circuit) return '熔断中'
  if (state === 'HEALTHY') return '正常'
  if (state === 'DEGRADED') return '有失败'
  return '未运行'
}

function statusClass(status: string) {
  if (status === 'COMPLETED') return 'ok'
  if (status === 'COMPLETED_WITH_ISSUES') return 'warn'
  if (status === 'FAILED') return 'err'
  if (status === 'RUNNING') return 'info'
  return 'muted'
}
</script>

<template>
  <div class="page-head">
    <div>
      <h1>首页</h1>
      <div class="sub">下载在本地数据库里排队与推进，关掉浏览器也不会中断。</div>
    </div>
    <div class="row">
      <RouterLink to="/assistant" class="btn primary">描述数据需求 →</RouterLink>
      <button class="btn ghost" @click="load">刷新</button>
    </div>
  </div>

  <div v-if="error" class="notice err" style="margin-bottom: 16px">{{ error }}</div>

  <div class="grid cols-4">
    <div class="card">
      <div class="metric">
        <span class="label">正在下载</span>
        <span class="value">{{ downloads?.counts.RUNNING ?? 0 }}</span>
        <span class="hint">{{ downloads?.active_workers ?? 0 }} 个 worker</span>
      </div>
    </div>
    <div class="card">
      <div class="metric">
        <span class="label">当前速度</span>
        <span class="value">{{ formatRate(downloads?.throughput_bps) }}</span>
        <span class="hint">15 秒实测窗口</span>
      </div>
    </div>
    <div class="card">
      <div class="metric">
        <span class="label">已完成任务</span>
        <span class="value">{{ downloads?.completed_tasks ?? 0 }}</span>
        <span class="hint">{{ downloads?.completed_files ?? 0 }} 个文件</span>
      </div>
    </div>
    <div class="card">
      <div class="metric">
        <span class="label">失败 / 隔离</span>
        <span class="value">{{ downloads?.failed_tasks ?? 0 }} / {{ downloads?.quarantined_tasks ?? 0 }}</span>
        <span class="hint">失败的文件不会静默算作完成</span>
      </div>
    </div>
  </div>

  <div class="grid cols-3" style="margin-top: 14px">
    <div class="card">
      <div class="metric">
        <span class="label">已下载</span>
        <span class="value">{{ formatBytes(downloads?.completed_bytes) }}</span>
        <span class="hint">预估总量 {{ formatBytes(downloads?.expected_bytes) }}</span>
      </div>
      <div class="bar" style="margin-top: 10px"><span :style="{ width: `${progress}%` }" /></div>
    </div>
    <div class="card">
      <div class="metric">
        <span class="label">预计剩余</span>
        <span class="value">{{ formatDuration(downloads?.eta_seconds) }}</span>
        <span class="hint">{{ downloads?.eta_seconds ? '按当前实测速度估算' : '速度或总量不足，暂不估算' }}</span>
      </div>
    </div>
    <div class="card">
      <div class="metric">
        <span class="label">存储</span>
        <span class="value">{{ formatBytes(storage?.free_bytes) }}</span>
        <span class="mono small">{{ storage?.root }}</span>
      </div>
    </div>
  </div>

  <div class="grid cols-2" style="margin-top: 14px">
    <section class="card">
      <div class="card-head">
        <h2>最近任务</h2>
        <RouterLink to="/downloads" class="small">全部下载 →</RouterLink>
      </div>
      <div v-if="!data?.views.length" class="empty">还没有下载任务。用 AI 助手描述需求即可开始。</div>
      <table v-else>
        <thead><tr><th>任务</th><th>状态</th><th class="num">文件</th></tr></thead>
        <tbody>
          <tr v-for="view in data.views" :key="view.view_id">
            <td>
              <RouterLink :to="`/downloads/${encodeURIComponent(view.view_id)}`">{{ view.title }}</RouterLink>
              <div class="small muted">{{ view.source_ids.join(', ') || '—' }}</div>
            </td>
            <td><span class="badge" :class="statusClass(view.status)">{{ view.status_label }}</span></td>
            <td class="num">{{ view.completed_files }} / {{ view.total_files }}</td>
          </tr>
        </tbody>
      </table>
    </section>

    <section class="card">
      <div class="card-head">
        <h2>数据源状态</h2>
        <RouterLink to="/sources" class="small">管理 →</RouterLink>
      </div>
      <div class="small muted" style="margin-bottom: 8px">
        正常 {{ sourceSummary.healthy }} · 有失败 {{ sourceSummary.issues }} · 已暂停 {{ sourceSummary.paused }}
      </div>
      <div v-if="!data?.sources.length" class="empty">
        数据源配置{{ data?.sources_ready ? '已加载但尚无任务' : '未就绪' }}。
        <div v-if="data?.sources_error" class="small muted">{{ data.sources_error }}</div>
      </div>
      <table v-else>
        <thead><tr><th>数据源</th><th>状态</th><th class="num">队列</th></tr></thead>
        <tbody>
          <tr v-for="item in data.sources" :key="item.source_id">
            <td>{{ item.display_name }}<div class="mono small muted">{{ item.source_id }}</div></td>
            <td>
              <span class="badge" :class="healthClass(item.health, item.paused, item.circuit_open)">
                {{ healthLabel(item.health, item.paused, item.circuit_open) }}
              </span>
            </td>
            <td class="num">{{ item.queue_length }}</td>
          </tr>
        </tbody>
      </table>
    </section>
  </div>

  <section class="card" style="margin-top: 14px">
    <div class="card-head">
      <h2>最近作业</h2>
      <RouterLink to="/downloads" class="small">下载中心 →</RouterLink>
    </div>
    <div v-if="!data?.jobs.length" class="empty">没有执行作业。确认计划后会自动开始。</div>
    <table v-else>
      <thead><tr><th>作业</th><th>计划</th><th>状态</th><th>更新时间</th></tr></thead>
      <tbody>
        <tr v-for="job in data.jobs" :key="job.job_id">
          <td class="mono small">{{ job.job_id }}</td>
          <td><RouterLink :to="`/plans/${job.plan_id}`">{{ job.plan_id }}</RouterLink> v{{ job.plan_version }}</td>
          <td>
            <span class="badge" :class="job.state === 'COMPLETED' ? 'ok' : job.state === 'FAILED' ? 'err' : 'info'">
              {{ job.state }}
            </span>
            <div v-if="job.error" class="small muted">{{ job.error }}</div>
          </td>
          <td class="mono small">{{ new Date(job.updated_at).toLocaleString() }}</td>
        </tr>
      </tbody>
    </table>
  </section>
</template>
