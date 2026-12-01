<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, formatBytes, formatDuration, formatRate, openDownloadSocket } from '../api'
import type {
  DbasImportRecord,
  DbasStatus,
  LiveTaskState,
  ProgressEvent,
  SnapshotFrame,
  ViewDetail
} from '../types'

const route = useRoute()
const router = useRouter()
const detail = ref<ViewDetail | null>(null)
const error = ref<string | null>(null)
const flash = ref<string | null>(null)
const busy = ref(false)
const showAdvanced = ref(false)
const keyword = ref('')
const dbas = ref<DbasStatus | null>(null)
const imports = ref<DbasImportRecord[]>([])
const liveTasks = ref<Record<string, LiveTaskState>>({})
const socketState = ref('连接中…')

let socket: WebSocket | null = null
let reconnectTimer: number | undefined
let reconnectAttempt = 0
let lastSeq = 0
let reloadTimer: number | undefined
const seenEvents = new Set<string>()

const viewId = computed(() => String(route.params.viewId ?? ''))

async function load() {
  error.value = null
  try {
    detail.value = await api.downloadView(viewId.value)
    await loadDbas()
  } catch (err) {
    error.value = (err as Error).message
  }
}

async function loadDbas() {
  try {
    dbas.value = await api.dbasStatus(false)
    imports.value = (await api.dbasImports(viewId.value)).imports
    if (!dbasDataset.value) {
      dbasDataset.value =
        dbas.value.settings.dataset_id ?? detail.value?.view.dataset_id ?? ''
    }
    if (dbas.value.settings.mode === 'copy') dbasMode.value = 'copy'
  } catch (err) {
    dbas.value = null
    imports.value = []
    // DBAS 故障不影响下载任务详情；只显示集成不可用。
    console.warn('DBAS status unavailable', err)
  }
}

function scheduleReload() {
  if (reloadTimer) window.clearTimeout(reloadTimer)
  reloadTimer = window.setTimeout(() => {
    void load()
  }, 300)
}

function applyEvent(event: ProgressEvent) {
  if (event.sequence <= lastSeq || seenEvents.has(event.event_id)) return
  seenEvents.add(event.event_id)
  lastSeq = event.sequence
  const currentView = detail.value?.view
  if (!currentView || !event.task_id) return
  const matches =
    (event.request_id && currentView.request_ids.includes(event.request_id)) ||
    event.plan_id === currentView.view_id
  if (!matches) return
  if (
    event.event_type === 'task.progress' ||
    event.event_type === 'task.speed.updated' ||
    event.event_type === 'task.started'
  ) {
    const payload = event.payload as unknown as LiveTaskState
    liveTasks.value = {
      ...liveTasks.value,
      [event.task_id]: {
        ...(liveTasks.value[event.task_id] ?? payload),
        ...payload,
        task_id: event.task_id,
        source_id: event.source_id ?? payload.source_id
      }
    }
  } else if (
    event.event_type === 'task.completed' ||
    event.event_type === 'task.failed' ||
    event.event_type === 'task.cancelled' ||
    event.event_type === 'task.file.failed'
  ) {
    const next = { ...liveTasks.value }
    delete next[event.task_id]
    liveTasks.value = next
    scheduleReload()
  } else if (event.event_type === 'task.validation.started') {
    const current = liveTasks.value[event.task_id]
    if (current) liveTasks.value = { ...liveTasks.value, [event.task_id]: { ...current, phase: 'validation' } }
  } else if (event.event_type.startsWith('dbas.')) {
    void loadDbas()
  }
}

function applyFrame(frame: SnapshotFrame) {
  if (frame.type === 'snapshot') {
    liveTasks.value = frame.live ?? {}
    lastSeq = frame.seq
    seenEvents.clear()
  } else if (frame.type === 'events') {
    for (const event of [...frame.events].sort((a, b) => a.sequence - b.sequence)) applyEvent(event)
  } else if (frame.type === 'heartbeat' && frame.seq > lastSeq) {
    lastSeq = frame.seq
  }
}

function connect() {
  socket = openDownloadSocket(applyFrame, undefined, lastSeq)
  socket.onopen = () => {
    reconnectAttempt = 0
    socketState.value = '实时连接'
  }
  socket.onclose = () => {
    socketState.value = '已断开，重连中…'
    reconnectTimer = window.setTimeout(connect, Math.min(1000 * 2 ** reconnectAttempt++, 10000))
  }
  socket.onerror = () => (socketState.value = '连接错误')
}

onMounted(() => {
  void load()
  connect()
})
onBeforeUnmount(() => {
  window.clearTimeout(reconnectTimer)
  if (reloadTimer) window.clearTimeout(reloadTimer)
  socket?.close()
})

const view = computed(() => detail.value?.view ?? null)

const plan = computed(() => (detail.value?.plan ?? null) as Record<string, any> | null)
const selectedRoute = computed(() => {
  const routes = plan.value?.routes as Array<Record<string, unknown>> | undefined
  return routes?.find((item) => item.selected) ?? null
})

const failedTasks = computed(() =>
  (detail.value?.tasks ?? []).filter((task) => task.state === 'FAILED' || task.state === 'QUARANTINED')
)

const filteredFiles = computed(() => {
  const needle = keyword.value.trim().toLowerCase()
  const files = detail.value?.files ?? []
  if (!needle) return files
  return files.filter((file) => file.local_path.toLowerCase().includes(needle))
})

const progress = computed(() => {
  if (!view.value) return 0
  if (liveAggregate.value && liveAggregate.value.expected > 0) {
    return Math.min(100, Math.round((liveAggregate.value.bytes / liveAggregate.value.expected) * 100))
  }
  const total = view.value.total_files || view.value.task_count || 0
  if (!total) return 0
  return Math.min(100, Math.round((view.value.completed_files / total) * 100))
})

const liveAggregate = computed(() => {
  const tasks = Object.values(liveTasks.value)
  if (!tasks.length) return null
  let bytes = 0
  let expected = 0
  let speed = 0
  let active = 0
  const bySource = new Map<string, number>()
  for (const task of tasks) {
    bytes += Number(task.bytes_written ?? 0)
    expected += Number(task.expected_bytes ?? 0)
    speed += Number(task.speed_bps ?? 0)
    if (task.phase === 'download') active += 1
    const key = task.source_id ?? 'unknown'
    bySource.set(key, (bySource.get(key) ?? 0) + Number(task.speed_bps ?? 0))
  }
  const eta = expected > 0 && speed > 0 ? Math.max(0, (expected - bytes) / speed) : null
  return {
    bytes,
    expected,
    speed,
    active,
    eta,
    sources: [...bySource.entries()].map(([id, value]) => ({ id, speed: value }))
  }
})

const displayBytes = computed(() => liveAggregate.value?.bytes ?? view.value?.completed_bytes ?? 0)
const displayTotal = computed(() => {
  const liveTotal = liveAggregate.value?.expected ?? 0
  return liveTotal > 0 ? liveTotal : view.value?.total_bytes ?? 0
})
const displaySpeed = computed(() => liveAggregate.value?.speed || view.value?.throughput_bps || 0)
const displayEta = computed(() => liveAggregate.value?.eta ?? null)

// ------------------------------------------------------------------ DBAS
const dbasDataset = ref('')
const dbasMode = ref<'reference' | 'copy'>('reference')
const latestImport = computed(() => imports.value[0] ?? null)

const dbasStateLabels: Record<string, string> = {
  EXPORT_READY: '清单已生成',
  IMPORT_REQUESTED: '等待 DBAS',
  IMPORTING: '导入中',
  IMPORT_VALIDATING: 'DBAS 校验中',
  REGISTERED: '已登记',
  IMPORT_FAILED: '导入失败（可重试）',
  NEEDS_ATTENTION: '需要人工处理'
}

function dbasStateClass(state: string | undefined): string {
  if (state === 'REGISTERED') return 'ok'
  if (state === 'NEEDS_ATTENTION' || state === 'IMPORT_FAILED') return 'err'
  if (state === 'IMPORTING' || state === 'IMPORT_VALIDATING') return 'info'
  return 'warn'
}

async function exportManifest() {
  await withBusy(async () => {
    const result = await api.exportToDbas(viewId.value, {
      mode: dbasMode.value,
      dataset_id: dbasDataset.value.trim() || undefined
    })
    flash.value = `已生成导出清单 ${result.manifest.manifest_id}（${result.manifest.files} 个文件），尚未提交 DBAS。`
    await loadDbas()
  })
}

async function sendManifest() {
  await withBusy(async () => {
    const result = await api.sendToDbas(viewId.value, {
      mode: dbasMode.value,
      dataset_id: dbasDataset.value.trim() || undefined
    })
    const state = result.import?.state
    flash.value =
      state === 'REGISTERED'
        ? `已在 DBAS 登记数据集 ${result.import?.remote_dataset_id ?? ''}。`
        : `导入请求已保存（${dbasStateLabels[state ?? ''] ?? state ?? '等待中'}）；DBAS 恢复后可重试。`
    await loadDbas()
  })
}

async function retryImport(importId: string) {
  await withBusy(async () => {
    const result = await api.retryDbasImport(importId)
    flash.value = `重试结果：${String(result.result.status ?? 'unknown')}`
    await loadDbas()
  })
}

async function syncImports() {
  await withBusy(async () => {
    const result = await api.syncDbas()
    flash.value = `已尝试 ${result.attempted} 条待处理交接。`
    await loadDbas()
  })
}

async function withBusy(action: () => Promise<void>) {
  busy.value = true
  error.value = null
  try {
    await action()
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

async function revalidate() {
  await withBusy(async () => {
    const result = await api.revalidateView(viewId.value)
    flash.value = result.conclusion
    await load()
  })
}

async function retryFailed() {
  await withBusy(async () => {
    const result = await api.retryFailed(viewId.value)
    flash.value = result.message
    await load()
  })
}

async function cleanup() {
  await withBusy(async () => {
    const preview = await api.cleanupFiles(viewId.value, false)
    if (!window.confirm(`${preview.message}\n\n删除后不可恢复；删除校验通过后会自动从下载中心移除记录。继续？`)) return
    const result = await api.cleanupFiles(viewId.value, true)
    flash.value = result.message
    if ((result as { archived?: boolean }).archived) {
      await router.push('/downloads')
      return
    }
    await load()
  })
}

async function reveal() {
  await withBusy(async () => {
    const result = await api.revealView(viewId.value)
    flash.value = result.ok ? result.detail : `无法打开目录：${result.detail}`
  })
}

async function archive() {
  await withBusy(async () => {
    const result = view.value?.archived
      ? await api.unarchiveView(viewId.value)
      : await api.archiveView(viewId.value)
    flash.value = result.message
    await load()
  })
}

function stateClass(state: string) {
  if (state === 'COMPLETED') return 'ok'
  if (state === 'FAILED' || state === 'QUARANTINED') return 'err'
  if (state === 'SUPERSEDED') return 'muted'
  if (state === 'RUNNING' || state === 'VERIFYING') return 'info'
  if (state === 'PAUSED' || state === 'RETRY_WAIT' || state === 'QUEUED') return 'warn'
  return 'muted'
}

function integrityClass(status: string | undefined) {
  if (!status) return 'muted'
  if (status === 'passed') return 'ok'
  if (status === 'failed') return 'err'
  return 'warn'
}
</script>

<template>
  <div class="page-head">
    <div>
      <button class="btn sm ghost" @click="router.push('/downloads')">← 下载中心</button>
      <h1 style="margin-top: 6px">{{ view?.title ?? '下载任务' }}</h1>
      <div class="sub mono small">{{ viewId }}</div>
    </div>
    <div class="row wrap">
      <span v-if="view" class="badge" :class="view.status === 'COMPLETED' ? 'ok' : view.status === 'FAILED' ? 'err' : 'warn'">
        {{ view.status_label }}
      </span>
      <button class="btn" :disabled="busy" @click="revalidate">重新验证</button>
      <button v-if="failedTasks.length" class="btn" :disabled="busy" @click="retryFailed">重试失败文件</button>
      <button class="btn" :disabled="busy" @click="reveal">打开存储目录</button>
      <button class="btn ghost" :disabled="busy" @click="archive">
        {{ view?.archived ? '恢复记录' : '移除记录' }}
      </button>
      <button class="btn danger" :disabled="busy" @click="cleanup">清理文件</button>
    </div>
  </div>

  <div v-if="error" class="notice err" style="margin-bottom: 14px">{{ error }}</div>
  <div v-if="flash" class="notice ok" style="margin-bottom: 14px">
    {{ flash }}
    <button class="btn sm ghost" style="margin-left: 8px" @click="flash = null">知道了</button>
  </div>

  <template v-if="view">
    <div class="grid cols-4">
      <div class="card"><div class="metric"><span class="label">文件</span><span class="value">{{ view.completed_files }} / {{ view.total_files }}</span><span class="hint">失败 {{ view.failed_files }} · 隔离 {{ view.quarantined_files }}</span></div></div>
      <div class="card"><div class="metric"><span class="label">大小</span><span class="value">{{ formatBytes(displayBytes) }}</span><span class="hint">计划 {{ formatBytes(displayTotal) }}</span></div></div>
      <div class="card"><div class="metric"><span class="label">速度</span><span class="value">{{ formatRate(displaySpeed) }}</span><span class="hint">{{ liveAggregate ? `${liveAggregate.active} 个 worker · 剩余 ${formatDuration(displayEta)}` : `重试 ${view.retried_tasks}` }}</span></div></div>
      <div class="card">
        <div class="metric">
          <span class="label">完整性</span>
          <span class="badge" :class="integrityClass(view.integrity.failed ? 'failed' : view.integrity.checked_at ? 'passed' : undefined)">
            {{ view.integrity.failed ? '存在异常' : view.integrity.checked_at ? '验证通过' : '尚未验证' }}
          </span>
          <span class="hint">通过 {{ view.integrity.passed }} · 失败 {{ view.integrity.failed }}</span>
        </div>
      </div>
    </div>

    <div class="bar" style="margin-top: 10px"><span :style="{ width: `${progress}%` }" /></div>
    <div v-if="liveAggregate" class="row wrap small muted" style="margin-top: 6px">
      <span class="badge info">{{ socketState }}</span>
      <span v-for="item in liveAggregate.sources" :key="item.id">{{ item.id }} {{ formatRate(item.speed) }}</span>
      <span>实时 {{ liveAggregate.active }} 个 worker</span>
    </div>

    <section class="card" style="margin-top: 14px">
      <div class="card-head"><h2>结论</h2></div>
      <p class="small">
        {{ view.total_files - view.failed_files - view.quarantined_files }} / {{ view.total_files }} 文件成功<span v-if="view.quarantined_files">，{{ view.quarantined_files }} 个完整性校验失败</span><span v-if="view.failed_files">，{{ view.failed_files }} 个下载失败</span><span v-if="view.retried_tasks">，{{ view.retried_tasks }} 个文件经过重试</span>。
      </p>
      <ul v-if="view.integrity.failures.length" class="small" style="margin: 6px 0 0 18px">
        <li v-for="item in view.integrity.failures" :key="item">{{ item }}</li>
      </ul>
      <div class="row wrap" style="margin-top: 10px">
        <button class="btn sm" :disabled="busy" @click="revalidate">重新验证</button>
        <button v-if="failedTasks.length" class="btn sm" :disabled="busy" @click="retryFailed">重试失败文件</button>
        <button class="btn sm ghost" :disabled="busy" @click="reveal">打开存储目录</button>
        <button class="btn sm ghost" :disabled="busy" @click="cleanup">清理文件</button>
        <span class="small muted">数据源：{{ view.source_ids.join(', ') || '—' }}</span>
      </div>
    </section>

    <section class="card" style="margin-top: 14px">
      <div class="card-head">
        <h2>DBAS 数据交接</h2>
        <div class="row">
          <span class="badge" :class="dbas?.reachable ? 'ok' : 'warn'">
            {{ dbas?.reachable ? 'DBAS 可连接' : dbas?.configured ? 'DBAS 未就绪' : '未配置 DBAS' }}
          </span>
          <button class="btn sm ghost" :disabled="busy" @click="syncImports">同步待处理</button>
        </div>
      </div>
      <p class="small muted">
        RDH 负责下载与完整性验证，DBAS 负责登记、检索与后续分析。默认只登记路径、不复制大文件。
      </p>
      <div class="grid cols-2" style="margin-top: 8px">
        <div>
          <label class="small muted">目标 Dataset ID</label>
          <input v-model="dbasDataset" placeholder="era5_cloud_water" style="width: 100%" />
        </div>
        <div>
          <label class="small muted">导入方式</label>
          <select v-model="dbasMode" style="width: 100%">
            <option value="reference">引用路径（不复制）</option>
            <option value="copy">复制到 DBAS 目录</option>
          </select>
        </div>
      </div>
      <div class="row wrap" style="margin-top: 10px">
        <button class="btn sm" :disabled="busy || !view" @click="exportManifest">导出清单</button>
        <button class="btn sm primary" :disabled="busy || !view" @click="sendManifest">发送到 DBAS</button>
        <span v-if="dbas" class="small muted">项目：{{ dbas.project_root || '未配置' }}</span>
      </div>
      <div
        v-if="latestImport"
        class="notice"
        :class="dbasStateClass(latestImport.state)"
        style="margin-top: 10px"
      >
        <strong>{{ dbasStateLabels[latestImport.state] ?? latestImport.state }}</strong>
        <span class="small"> · Dataset {{ latestImport.remote_dataset_id ?? latestImport.dataset_id }}</span>
        <span class="small"> · 文件 {{ latestImport.files_verified }}/{{ latestImport.files_total }} 验证通过</span>
        <span class="small"> · {{ latestImport.updated_at }}</span>
        <div v-if="latestImport.error" class="small" style="margin-top: 4px">{{ latestImport.error }}</div>
        <div class="row wrap" style="margin-top: 6px">
          <button
            v-if="latestImport.state !== 'REGISTERED'"
            class="btn sm"
            :disabled="busy"
            @click="retryImport(latestImport.import_id)"
          >
            重试导入
          </button>
          <span v-else class="mono small">
            DBAS 中查看：dbas dataset show {{ latestImport.remote_dataset_id ?? latestImport.dataset_id }}
          </span>
        </div>
      </div>
      <div v-else class="empty small">
        还没有导出或导入记录。下载完成并通过完整性验证后即可发送到 DBAS。
      </div>
      <details v-if="imports.length > 1" style="margin-top: 8px">
        <summary class="small muted" style="cursor: pointer">历史交接（{{ imports.length }}）</summary>
        <table style="margin-top: 6px">
          <thead><tr><th>时间</th><th>Dataset</th><th>状态</th><th class="num">文件</th></tr></thead>
          <tbody>
            <tr v-for="row in imports" :key="row.import_id">
              <td class="mono small">{{ row.updated_at }}</td>
              <td class="small">{{ row.remote_dataset_id ?? row.dataset_id }}</td>
              <td class="small">{{ dbasStateLabels[row.state] ?? row.state }}</td>
              <td class="num">{{ row.files_verified }}/{{ row.files_total }}</td>
            </tr>
          </tbody>
        </table>
      </details>
    </section>

    <div class="grid cols-2" style="margin-top: 14px">
      <section class="card">
        <div class="card-head"><h2>用户原始需求</h2></div>
        <p v-if="detail?.user_request" class="small" style="white-space: pre-wrap">{{ detail.user_request }}</p>
        <p v-else class="small muted">没有记录对话原文（计划可能是手工创建或来自 CLI/MCP）。</p>
        <dl class="kv" style="margin-top: 8px">
          <dt>数据集</dt><dd>{{ view.dataset_id ?? '—' }}</dd>
          <dt>变量</dt><dd class="small">{{ view.variables.join(', ') || '—' }}</dd>
          <dt>时间范围</dt>
          <dd class="small">{{ view.temporal ? `${view.temporal.start} → ${view.temporal.end}` : '—' }}</dd>
          <dt>创建</dt><dd class="small">{{ view.created_at ?? '—' }}</dd>
          <dt>完成</dt><dd class="small">{{ view.finished_at ?? '—' }}</dd>
        </dl>
      </section>

      <section class="card">
        <div class="card-head"><h2>最终存储位置</h2></div>
        <dl class="kv">
          <dt>存储根</dt><dd class="mono small">{{ detail?.storage.root ?? view.storage_root ?? '—' }}</dd>
          <dt>目标数</dt><dd>{{ detail?.storage.targets.length ?? 0 }}</dd>
          <dt>预估字节</dt><dd>{{ formatBytes(detail?.storage.expected_bytes) }}</dd>
        </dl>
        <p class="small muted" style="margin-top: 8px">
          路径在计划确认时冻结；之后修改全局默认位置不会改变这个任务的目标目录。
        </p>
      </section>
    </div>

    <section class="card" style="margin-top: 14px">
      <div class="card-head">
        <h2>文件</h2>
        <input v-model="keyword" placeholder="按路径搜索" style="width: 220px" />
      </div>
      <div v-if="!filteredFiles.length" class="empty">还没有文件记录。</div>
      <div v-else class="scroll">
        <table>
          <thead><tr><th>路径</th><th>来源</th><th class="num">大小</th><th>完整性</th><th>已清理</th></tr></thead>
          <tbody>
            <tr v-for="file in filteredFiles" :key="file.file_id">
              <td class="mono small">{{ file.local_path }}</td>
              <td class="small">{{ file.source_id }}</td>
              <td class="num">{{ formatBytes(file.size_bytes) }}</td>
              <td>
                <span v-if="file.integrity" class="badge" :class="integrityClass(file.integrity.status)">
                  {{ file.integrity.status }}
                </span>
                <span v-else class="badge muted">未验证</span>
              </td>
              <td class="small">{{ file.deleted ? '是' : '否' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section v-if="failedTasks.length" class="card" style="margin-top: 14px">
      <div class="card-head"><h2>异常文件</h2></div>
      <table>
        <thead><tr><th>文件</th><th>状态</th><th class="num">尝试</th><th>错误</th></tr></thead>
        <tbody>
          <tr v-for="task in failedTasks" :key="task.task_id">
            <td class="mono small">{{ task.file_name }}</td>
            <td><span class="badge err">{{ task.state }}</span></td>
            <td class="num">{{ task.attempt }}/{{ task.max_attempts }}</td>
            <td class="small muted">{{ task.last_error ?? '—' }}</td>
          </tr>
        </tbody>
      </table>
    </section>

    <section v-if="detail?.retries.length" class="card" style="margin-top: 14px">
      <div class="card-head"><h2>重试记录</h2></div>
      <table>
        <thead><tr><th>时间</th><th>任务</th><th>事件</th><th>说明</th></tr></thead>
        <tbody>
          <tr v-for="(item, index) in detail.retries" :key="index">
            <td class="mono small">{{ item.timestamp }}</td>
            <td class="mono small">{{ item.task_id }}</td>
            <td class="mono small">{{ item.event_type }}</td>
            <td class="small">{{ item.message }}</td>
          </tr>
        </tbody>
      </table>
    </section>

    <section class="card" style="margin-top: 14px">
      <div class="card-head">
        <h2>底层任务与事件</h2>
        <button class="btn sm ghost" @click="showAdvanced = !showAdvanced">
          {{ showAdvanced ? '收起高级信息' : '展开高级信息' }}
        </button>
      </div>
      <p class="small muted">
        默认折叠：普通使用不需要看这些。下面是真实的文件级任务、worker 与事件，用于排障。
      </p>
      <template v-if="showAdvanced">
        <table style="margin-top: 8px">
          <thead><tr><th>任务</th><th>状态</th><th>worker</th><th class="num">尝试</th><th>错误</th></tr></thead>
          <tbody>
            <tr v-for="task in detail?.tasks ?? []" :key="task.task_id">
              <td class="mono small">{{ task.task_id }}<div class="muted">{{ task.file_name }}</div></td>
              <td><span class="badge" :class="stateClass(task.state)">{{ task.state }}</span></td>
              <td class="mono small">{{ task.worker_id ?? '—' }}</td>
              <td class="num">{{ task.attempt }}/{{ task.max_attempts }}</td>
              <td class="small muted">{{ task.last_error ?? '—' }}</td>
            </tr>
          </tbody>
        </table>

        <h3 style="margin-top: 12px">最近事件</h3>
        <div class="scroll">
          <table>
            <thead><tr><th>时间</th><th>任务</th><th>事件</th><th>说明</th><th class="num">字节</th></tr></thead>
            <tbody>
              <tr v-for="(event, index) in detail?.events ?? []" :key="index">
                <td class="mono small">{{ event.timestamp }}</td>
                <td class="mono small">{{ event.task_id }}</td>
                <td class="mono small">{{ event.event_type }}</td>
                <td class="small">{{ event.message }}</td>
                <td class="num">{{ event.bytes_transferred }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
    </section>

    <section class="card" style="margin-top: 14px">
      <div class="card-head"><h2>下载计划</h2></div>
      <div v-if="!plan" class="empty">没有关联的计划记录。</div>
      <template v-else>
        <dl class="kv">
          <dt>计划</dt><dd class="mono small">{{ plan.plan_id }} · v{{ plan.version }} · {{ plan.status }}</dd>
          <dt>数据集</dt><dd>{{ plan.dataset_id }} · {{ plan.product ?? '—' }}</dd>
          <dt>最终数据源</dt>
          <dd>
            <span v-if="selectedRoute" class="badge ok">{{ selectedRoute.source_id }} · {{ selectedRoute.transport }}</span>
            <span v-else class="muted">未选择</span>
          </dd>
          <dt>拆分</dt>
          <dd class="small">{{ plan.split?.granularity }} · {{ plan.split?.request_count }} 个请求 / {{ plan.split?.file_count }} 个文件</dd>
          <dt>执行策略</dt>
          <dd class="small">workers {{ plan.execution?.workers }} · 单源并发 {{ plan.execution?.per_source_limit }} · 最大尝试 {{ plan.execution?.max_attempts }}</dd>
          <dt>校验链</dt><dd class="small">{{ (plan.checks ?? []).join(' · ') }}</dd>
        </dl>
        <details style="margin-top: 8px">
          <summary class="small muted" style="cursor: pointer">存储目标（{{ detail?.storage.targets.length ?? 0 }}）</summary>
          <table style="margin-top: 6px">
            <thead><tr><th>相对目录</th><th>文件</th><th class="num">预估字节</th></tr></thead>
            <tbody>
              <tr v-for="target in detail?.storage.targets ?? []" :key="target.target_id">
                <td class="mono small">{{ target.relative_dir }}</td>
                <td class="mono small">{{ target.file_name }}</td>
                <td class="num">{{ formatBytes(target.expected_bytes) }}</td>
              </tr>
            </tbody>
          </table>
        </details>
      </template>
    </section>
  </template>
</template>
