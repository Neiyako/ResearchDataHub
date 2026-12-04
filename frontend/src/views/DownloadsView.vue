<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api, formatBytes, formatDuration, formatRate, openDownloadSocket } from '../api'
import { useWakeLock } from '../useWakeLock'
import type {
  DownloadSnapshot,
  DownloadView,
  KeepAwakeStatus,
  LiveTaskState,
  ProgressEvent,
  SnapshotFrame
} from '../types'

const router = useRouter()
const snapshot = ref<DownloadSnapshot | null>(null)
const views = ref<DownloadView[]>([])
const live = ref<Record<string, LiveTaskState>>({})
const power = ref<KeepAwakeStatus | null>(null)
const socketState = ref('连接中…')
const error = ref<string | null>(null)
const flash = ref<string | null>(null)
const keyword = ref('')
const statusFilter = ref('')
const sourceFilter = ref('')
const sortBy = ref<'activity' | 'updated' | 'created' | 'title'>('activity')
const groupBy = ref<'none' | 'dataset' | 'source'>('none')
const includeArchived = ref(false)
const busy = ref(false)
const selected = ref<Set<string>>(new Set())
const expanded = ref<Set<string>>(new Set())
const collapsedGroups = ref<Set<string>>(new Set())

let socket: WebSocket | null = null
let reconnectTimer: number | undefined
let reconnectAttempt = 0
let lastSeq = 0
let seenEvents = new Set<string>()
let reloadTimer: number | undefined

// 页面层防挂起：下载进行中时申请屏幕唤醒锁；后端同时持有系统级电源断言。
const activeDownload = computed(
  () =>
    views.value.some((view) => ['RUNNING', 'QUEUED'].includes(view.status)) ||
    Object.keys(live.value).length > 0
)
const wakeLockEnabled = ref(localStorage.getItem('rdh.wake-lock') !== 'off')
const wakeLockActive = computed(() => activeDownload.value && wakeLockEnabled.value)
const {
  state: wakeLockState,
  supported: wakeLockSupported,
  request: wakeLockRequest
} = useWakeLock(wakeLockActive)
watch(wakeLockEnabled, (enabled) => {
  localStorage.setItem('rdh.wake-lock', enabled ? 'on' : 'off')
})

async function refreshPower() {
  try {
    power.value = await api.powerStatus()
  } catch {
    // 防休眠状态是附加信息；读取失败不影响下载本身
  }
}

let powerTimer: number | undefined
watch(activeDownload, (active) => {
  if (powerTimer) {
    window.clearInterval(powerTimer)
    powerTimer = undefined
  }
  void refreshPower()
  if (active) powerTimer = window.setInterval(() => void refreshPower(), 3000)
})

const wakeLabel = computed(() => {
  if (!activeDownload.value) return '空闲，未申请唤醒'
  if (!wakeLockEnabled.value) return '页面保持唤醒已关闭'
  if (!wakeLockSupported) return '浏览器不支持页面保持唤醒'
  switch (wakeLockState.value) {
    case 'active':
      return '页面保持唤醒中'
    case 'requesting':
      return '正在申请页面唤醒…'
    case 'denied':
      return '浏览器拒绝页面保持唤醒'
    case 'released':
      return '页面在后台，唤醒锁已自动释放'
    default:
      return '页面唤醒待命'
  }
})

const powerLabel = computed(() => {
  const item = power.value
  if (!activeDownload.value) return '本体待机'
  if (!item) return '本体防休眠状态未知'
  if (item.status === 'active') return `本体防休眠 · ${item.backend ?? item.platform}`
  if (item.status === 'disabled') return '本体防休眠已关闭'
  if (item.status === 'unavailable') return '本体防休眠不可用'
  return '本体防休眠待命'
})

const wakeBadgeClass = computed(() => {
  if (!activeDownload.value) return 'muted'
  if (!wakeLockEnabled.value || wakeLockState.value === 'denied') return 'warn'
  if (wakeLockState.value === 'unsupported') return 'warn'
  return wakeLockState.value === 'active' ? 'ok' : 'warn'
})

const powerBadgeClass = computed(() => {
  if (!activeDownload.value) return 'muted'
  if (power.value?.active) return 'ok'
  return 'warn'
})

function scheduleReload() {
  // 生命周期事件很稀疏（开始/完成/失败），去抖后刷新一次数据库事实；
  // 进度本身永远不触发 HTTP 请求。
  if (reloadTimer) window.clearTimeout(reloadTimer)
  reloadTimer = window.setTimeout(() => {
    void reloadViews()
  }, 250)
}

function applyEvent(event: ProgressEvent) {
  if (event.sequence <= lastSeq) return
  if (seenEvents.has(event.event_id)) return
  seenEvents.add(event.event_id)
  if (seenEvents.size > 6000) {
    seenEvents = new Set([...seenEvents].slice(-3000))
  }
  lastSeq = event.sequence
  if (event.task_id) {
    if (
      event.event_type === 'task.progress' ||
      event.event_type === 'task.speed.updated' ||
      event.event_type === 'task.started'
    ) {
      const payload = event.payload as unknown as LiveTaskState
      live.value = {
        ...live.value,
        [event.task_id]: {
          ...(live.value[event.task_id] ?? payload),
          ...payload,
          task_id: event.task_id,
          source_id: event.source_id ?? payload.source_id,
          plan_id: event.plan_id ?? payload.plan_id,
          request_id: event.request_id ?? payload.request_id
        }
      }
    } else if (
      event.event_type === 'task.completed' ||
      event.event_type === 'task.failed' ||
      event.event_type === 'task.cancelled' ||
      event.event_type === 'task.file.failed'
    ) {
      const next = { ...live.value }
      delete next[event.task_id]
      live.value = next
      scheduleReload()
    } else if (
      event.event_type === 'task.validation.started' ||
      event.event_type === 'task.validation.completed' ||
      event.event_type === 'task.file.completed'
    ) {
      const current = live.value[event.task_id]
      if (current) {
        const phase =
          event.event_type === 'task.validation.started' ||
          event.event_type === 'task.validation.completed'
            ? 'validation'
            : current.phase
        live.value = { ...live.value, [event.task_id]: { ...current, phase } }
      }
    } else {
      scheduleReload()
    }
  }
  if (event.event_type.startsWith('dbas.import.')) scheduleReload()
}

function applyFrame(frame: SnapshotFrame) {
  if (frame.type === 'snapshot') {
    snapshot.value = frame.snapshot
    views.value = frame.views
    live.value = frame.live ?? {}
    power.value = frame.power ?? null
    lastSeq = frame.seq
    seenEvents = new Set()
    error.value = null
  } else if (frame.type === 'events') {
    for (const event of [...frame.events].sort((a, b) => a.sequence - b.sequence)) {
      applyEvent(event)
    }
  } else if (frame.type === 'heartbeat') {
    if (frame.seq > lastSeq) lastSeq = frame.seq
  } else if (frame.type === 'error') {
    error.value = frame.message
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
    const delay = Math.min(1000 * 2 ** reconnectAttempt, 10000)
    reconnectAttempt += 1
    reconnectTimer = window.setTimeout(connect, delay)
  }
  socket.onerror = () => (socketState.value = '连接错误')
}

async function reloadViews() {
  try {
    const result = await api.downloadViews(true)
    views.value = result.views
  } catch (err) {
    error.value = (err as Error).message
  }
}

onMounted(() => {
  connect()
  void reloadViews()
})
onBeforeUnmount(() => {
  window.clearTimeout(reconnectTimer)
  if (reloadTimer) window.clearTimeout(reloadTimer)
  if (powerTimer) window.clearInterval(powerTimer)
  socket?.close()
})

const statusOptions = [
  ['RUNNING', '下载中'],
  ['QUEUED', '排队中'],
  ['PAUSED', '已暂停'],
  ['COMPLETED', '下载完成'],
  ['COMPLETED_WITH_ISSUES', '完成但有异常'],
  ['FAILED', '失败'],
  ['CANCELLED', '已取消']
] as const

const allSources = computed(() => {
  const set = new Set<string>()
  for (const view of views.value) for (const id of view.source_ids) set.add(id)
  return [...set].sort()
})

const filtered = computed(() => {
  const needle = keyword.value.trim().toLowerCase()
  const items = views.value.filter((view) => {
    if (!includeArchived.value && view.archived) return false
    if (statusFilter.value && view.status !== statusFilter.value) return false
    if (sourceFilter.value && !view.source_ids.includes(sourceFilter.value)) return false
    if (!needle) return true
    return (
      view.title.toLowerCase().includes(needle) ||
      view.view_id.toLowerCase().includes(needle) ||
      (view.dataset_id ?? '').toLowerCase().includes(needle) ||
      view.variables.some((name) => name.toLowerCase().includes(needle)) ||
      view.description.toLowerCase().includes(needle)
    )
  })
  const sorted = [...items]
  sorted.sort((a, b) => {
    if (sortBy.value === 'activity') {
      const rank = (view: DownloadView) =>
        ['RUNNING', 'QUEUED', 'PAUSED'].includes(view.status) ? 0 : 1
      return rank(a) - rank(b) || (b.updated_at ?? '').localeCompare(a.updated_at ?? '')
    }
    if (sortBy.value === 'title') return a.title.localeCompare(b.title, 'zh')
    if (sortBy.value === 'created') return (b.created_at ?? '').localeCompare(a.created_at ?? '')
    return (b.updated_at ?? '').localeCompare(a.updated_at ?? '')
  })
  return sorted
})

interface Group {
  key: string
  label: string
  views: DownloadView[]
}

const grouped = computed<Group[]>(() => {
  if (groupBy.value === 'none') {
    return [{ key: '__all__', label: '', views: filtered.value }]
  }
  const buckets = new Map<string, Group>()
  for (const view of filtered.value) {
    const key =
      groupBy.value === 'dataset'
        ? view.dataset_id ?? view.product ?? '未命名数据集'
        : view.source_ids.join(', ') || '未知数据源'
    const existing = buckets.get(key)
    if (existing) existing.views.push(view)
    else buckets.set(key, { key, label: key, views: [view] })
  }
  return [...buckets.values()].sort((a, b) => a.label.localeCompare(b.label, 'zh'))
})

const totals = computed(() => {
  const counts = { running: 0, issues: 0, done: 0, failed: 0, paused: 0 }
  for (const view of views.value) {
    if (view.status === 'RUNNING' || view.status === 'QUEUED') counts.running += 1
    else if (view.status === 'COMPLETED_WITH_ISSUES') counts.issues += 1
    else if (view.status === 'COMPLETED') counts.done += 1
    else if (view.status === 'FAILED') counts.failed += 1
    else if (view.status === 'PAUSED') counts.paused += 1
  }
  return counts
})

function statusClass(status: string) {
  if (status === 'COMPLETED') return 'ok'
  if (status === 'COMPLETED_WITH_ISSUES') return 'warn'
  if (status === 'FAILED') return 'err'
  if (status === 'RUNNING') return 'info'
  if (status === 'PAUSED' || status === 'QUEUED') return 'warn'
  return 'muted'
}

function progress(view: DownloadView) {
  const total = view.total_files || view.task_count || 0
  if (!total) return 0
  return Math.min(100, Math.round((view.completed_files / total) * 100))
}

interface ViewLive {
  bytes: number
  expected: number
  speed: number
  eta: number | null
  active: number
  sources: Array<{ id: string; speed: number; bytes: number }>
}

function liveFor(view: DownloadView): ViewLive | null {
  const tasks = Object.values(live.value).filter((task) => {
    if (task.request_id && view.request_ids.includes(task.request_id)) return true
    return Boolean(task.plan_id && (task.plan_id === view.plan_id || task.plan_id === view.view_id))
  })
  if (!tasks.length) return null
  let bytes = 0
  let expected = 0
  let speed = 0
  let active = 0
  const bySource = new Map<string, { speed: number; bytes: number }>()
  for (const task of tasks) {
    bytes += Number(task.bytes_written ?? 0)
    expected += Number(task.expected_bytes ?? 0)
    speed += Number(task.speed_bps ?? 0)
    if (task.phase === 'download') active += 1
    const key = task.source_id ?? 'unknown'
    const entry = bySource.get(key) ?? { speed: 0, bytes: 0 }
    entry.speed += Number(task.speed_bps ?? 0)
    entry.bytes += Number(task.bytes_written ?? 0)
    bySource.set(key, entry)
  }
  const eta = expected > 0 && speed > 0 ? Math.max(0, (expected - bytes) / speed) : null
  return {
    bytes,
    expected,
    speed,
    eta,
    active,
    sources: [...bySource.entries()].map(([id, value]) => ({ id, ...value }))
  }
}

function displayProgress(view: DownloadView): number {
  const current = liveFor(view)
  if (current && current.expected > 0) {
    return Math.min(100, Math.round((current.bytes / current.expected) * 100))
  }
  return progress(view)
}

function displayBytes(view: DownloadView): number {
  return liveFor(view)?.bytes ?? view.completed_bytes
}

function displayTotal(view: DownloadView): number {
  const current = liveFor(view)
  return current && current.expected > 0 ? current.expected : view.total_bytes
}

function displaySpeed(view: DownloadView): number {
  const current = liveFor(view)
  return current && current.speed > 0 ? current.speed : view.throughput_bps
}

function displayEta(view: DownloadView): number | null {
  return liveFor(view)?.eta ?? null
}

function integrityLabel(view: DownloadView) {
  const item = view.integrity
  if (!item || !item.checked_at) return '尚未验证'
  if (item.failed) return `${item.failed} 个文件未通过验证`
  if (item.unknown || item.skipped) return `已通过 ${item.passed} 个，${item.unknown + item.skipped} 个证据不足`
  return `完整性验证通过（${item.passed}）`
}

function integrityClass(view: DownloadView) {
  const item = view.integrity
  if (!item || !item.checked_at) return 'muted'
  if (item.failed) return 'err'
  if (item.unknown || item.skipped) return 'warn'
  return 'ok'
}

function toggleExpanded(viewId: string) {
  const next = new Set(expanded.value)
  if (next.has(viewId)) next.delete(viewId)
  else next.add(viewId)
  expanded.value = next
}

function toggleSelected(viewId: string) {
  const next = new Set(selected.value)
  if (next.has(viewId)) next.delete(viewId)
  else next.add(viewId)
  selected.value = next
}

function toggleGroup(key: string) {
  const next = new Set(collapsedGroups.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  collapsedGroups.value = next
}

function selectAllVisible() {
  selected.value = new Set(filtered.value.map((view) => view.view_id))
}

function clearSelection() {
  selected.value = new Set()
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

async function openDetail(view: DownloadView) {
  await router.push(`/downloads/${encodeURIComponent(view.view_id)}`)
}

const QUICK_URL = 'https://speed.cloudflare.com/__down?bytes=31457280'
const QUICK_SIZE = 31457280
const TERMINAL_STATES = new Set(['COMPLETED', 'FAILED', 'CANCELLED', 'SKIPPED', 'QUARANTINED', 'SUPERSEDED'])

const showQuick = ref(false)
const quickForm = ref({
  region: '测试地区',
  start: '2024-01',
  end: '2024-06',
  variables: 'payload',
  note: '下载链路测试'
})

function monthLabel(value: string): string {
  const [year, month] = value.split('-')
  return `${year}年${Number(month)}月`
}

function quickPeriod(): string {
  return `${monthLabel(quickForm.value.start)}-${monthLabel(quickForm.value.end)}`
}

function quickTitle(): string {
  const form = quickForm.value
  const variables = form.variables.trim() || '未指定'
  const note = form.note.trim() ? `；备注：${form.note.trim()}` : ''
  return `${form.region.trim() || '未命名地区'}${quickPeriod()}数据（变量：${variables}${note}）`
}

function quickFileName(): string {
  const form = quickForm.value
  const region = (form.region.trim() || '未命名地区').replace(/[\\/:*?"<>|\s]+/g, '_')
  const variables = (form.variables.trim() || 'data').replace(/[\\/:*?"<>|\s]+/g, '-')
  const note = form.note.trim() ? `_${form.note.trim().replace(/[\\/:*?"<>|\s]+/g, '_')}` : ''
  return `${region}_${quickPeriod()}_${variables}${note}`.slice(0, 180) + '.bin'
}

async function quickDownload() {
  await withBusy(async () => {
    const result = await api.quickDownload({
      url: QUICK_URL,
      size_bytes: QUICK_SIZE,
      name: quickFileName(),
      title: quickTitle()
    })
    flash.value = `已派发下载任务：${quickTitle()}（${result.task_ids.length} 个任务）。`
    showQuick.value = false
    await reloadViews()
  })
}

async function controlView(view: DownloadView, action: 'pause' | 'resume' | 'cancel') {
  await withBusy(async () => {
    const detail = await api.downloadView(view.view_id)
    const tasks = (detail.tasks ?? []).filter((task) => !TERMINAL_STATES.has(task.state))
    if (!tasks.length) {
      flash.value = '当前没有可控的未完成任务。'
      return
    }
    for (const task of tasks) await api.taskAction(task.task_id, action)
    flash.value =
      action === 'pause'
        ? `已提交暂停（${tasks.length} 个任务，在途数据块结束后停止）`
        : action === 'resume'
          ? `已继续 ${tasks.length} 个任务`
          : `已终止 ${tasks.length} 个任务`
    await reloadViews()
  })
}

async function revalidate(view: DownloadView) {
  await withBusy(async () => {
    const result = await api.revalidateView(view.view_id)
    flash.value = result.conclusion
    await reloadViews()
  })
}

async function retryFailed(view: DownloadView) {
  await withBusy(async () => {
    const result = await api.retryFailed(view.view_id)
    flash.value = result.message
    await reloadViews()
  })
}

async function reveal(view: DownloadView) {
  await withBusy(async () => {
    const result = await api.revealView(view.view_id)
    flash.value = result.ok ? result.detail : `无法打开目录：${result.detail}`
  })
}

async function archive(view: DownloadView) {
  await withBusy(async () => {
    const result = await api.archiveView(view.view_id)
    flash.value = result.message
    await reloadViews()
  })
}

async function unarchive(view: DownloadView) {
  await withBusy(async () => {
    const result = await api.unarchiveView(view.view_id)
    flash.value = result.message
    await reloadViews()
  })
}

async function cleanup(view: DownloadView) {
  await withBusy(async () => {
    const preview = await api.cleanupFiles(view.view_id, false)
    const ok = window.confirm(
      `${preview.message}\n\n这会删除磁盘上的文件；删除校验通过后会自动从下载中心移除记录。继续？`
    )
    if (!ok) return
    const result = await api.cleanupFiles(view.view_id, true)
    flash.value = result.message
    await reloadViews()
  })
}

async function renameFiles(view: DownloadView) {
  await withBusy(async () => {
    const preview = await api.renameFiles(view.view_id, false)
    if (!preview.files) {
      flash.value = '没有可重命名的文件。'
      return
    }
    const ok = window.confirm(`${preview.message}\n\n按任务名称重命名磁盘文件，继续？`)
    if (!ok) return
    const result = await api.renameFiles(view.view_id, true)
    flash.value = result.message
    await reloadViews()
  })
}

async function batchRetryFailed() {
  const chosen = views.value.filter((view) => selected.value.has(view.view_id))
  await withBusy(async () => {
    let handled = 0
    for (const view of chosen) {
      try {
        await api.retryFailed(view.view_id)
        handled += 1
      } catch {
        // 单个任务没有可重试文件时跳过，不阻断整批
      }
    }
    flash.value = `已对 ${handled} 个任务提交重试。`
    await reloadViews()
  })
}

async function batchArchive() {
  const chosen = views.value.filter((view) => selected.value.has(view.view_id))
  await withBusy(async () => {
    for (const view of chosen) {
      try {
        await api.archiveView(view.view_id)
      } catch {
        // 单个失败不阻断整批
      }
    }
    flash.value = `已移除 ${chosen.length} 个任务的记录（可恢复）。`
    clearSelection()
    await reloadViews()
  })
}
</script>

<template>
  <div class="page-head">
    <div>
      <h1>下载中心</h1>
      <div class="sub">
        一份科研需求就是一个任务。状态来自数据库事实，关闭页面也不会中断下载。
      </div>
    </div>
    <div class="row">
      <span class="badge" :class="socketState === '实时连接' ? 'ok' : 'warn'">{{ socketState }}</span>
      <button class="btn primary" :disabled="busy" @click="showQuick = !showQuick">新建测试下载</button>
      <button class="btn ghost" @click="reloadViews">刷新</button>
    </div>
  </div>

  <div v-if="error" class="notice err" style="margin-bottom: 14px">{{ error }}</div>
  <div v-if="flash" class="notice ok" style="margin-bottom: 14px">
    {{ flash }}
    <button class="btn sm ghost" style="margin-left: 8px" @click="flash = null">知道了</button>
  </div>

  <div class="row wrap" style="margin-bottom: 14px; gap: 8px; align-items: center">
    <span class="badge" :class="wakeBadgeClass">{{ wakeLabel }}</span>
    <span class="badge" :class="powerBadgeClass">{{ powerLabel }}</span>
    <button
      v-if="wakeLockState === 'denied' && wakeLockEnabled"
      class="btn sm ghost"
      @click="wakeLockRequest"
    >
      重试唤醒
    </button>
    <span
      v-if="activeDownload && power?.status === 'unavailable' && power.detail"
      class="small muted"
    >
      {{ power.detail }}
    </span>
    <label class="small muted" style="display: flex; align-items: center; gap: 4px; margin-left: auto">
      <input v-model="wakeLockEnabled" type="checkbox" /> 下载时保持屏幕唤醒
    </label>
  </div>

  <section v-if="showQuick" class="card" style="margin-bottom: 14px">
    <div class="card-head">
      <h2>新建测试下载</h2>
      <span class="small muted">30 MB 公开测速对象 · 完整链路</span>
    </div>
    <div class="row wrap" style="align-items: flex-end">
      <label class="small muted">地区
        <input v-model="quickForm.region" placeholder="如：青藏高原" style="width: 150px" />
      </label>
      <label class="small muted">开始
        <input v-model="quickForm.start" type="month" />
      </label>
      <label class="small muted">结束
        <input v-model="quickForm.end" type="month" />
      </label>
      <label class="small muted">变量
        <input v-model="quickForm.variables" placeholder="如：clwc, ciwc" style="width: 150px" />
      </label>
      <label class="small muted">备注
        <input v-model="quickForm.note" placeholder="可选" style="width: 150px" />
      </label>
      <button class="btn primary" :disabled="busy" @click="quickDownload">开始下载</button>
    </div>
    <div class="small muted" style="margin-top: 10px">任务名称：{{ quickTitle() }}</div>
    <div class="small muted" style="margin-top: 4px">文件名：{{ quickFileName() }}</div>
  </section>

  <div class="grid cols-4">
    <div class="card"><div class="metric"><span class="label">进行中</span><span class="value">{{ totals.running }}</span><span class="hint">{{ snapshot?.active_workers ?? 0 }} 个 worker</span></div></div>
    <div class="card"><div class="metric"><span class="label">当前速度</span><span class="value">{{ formatRate(snapshot?.throughput_bps) }}</span><span class="hint">15 秒实测窗口</span></div></div>
    <div class="card"><div class="metric"><span class="label">已完成</span><span class="value">{{ totals.done }}</span><span class="hint">异常 {{ totals.issues }}</span></div></div>
    <div class="card"><div class="metric"><span class="label">预计剩余</span><span class="value">{{ formatDuration(snapshot?.eta_seconds) }}</span><span class="hint">速度或总量不足时不估算</span></div></div>
  </div>

  <section class="card" style="margin-top: 14px">
    <div class="card-head">
      <h2>任务</h2>
      <div class="row wrap">
        <input v-model="keyword" placeholder="搜索任务 / 变量 / 数据集" style="width: 220px" />
        <select v-model="statusFilter" style="width: 150px">
          <option value="">全部状态</option>
          <option v-for="[value, label] in statusOptions" :key="value" :value="value">{{ label }}</option>
        </select>
        <select v-model="sourceFilter" style="width: 130px">
          <option value="">全部数据源</option>
          <option v-for="source in allSources" :key="source" :value="source">{{ source }}</option>
        </select>
        <select v-model="sortBy" style="width: 130px">
          <option value="activity">进行中优先</option>
          <option value="updated">按最近更新</option>
          <option value="created">按创建时间</option>
          <option value="title">按名称</option>
        </select>
        <select v-model="groupBy" style="width: 120px">
          <option value="dataset">按数据集</option>
          <option value="source">按数据源</option>
          <option value="none">不分组</option>
        </select>
        <label class="small muted" style="display: flex; align-items: center; gap: 4px">
          <input v-model="includeArchived" type="checkbox" @change="reloadViews" /> 含已移除
        </label>
      </div>
    </div>

    <div v-if="selected.size" class="notice info" style="margin-bottom: 10px">
      已选择 {{ selected.size }} 个任务
      <button class="btn sm" style="margin-left: 8px" :disabled="busy" @click="batchRetryFailed">重试失败文件</button>
      <button class="btn sm" style="margin-left: 4px" :disabled="busy" @click="batchArchive">移除记录</button>
      <button class="btn sm ghost" style="margin-left: 4px" @click="clearSelection">取消选择</button>
    </div>

    <div v-if="!filtered.length" class="empty">
      没有匹配的任务。从「AI 助手」描述你的数据需求，确认计划后会出现在这里。
    </div>

    <template v-else>
      <div class="row" style="margin-bottom: 8px">
        <button class="btn sm ghost" @click="selectAllVisible">全选当前</button>
      </div>

      <div v-for="group in grouped" :key="group.key" class="group">
        <div v-if="group.label" class="group-head" @click="toggleGroup(group.key)">
          <strong>{{ group.label }}</strong>
          <span class="small muted">{{ group.views.length }} 个任务</span>
          <span class="small muted">{{ collapsedGroups.has(group.key) ? '展开 ▸' : '收起 ▾' }}</span>
        </div>

        <template v-if="!collapsedGroups.has(group.key)">
          <article
            v-for="view in group.views"
            :key="view.view_id"
            class="card tight task-card"
            :class="{ archived: view.archived }"
          >
            <div class="spread">
              <div class="row" style="gap: 8px; align-items: center">
                <input
                  type="checkbox"
                  :checked="selected.has(view.view_id)"
                  @change="toggleSelected(view.view_id)"
                />
                <strong class="task-title">{{ view.title }}</strong>
                <span class="badge" :class="statusClass(view.status)">{{ view.status_label }}</span>
              </div>
              <div class="row">
                <span v-for="source in view.source_ids" :key="source" class="badge muted">{{ source }}</span>
              </div>
            </div>

            <div class="bar" style="margin-top: 8px"><span :style="{ width: `${displayProgress(view)}%` }" /></div>

            <div class="meta">
              <span>文件 {{ view.completed_files }} / {{ view.total_files }}</span>
              <span>已下载 {{ formatBytes(displayBytes(view)) }} / {{ formatBytes(displayTotal(view)) }}</span>
              <span>速度 {{ formatRate(displaySpeed(view)) }}</span>
              <span v-if="liveFor(view)">
                实时 {{ liveFor(view)!.active }} 个 worker · 剩余 {{ formatDuration(displayEta(view)) }}
              </span>
              <span v-for="item in liveFor(view)?.sources ?? []" :key="item.id">
                {{ item.id }} {{ formatRate(item.speed) }}
              </span>
              <span v-if="view.failed_files || view.quarantined_files">
                失败 {{ view.failed_files }} · 隔离 {{ view.quarantined_files }}
              </span>
              <span v-if="view.retried_tasks">重试 {{ view.retried_tasks }} 次</span>
              <span>{{ view.created_at ? new Date(view.created_at).toLocaleString() : '—' }} 创建</span>
              <span v-if="view.finished_at">完成于 {{ new Date(view.finished_at).toLocaleString() }}</span>
            </div>

            <div class="row" style="margin-top: 6px">
              <span class="badge" :class="integrityClass(view)">{{ integrityLabel(view) }}</span>
              <span v-if="view.archived" class="badge muted">已移除记录</span>
            </div>

            <details
              :open="expanded.has(view.view_id)"
              @toggle="toggleExpanded(view.view_id)"
            >
              <summary class="small muted" style="cursor: pointer; margin-top: 6px">任务说明</summary>
              <dl class="kv" style="margin-top: 6px">
                <dt>任务标识</dt><dd class="mono small">{{ view.view_id }}</dd>
                <dt>数据集</dt><dd>{{ view.dataset_id ?? '—' }}</dd>
                <dt>变量</dt><dd class="small">{{ view.variables.join(', ') || '—' }}</dd>
                <dt>时间范围</dt>
                <dd class="small">
                  {{ view.temporal ? `${view.temporal.start.slice(0, 10)} → ${view.temporal.end.slice(0, 10)}` : '—' }}
                </dd>
                <dt>存储位置</dt><dd class="mono small">{{ view.storage_root ?? '—' }}</dd>
                <dt>状态分布</dt>
                <dd class="small">
                  <span v-for="(count, state) in view.counts" :key="state" class="badge muted" style="margin-right: 4px">
                    {{ state }} {{ count }}
                  </span>
                </dd>
                <dt v-if="view.integrity.failures.length">验证异常</dt>
                <dd v-if="view.integrity.failures.length" class="small">
                  <div v-for="item in view.integrity.failures" :key="item">{{ item }}</div>
                </dd>
              </dl>
            </details>

            <div class="row wrap" style="margin-top: 8px">
              <button class="btn sm primary" @click="openDetail(view)">查看详情</button>
              <button
                v-if="['RUNNING', 'QUEUED'].includes(view.status)"
                class="btn sm ghost"
                :disabled="busy"
                @click="controlView(view, 'pause')"
              >
                暂停
              </button>
              <button
                v-if="view.status === 'PAUSED'"
                class="btn sm primary"
                :disabled="busy"
                @click="controlView(view, 'resume')"
              >
                继续
              </button>
              <button
                v-if="['RUNNING', 'QUEUED', 'PAUSED'].includes(view.status)"
                class="btn sm danger"
                :disabled="busy"
                @click="controlView(view, 'cancel')"
              >
                终止
              </button>
              <button class="btn sm" :disabled="busy" @click="revalidate(view)">重新验证</button>
              <button class="btn sm ghost" :disabled="busy" @click="reveal(view)">打开存储目录</button>
              <button
                v-if="view.completed_files"
                class="btn sm ghost"
                :disabled="busy"
                @click="renameFiles(view)"
              >
                重命名文件
              </button>
              <button
                v-if="view.failed_files || view.quarantined_files"
                class="btn sm"
                :disabled="busy"
                @click="retryFailed(view)"
              >
                重试失败文件
              </button>
              <button v-if="!view.archived" class="btn sm ghost" :disabled="busy" @click="archive(view)">
                移除记录
              </button>
              <button v-else class="btn sm ghost" :disabled="busy" @click="unarchive(view)">恢复记录</button>
              <button class="btn sm danger" :disabled="busy" @click="cleanup(view)">清理文件</button>
            </div>
          </article>
        </template>
      </div>
    </template>
  </section>
</template>

<style scoped>
.group {
  margin-bottom: 14px;
}
.group-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 4px;
  cursor: pointer;
  border-bottom: 1px solid var(--line, #e5e7eb);
  margin-bottom: 8px;
}
.task-card {
  margin-bottom: 10px;
}
.task-card.archived {
  opacity: 0.65;
}
.task-title {
  font-size: 0.98rem;
}
.meta {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  margin-top: 6px;
  font-size: 0.78rem;
  color: #6b7280;
}
</style>
