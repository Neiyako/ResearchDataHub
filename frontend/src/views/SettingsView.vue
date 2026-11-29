<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, formatBytes } from '../api'
import type {
  BrowseResponse,
  DbasStatus,
  DiskBrowseResponse,
  DiskInfo,
  DiskProbeResponse,
  StorageConfigResponse,
  StorageProbe
} from '../types'
import ProvidersView from './ProvidersView.vue'

const route = useRoute()
const router = useRouter()

const sections = [
  { id: 'providers', label: 'AI 服务' },
  { id: 'storage', label: '存储' },
  { id: 'dbas', label: 'DBAS 集成' },
  { id: 'network', label: '网络与代理' },
  { id: 'advanced', label: '高级' }
] as const

const active = computed(() => {
  const raw = String(route.params.section ?? 'providers')
  return sections.some((item) => item.id === raw) ? raw : 'providers'
})

function go(id: string) {
  router.push(`/settings/${id}`)
}

// ---------------------------------------------------------------- 存储
const storage = ref<StorageConfigResponse | null>(null)
const usage = ref<Record<string, unknown> | null>(null)
const path = ref('')
const probe = ref<StorageProbe | null>(null)
const browse = ref<BrowseResponse | null>(null)
const showBrowser = ref(false)
const storageMessage = ref<string | null>(null)
const previewLines = ref<string[]>([])
const storageError = ref<string | null>(null)
const busy = ref(false)

const statusLabels: Record<string, string> = {
  VALID: '可用',
  NOT_EXISTS: '目录不存在（确认时会创建）',
  READ_ONLY: '只读',
  PERMISSION_DENIED: '没有写权限',
  INSUFFICIENT_SPACE: '空间不足',
  INVALID_PATH: '路径非法',
  STORAGE_UNAVAILABLE: '磁盘不可用（可能未挂载）'
}

const statusClass: Record<string, string> = {
  VALID: 'ok',
  NOT_EXISTS: 'warn',
  READ_ONLY: 'err',
  PERMISSION_DENIED: 'err',
  INSUFFICIENT_SPACE: 'err',
  INVALID_PATH: 'err',
  STORAGE_UNAVAILABLE: 'err'
}

async function loadStorage() {
  storageError.value = null
  try {
    storage.value = await api.storageConfig()
    usage.value = await api.storageUsage()
    path.value = storage.value.custom_data_root || storage.value.default_data_root
  } catch (err) {
    storageError.value = (err as Error).message
  }
}

async function probePath() {
  busy.value = true
  storageMessage.value = null
  try {
    probe.value = await api.probeStorage(path.value)
    previewLines.value = (await api.storageStructurePreview(path.value)).lines
    showBrowser.value = false
  } catch (err) {
    storageError.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

async function openBrowser(at?: string | null) {
  try {
    browse.value = await api.browseStorage(at ?? path.value)
    showBrowser.value = true
  } catch (err) {
    storageError.value = (err as Error).message
  }
}

function pickDirectory(entryPath: string) {
  path.value = entryPath
  showBrowser.value = false
  probePath()
}

async function createDir() {
  busy.value = true
  try {
    probe.value = await api.createStorageDir(path.value)
    storageMessage.value = probe.value.created ? '目录已创建。' : '目录未创建，请看下方原因。'
  } catch (err) {
    storageError.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

async function saveRoot() {
  busy.value = true
  storageMessage.value = null
  try {
    const result = await api.saveStorageSettings(path.value.trim() || null)
    storageMessage.value = `已保存。新下载将使用 ${result.default_data_root}。${result.note}`
    await loadStorage()
  } catch (err) {
    storageError.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

async function resetRoot() {
  busy.value = true
  try {
    const result = await api.saveStorageSettings(null)
    storageMessage.value = `已恢复配置文件默认值：${result.default_data_root}`
    await loadStorage()
    await probePath()
  } catch (err) {
    storageError.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

const dirs = [
  ['raw_dir', '正式数据区'],
  ['staging_dir', '下载中转区'],
  ['quarantine_dir', '隔离区'],
  ['temp_dir', '临时区'],
  ['archive_dir', '归档区']
] as const

// ---------------------------------------------------------------- 磁盘选择器
const disks = ref<DiskInfo[]>([])
const diskPlatform = ref('')
const showDiskSelector = ref(false)
const diskStage = ref<'disk' | 'directory'>('disk')
const selectedDisk = ref<DiskInfo | null>(null)
const diskBrowse = ref<DiskBrowseResponse | null>(null)
const diskPath = ref('')
const diskProbe = ref<DiskProbeResponse | null>(null)
const diskMessage = ref<string | null>(null)
const newFolderName = ref('ResearchData')

const diskKinds: Record<string, string> = {
  system: '系统磁盘',
  external: '外置磁盘',
  removable: '可移动存储',
  network: '网络卷',
  unknown: '未知类型'
}

const diskStatuses: Record<string, string> = {
  ONLINE: '正常挂载',
  READ_ONLY: '只读',
  PERMISSION_DENIED: '无写权限',
  UNAVAILABLE: '暂时不可用',
  UNMOUNTED: '未挂载'
}

function diskStatusClass(status: string): string {
  if (status === 'ONLINE') return 'ok'
  if (status === 'READ_ONLY' || status === 'PERMISSION_DENIED') return 'err'
  return 'warn'
}

function diskPercent(disk: DiskInfo): number {
  if (disk.used_ratio === null || disk.used_ratio === undefined) return 0
  return Math.min(100, Math.max(0, Math.round(disk.used_ratio * 100)))
}

function joinPath(base: string, child: string): string {
  if (base.endsWith('/') || base.endsWith('\\')) return `${base}${child}`
  return `${base}/${child}`
}

async function openDiskSelector() {
  busy.value = true
  diskMessage.value = null
  try {
    const result = await api.storageDisks(false)
    disks.value = result.disks
    diskPlatform.value = result.platform
    diskStage.value = 'disk'
    selectedDisk.value = null
    diskBrowse.value = null
    diskPath.value = ''
    diskProbe.value = null
    showDiskSelector.value = true
  } catch (err) {
    storageError.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

async function selectDisk(disk: DiskInfo) {
  selectedDisk.value = disk
  diskStage.value = 'directory'
  diskPath.value = disk.suggested_path || joinPath(disk.mount_point, 'ResearchData')
  diskMessage.value = null
  await browseDiskAt(disk.mount_point)
  await checkDiskPath()
}

async function browseDiskAt(target?: string | null) {
  if (!selectedDisk.value) return
  try {
    diskBrowse.value = await api.browseDisk(selectedDisk.value.disk_id, target ?? diskPath.value)
    if (diskBrowse.value.error) diskMessage.value = diskBrowse.value.error
  } catch (err) {
    diskMessage.value = (err as Error).message
  }
}

async function pickDiskDirectory(entryPath: string) {
  diskPath.value = entryPath
  await browseDiskAt(entryPath)
  await checkDiskPath()
}

async function diskUp() {
  if (!diskBrowse.value?.parent) return
  await pickDiskDirectory(diskBrowse.value.parent)
}

function parentPath(value: string): string | null {
  const trimmed = value.replace(/[\\/]+$/, '')
  const index = Math.max(trimmed.lastIndexOf('/'), trimmed.lastIndexOf('\\'))
  if (index < 0) return null
  if (index === 0) return '/'
  return trimmed.slice(0, index)
}

async function checkDiskPath() {
  if (!diskPath.value.trim()) return
  busy.value = true
  try {
    diskProbe.value = (await api.probeStorage(diskPath.value)) as DiskProbeResponse
    if (['VALID', 'NOT_EXISTS'].includes(diskProbe.value.status)) {
      const target =
        diskProbe.value.status === 'VALID'
          ? diskPath.value
          : parentPath(diskPath.value)
      if (target && target !== diskBrowse.value?.path) {
        await browseDiskAt(target)
      }
    }
  } catch (err) {
    diskMessage.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

async function makeFolder() {
  if (!selectedDisk.value || !diskBrowse.value) return
  const name = newFolderName.value.trim()
  if (!name) {
    diskMessage.value = '请填写文件夹名称'
    return
  }
  busy.value = true
  try {
    const result = await api.createDiskDir(selectedDisk.value.disk_id, diskBrowse.value.path, name)
    if (result.created) {
      const created = joinPath(diskBrowse.value.path, name)
      await pickDiskDirectory(created)
      diskMessage.value = '目录已创建。'
    } else {
      diskMessage.value = result.detail || '目录未创建'
    }
  } catch (err) {
    diskMessage.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

async function confirmDiskPath() {
  if (!diskProbe.value || !['VALID', 'NOT_EXISTS'].includes(diskProbe.value.status)) {
    diskMessage.value = '目标目录当前不可用，请先处理状态提示。'
    return
  }
  path.value = diskPath.value
  await saveRoot()
  if (!storageError.value) {
    showDiskSelector.value = false
    storageMessage.value = `已选择 ${diskPath.value}（磁盘 ${selectedDisk.value?.label ?? ''}）。新计划将使用该位置。`
  }
}

function backToDiskStage() {
  diskStage.value = 'disk'
  selectedDisk.value = null
  diskBrowse.value = null
  diskProbe.value = null
  diskMessage.value = null
}

// ---------------------------------------------------------------- 迁移
const migrateForm = reactive({ requestId: '', targetRoot: '', dryRun: true })
const migrateResult = ref<Record<string, unknown> | null>(null)

async function migrate() {
  if (!migrateForm.requestId.trim() || !migrateForm.targetRoot.trim()) {
    storageError.value = '请填写请求 ID 与目标根'
    return
  }
  busy.value = true
  storageError.value = null
  try {
    migrateResult.value = await api.migrateStorage(
      migrateForm.requestId.trim(),
      migrateForm.targetRoot.trim(),
      migrateForm.dryRun
    )
  } catch (err) {
    storageError.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

// ---------------------------------------------------------------- DBAS 集成
const dbasStatus = ref<DbasStatus | null>(null)
const dbasMessage = ref<string | null>(null)
const dbasError = ref<string | null>(null)
const dbasForm = reactive({
  enabled: false,
  python: '',
  project_root: '',
  dataset_id: '',
  volume_id: '',
  mode: 'reference' as 'reference' | 'copy',
  target_dir: '',
  auto_import: false,
  timeout_seconds: 600
})

async function loadDbas(probe = true) {
  dbasError.value = null
  try {
    const status = await api.dbasStatus(probe)
    dbasStatus.value = status
    dbasForm.enabled = status.settings.enabled
    dbasForm.python = status.settings.python
    dbasForm.project_root = status.settings.project_root
    dbasForm.dataset_id = status.settings.dataset_id ?? ''
    dbasForm.volume_id = status.settings.volume_id ?? ''
    dbasForm.mode = status.settings.mode
    dbasForm.target_dir = status.settings.target_dir ?? ''
    dbasForm.auto_import = status.settings.auto_import
    dbasForm.timeout_seconds = status.settings.timeout_seconds
  } catch (err) {
    dbasError.value = (err as Error).message
  }
}

async function saveDbas() {
  dbasMessage.value = null
  dbasError.value = null
  try {
    const result = await api.saveDbasSettings({
      enabled: dbasForm.enabled,
      python: dbasForm.python.trim(),
      project_root: dbasForm.project_root.trim(),
      dataset_id: dbasForm.dataset_id.trim() || null,
      volume_id: dbasForm.volume_id.trim() || null,
      mode: dbasForm.mode,
      target_dir: dbasForm.target_dir.trim() || null,
      auto_import: dbasForm.auto_import,
      timeout_seconds: dbasForm.timeout_seconds
    })
    dbasStatus.value = result.status
    dbasMessage.value = result.saved.enabled
      ? '已保存。DBAS 可用时，下载完成且验证通过的任务可自动或手动交接。'
      : '已保存（当前未启用 DBAS 交接）。'
  } catch (err) {
    dbasError.value = (err as Error).message
  }
}

async function syncDbasQueue() {
  dbasMessage.value = null
  try {
    const result = await api.syncDbas()
    dbasMessage.value = `已尝试 ${result.attempted} 条待处理交接。`
    await loadDbas(false)
  } catch (err) {
    dbasError.value = (err as Error).message
  }
}

// ---------------------------------------------------------------- 网络
interface ProxyInfo {
  mode: 'system' | 'manual' | 'none'
  manual_url: string | null
  effective: string | null
  suggested_url: string | null
  system: { configured: boolean; url: string | null; source: string | null; platform: string }
  socks_support: boolean
  note: string
}
const proxyInfo = ref<ProxyInfo | null>(null)
const proxyForm = reactive({ mode: 'system' as 'system' | 'manual' | 'none', url: '' })
const proxyMessage = ref<string | null>(null)

async function loadProxy() {
  try {
    proxyInfo.value = (await api.proxySettings()) as unknown as ProxyInfo
    proxyForm.mode = proxyInfo.value.mode
    proxyForm.url = proxyInfo.value.manual_url ?? ''
  } catch (err) {
    proxyMessage.value = (err as Error).message
  }
}

async function saveProxy() {
  try {
    proxyInfo.value = (await api.saveProxySettings({
      mode: proxyForm.mode,
      url: proxyForm.mode === 'manual' ? proxyForm.url : null
    })) as unknown as ProxyInfo
    proxyMessage.value = '已保存。新发起的下载会使用该配置。'
  } catch (err) {
    proxyMessage.value = `保存失败：${(err as Error).message}`
  }
}

function useSystemProxy() {
  const suggested = proxyInfo.value?.suggested_url
  if (!suggested) return
  proxyForm.mode = 'manual'
  proxyForm.url = suggested
}

async function testProxy() {
  proxyMessage.value = '测试中…'
  try {
    const result = await api.testProxy()
    proxyMessage.value =
      result.state === 'UNSUPPORTED'
        ? `无法测试：${result.reason ?? '缺少 SOCKS 支持'}`
        : `${result.state} · ${result.latency_ms ?? '—'} ms · HTTP ${result.http_status ?? '—'} · ${result.via_proxy ? '经过代理' : '直连'}`
  } catch (err) {
    proxyMessage.value = `测试失败：${(err as Error).message}`
  }
}

// ---------------------------------------------------------------- 高级
const health = ref<Record<string, unknown> | null>(null)
const resources = ref<Record<string, unknown> | null>(null)

async function loadAdvanced() {
  try {
    health.value = (await api.health()) as unknown as Record<string, unknown>
    resources.value = await api.resources()
  } catch (err) {
    storageError.value = (err as Error).message
  }
}

onMounted(async () => {
  await Promise.all([loadStorage(), loadProxy(), loadAdvanced(), loadDbas(false)])
})

watch(active, async (section) => {
  if (section === 'storage') await loadStorage()
  if (section === 'dbas') await loadDbas(true)
  if (section === 'network') await loadProxy()
  if (section === 'advanced') await loadAdvanced()
})
</script>

<template>
  <div class="page-head">
    <div>
      <h1>设置</h1>
      <div class="sub">AI 服务、存储位置、网络与高级选项。日常使用只需要前两项。</div>
    </div>
  </div>

  <div class="row" style="margin-bottom: 14px">
    <button
      v-for="item in sections"
      :key="item.id"
      class="btn sm"
      :class="{ primary: active === item.id, ghost: active !== item.id }"
      @click="go(item.id)"
    >
      {{ item.label }}
    </button>
  </div>

  <!-- AI 服务 -->
  <template v-if="active === 'providers'">
    <ProvidersView />
  </template>

  <!-- 存储 -->
  <template v-else-if="active === 'storage'">
    <div v-if="storageError" class="notice err" style="margin-bottom: 12px">{{ storageError }}</div>
    <div v-if="storageMessage" class="notice ok" style="margin-bottom: 12px">{{ storageMessage }}</div>

    <div class="grid cols-4">
      <div class="card"><div class="metric"><span class="label">当前数据位置</span><span class="mono small">{{ storage?.default_data_root }}</span></div></div>
      <div class="card"><div class="metric"><span class="label">可用空间</span><span class="value">{{ formatBytes(storage?.free_bytes) }}</span></div></div>
      <div class="card"><div class="metric"><span class="label">总容量</span><span class="value">{{ formatBytes(storage?.total_bytes) }}</span></div></div>
      <div class="card"><div class="metric"><span class="label">用户自定义</span><span class="badge" :class="storage?.custom_data_root ? 'ok' : 'muted'">{{ storage?.custom_data_root ? '已设置' : '使用默认' }}</span></div></div>
    </div>

    <section class="card" style="margin-top: 14px">
      <div class="card-head"><h2>数据保存位置</h2></div>
      <label class="field">
        绝对路径（可直接输入或粘贴）
        <input v-model="path" class="mono" placeholder="/Volumes/Storage/ResearchData 或 D:\ResearchData" />
      </label>
      <div class="row wrap" style="margin-top: 10px">
        <button class="btn primary" :disabled="busy" @click="openDiskSelector">选择磁盘和目录</button>
        <button class="btn" :disabled="busy" @click="probePath">检查路径</button>
        <button class="btn ghost" @click="openBrowser()">浏览文件夹</button>
        <button v-if="probe?.creatable" class="btn" :disabled="busy" @click="createDir">创建目录</button>
        <button class="btn primary" :disabled="busy" @click="saveRoot">保存为默认位置</button>
        <button class="btn ghost" :disabled="busy" @click="resetRoot">恢复配置文件默认</button>
      </div>

      <div v-if="browse" class="notice info" style="margin-top: 10px">
        <div class="row wrap">
          <button class="btn sm ghost" @click="browse = null">关闭</button>
          <button v-if="browse.parent" class="btn sm ghost" @click="openBrowser(browse.parent)">↑ 上一级</button>
          <span class="mono small">{{ browse.path }}</span>
        </div>
        <div v-if="browse.error" class="small muted">{{ browse.error }}</div>
        <div class="browse-list">
          <button
            v-for="entry in browse.entries"
            :key="entry.path"
            class="btn sm ghost browse-entry"
            @click="openBrowser(entry.path)"
          >
            📁 {{ entry.name }}
          </button>
          <button class="btn sm" @click="pickDirectory(browse.path)">选择当前目录</button>
        </div>
      </div>

      <div v-if="probe" class="notice" :class="statusClass[probe.status] ?? 'warn'" style="margin-top: 10px">
        <div>
          <span class="badge" :class="statusClass[probe.status] ?? 'warn'">{{ statusLabels[probe.status] ?? probe.status }}</span>
          <span class="small" style="margin-left: 8px">{{ probe.detail }}</span>
        </div>
        <div class="small muted" style="margin-top: 4px">
          {{ probe.expanded_path }} · 剩余 {{ formatBytes(probe.free_bytes) }} / {{ formatBytes(probe.total_bytes) }}
          <span v-if="probe.is_external_volume"> · 外置卷</span>
          <span v-if="probe.mount_point"> · 挂载点 {{ probe.mount_point }}</span>
        </div>
      </div>

      <div v-if="previewLines.length" style="margin-top: 10px">
        <div class="small muted">目录结构预览（不会创建目录）：</div>
        <pre class="mono small preview">{{ previewLines.join('\n') }}</pre>
      </div>

      <p class="small muted" style="margin-top: 10px">
        保存只影响之后确认的新计划。正在下载和历史任务使用其确认时冻结的路径，
        不会被移动，也不会因为改设置而中断。
      </p>
    </section>

    <div class="grid cols-2" style="margin-top: 14px">
      <section class="card">
        <div class="card-head"><h2>目录占用</h2></div>
        <table>
          <thead><tr><th>目录</th><th class="num">占用</th></tr></thead>
          <tbody>
            <tr v-for="[key, label] in dirs" :key="key">
              <td>{{ label }} <div class="mono small muted">{{ (usage?.[key] as Record<string, unknown> | undefined)?.path }}</div></td>
              <td class="num">{{ formatBytes((usage?.[key] as Record<string, unknown> | undefined)?.bytes as number) }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="card stack">
        <div class="card-head"><h2>迁移已有数据</h2></div>
        <label class="field">请求 ID<input v-model="migrateForm.requestId" class="mono" placeholder="plan-xxx-v1" /></label>
        <label class="field">目标根<input v-model="migrateForm.targetRoot" class="mono" /></label>
        <div class="row">
          <button class="btn" :disabled="busy" @click="migrateForm.dryRun = true; migrate()">演练</button>
          <button class="btn primary" :disabled="busy" @click="migrateForm.dryRun = false; migrate()">执行迁移</button>
        </div>
        <p class="small muted">迁移前会检查任务状态与目标空间；复制后重算 sha256 一致才替换记录。</p>
        <div v-if="migrateResult" class="notice" :class="migrateResult.ok ? 'ok' : 'err'">
          dry_run={{ String(migrateResult.dry_run) }} · moved={{ migrateResult.moved }} ·
          skipped={{ migrateResult.skipped }} · failed={{ migrateResult.failed }}
        </div>
      </section>
    </div>

    <!-- 安装程序式磁盘选择器：先选磁盘，再选目录 -->
    <div
      v-if="showDiskSelector"
      style="position: fixed; inset: 0; background: rgba(16, 20, 30, 0.55); display: flex; align-items: center; justify-content: center; z-index: 60; padding: 18px"
    >
      <div class="card" style="width: min(920px, 96vw); max-height: 88vh; overflow: auto">
        <div class="card-head">
          <h2>选择数据保存位置</h2>
          <button class="btn sm ghost" @click="showDiskSelector = false">关闭</button>
        </div>

        <div v-if="diskMessage" class="notice warn" style="margin-bottom: 10px">{{ diskMessage }}</div>

        <template v-if="diskStage === 'disk'">
          <p class="small muted">第一步：选择磁盘。容量与可写状态来自当前挂载卷的真实探测。</p>
          <div v-if="!disks.length" class="empty">没有发现可用磁盘（平台 {{ diskPlatform }}）。</div>
          <div class="stack">
            <button
              v-for="disk in disks"
              :key="disk.disk_id"
              class="card tight"
              style="text-align: left; cursor: pointer; border: 1px solid var(--border, #ddd)"
              @click="selectDisk(disk)"
            >
              <div class="spread">
                <div>
                  <strong>{{ disk.label || disk.name }}</strong>
                  <span class="badge muted" style="margin-left: 6px">{{ diskKinds[disk.kind] ?? disk.kind }}</span>
                  <span class="badge" :class="diskStatusClass(disk.status)" style="margin-left: 4px">
                    {{ diskStatuses[disk.status] ?? disk.status }}
                  </span>
                </div>
                <span class="small muted mono">{{ disk.mount_point }}</span>
              </div>
              <div class="bar" style="margin-top: 8px"><span :style="{ width: `${diskPercent(disk)}%` }" /></div>
              <div class="meta">
                <span>总容量 {{ formatBytes(disk.total_bytes) }}</span>
                <span>已用 {{ formatBytes(disk.used_bytes) }}</span>
                <span>可用 {{ formatBytes(disk.free_bytes) }}</span>
                <span>文件系统 {{ disk.filesystem || '—' }}</span>
                <span v-if="disk.removable">可移动</span>
              </div>
            </button>
          </div>
        </template>

        <template v-else>
          <div class="row wrap" style="margin-bottom: 8px">
            <button class="btn sm ghost" @click="backToDiskStage">← 重新选择磁盘</button>
            <span class="badge ok">{{ selectedDisk?.label || selectedDisk?.name }}</span>
            <span class="mono small">{{ selectedDisk?.mount_point }}</span>
          </div>
          <p class="small muted">第二步：选择目录。默认是磁盘根目录下的 ResearchData，可浏览、创建或直接粘贴完整路径。</p>

          <div class="row wrap">
            <button v-if="diskBrowse?.parent" class="btn sm ghost" @click="diskUp">↑ 上一级</button>
            <span class="mono small">{{ diskBrowse?.path ?? diskPath }}</span>
          </div>
          <div class="browse-list" style="margin-top: 8px">
            <button
              v-for="entry in diskBrowse?.entries ?? []"
              :key="entry.path"
              class="btn sm ghost browse-entry"
              @click="pickDiskDirectory(entry.path)"
            >
              📁 {{ entry.name }}
            </button>
            <span v-if="!(diskBrowse?.entries ?? []).length" class="small muted">没有子目录。</span>
          </div>

          <div class="row wrap" style="margin-top: 10px">
            <input v-model="newFolderName" placeholder="新文件夹名称" style="width: 180px" />
            <button class="btn sm" :disabled="busy" @click="makeFolder">新建文件夹</button>
          </div>

          <label class="field" style="margin-top: 10px">
            完整路径（可粘贴）
            <input v-model="diskPath" class="mono" @change="checkDiskPath" />
          </label>
          <div class="row wrap" style="margin-top: 6px">
            <button class="btn sm ghost" :disabled="busy" @click="checkDiskPath">检查路径</button>
            <span v-if="diskProbe" class="badge" :class="statusClass[diskProbe.status] ?? 'warn'">
              {{ statusLabels[diskProbe.status] ?? diskProbe.status }}
            </span>
            <span v-if="diskProbe" class="small muted">
              剩余 {{ formatBytes(diskProbe.free_bytes) }} / {{ formatBytes(diskProbe.total_bytes) }}
            </span>
          </div>
          <div v-if="diskProbe" class="small muted" style="margin-top: 4px">{{ diskProbe.detail }}</div>

          <div class="notice info" style="margin-top: 12px">
            <div><strong>目标磁盘：</strong>{{ selectedDisk?.label || selectedDisk?.name }}</div>
            <div><strong>目标目录：</strong><span class="mono small">{{ diskPath }}</span></div>
            <div><strong>剩余空间：</strong>{{ formatBytes(diskProbe?.free_bytes ?? selectedDisk?.free_bytes) }}</div>
          </div>

          <div class="row wrap" style="margin-top: 12px">
            <button class="btn ghost" @click="backToDiskStage">返回</button>
            <button class="btn primary" :disabled="busy" @click="confirmDiskPath">使用此目录</button>
          </div>
        </template>
      </div>
    </div>
  </template>

  <!-- DBAS 集成 -->
  <template v-else-if="active === 'dbas'">
    <div v-if="dbasError" class="notice err" style="margin-bottom: 12px">{{ dbasError }}</div>
    <div v-if="dbasMessage" class="notice ok" style="margin-bottom: 12px">{{ dbasMessage }}</div>

    <div class="grid cols-4">
      <div class="card"><div class="metric"><span class="label">启用状态</span><span class="badge" :class="dbasForm.enabled ? 'ok' : 'muted'">{{ dbasForm.enabled ? '已启用' : '未启用' }}</span></div></div>
      <div class="card"><div class="metric"><span class="label">可连接</span><span class="badge" :class="dbasStatus?.reachable ? 'ok' : 'warn'">{{ dbasStatus?.reachable ? '是' : '否' }}</span><span class="hint">{{ dbasStatus?.probe ?? '—' }}</span></div></div>
      <div class="card"><div class="metric"><span class="label">项目目录</span><span class="badge" :class="dbasStatus?.project_root_exists ? 'ok' : 'err'">{{ dbasStatus?.project_root_exists ? '存在' : '缺失' }}</span></div></div>
      <div class="card"><div class="metric"><span class="label">目录库</span><span class="badge" :class="dbasStatus?.catalog_exists ? 'ok' : 'muted'">{{ dbasStatus?.catalog_exists ? '已建立' : '尚未建立' }}</span></div></div>
    </div>

    <section class="card" style="margin-top: 14px">
      <div class="card-head"><h2>连接配置</h2></div>
      <label class="small muted" style="display: flex; gap: 6px; align-items: center; margin-bottom: 8px">
        <input v-model="dbasForm.enabled" type="checkbox" /> 启用 RDH → DBAS 数据交接
      </label>
      <label class="field">
        DBAS 项目目录（含 src/dbas 与 data/catalog.db）
        <input v-model="dbasForm.project_root" class="mono" placeholder="/Users/you/Desktop/era5数据dbas" />
      </label>
      <label class="field">
        Python 解释器（留空则用项目内 .venv/bin/python）
        <input v-model="dbasForm.python" class="mono" placeholder=".venv/bin/python 或 python3" />
      </label>
      <div class="grid cols-3">
        <label class="field">目标 Dataset ID（可留空）<input v-model="dbasForm.dataset_id" class="mono" placeholder="era5_cloud_water" /></label>
        <label class="field">目标 Volume ID（可留空）<input v-model="dbasForm.volume_id" class="mono" placeholder="rdh-downloads" /></label>
        <label class="field">导入方式
          <select v-model="dbasForm.mode">
            <option value="reference">引用路径（不复制）</option>
            <option value="copy">复制到 DBAS 目录</option>
          </select>
        </label>
      </div>
      <label class="field">
        复制模式的目标目录（仅 copy 模式使用）
        <input v-model="dbasForm.target_dir" class="mono" placeholder="留空则用 DBAS 默认 downloads" />
      </label>
      <label class="small muted" style="display: flex; gap: 6px; align-items: center; margin: 8px 0">
        <input v-model="dbasForm.auto_import" type="checkbox" /> 下载与验证全部通过后自动提交 DBAS
      </label>
      <div class="row wrap">
        <button class="btn primary" @click="saveDbas">保存配置</button>
        <button class="btn" :disabled="busy" @click="loadDbas(true)">测试连接</button>
        <button class="btn ghost" :disabled="busy" @click="syncDbasQueue">同步待处理交接</button>
      </div>
      <p class="small muted" style="margin-top: 8px">
        DBAS 不可用时，下载任务仍会正常完成；导入请求保存在 RDH 队列中，DBAS 恢复后可重试。
      </p>
    </section>

    <div class="grid cols-2" style="margin-top: 14px">
      <section class="card">
        <div class="card-head"><h2>交接队列</h2></div>
        <table>
          <thead><tr><th>状态</th><th class="num">数量</th></tr></thead>
          <tbody>
            <tr v-for="(count, state) in dbasStatus?.queue ?? {}" :key="state">
              <td class="mono small">{{ state }}</td>
              <td class="num">{{ count }}</td>
            </tr>
            <tr v-if="!Object.keys(dbasStatus?.queue ?? {}).length"><td colspan="2" class="small muted">暂无记录</td></tr>
          </tbody>
        </table>
      </section>
      <section class="card">
        <div class="card-head"><h2>最近交接</h2></div>
        <table>
          <thead><tr><th>时间</th><th>Dataset</th><th>状态</th></tr></thead>
          <tbody>
            <tr v-for="row in dbasStatus?.recent ?? []" :key="row.import_id">
              <td class="mono small">{{ row.updated_at }}</td>
              <td class="small">{{ row.remote_dataset_id ?? row.dataset_id }}</td>
              <td class="small">{{ row.state }}</td>
            </tr>
            <tr v-if="!(dbasStatus?.recent ?? []).length"><td colspan="3" class="small muted">暂无记录</td></tr>
          </tbody>
        </table>
      </section>
    </div>
  </template>

  <!-- 网络 -->
  <template v-else-if="active === 'network'">
    <section class="card">
      <div class="card-head">
        <h2>代理</h2>
        <span class="badge" :class="proxyInfo?.effective ? 'ok' : 'muted'">
          {{ proxyInfo?.effective ? '经过代理' : '直连' }}
        </span>
      </div>
      <dl class="kv">
        <dt>系统代理</dt>
        <dd>
          <span v-if="proxyInfo?.system.configured" class="mono">{{ proxyInfo.system.url }}</span>
          <span v-else class="muted">未检测到（{{ proxyInfo?.system.platform }}）</span>
        </dd>
        <dt>RDH 实际生效</dt>
        <dd class="mono">{{ proxyInfo?.effective ?? '直连（未使用代理）' }}</dd>
      </dl>
      <div class="form-grid" style="margin-top: 10px">
        <label class="field">
          模式
          <select v-model="proxyForm.mode">
            <option value="system">跟随系统</option>
            <option value="manual">手动填写</option>
            <option value="none">不使用代理</option>
          </select>
        </label>
        <label class="field">
          代理地址
          <input
            v-model="proxyForm.url"
            class="mono"
            :disabled="proxyForm.mode !== 'manual'"
            placeholder="http://127.0.0.1:7890 或 socks5://127.0.0.1:1080"
          />
        </label>
      </div>
      <div class="row" style="margin-top: 10px">
        <button class="btn" @click="saveProxy">保存</button>
        <button v-if="proxyInfo?.suggested_url" class="btn" @click="useSystemProxy">使用该代理</button>
        <button class="btn ghost" @click="testProxy">测试链路</button>
        <span v-if="proxyMessage" class="small muted">{{ proxyMessage }}</span>
      </div>
      <p class="small muted" style="margin-top: 8px">
        {{ proxyInfo?.note }} RDH 只读取系统代理，不会修改系统网络配置。
        单个数据源也可以在 <code>sources.yaml</code> 的 <code>extensions["network.proxy"]</code>
        里配置专属代理；一个源配错不影响其它源。
      </p>
    </section>
  </template>

  <!-- 高级 -->
  <template v-else>
    <section class="card">
      <div class="card-head"><h2>运行信息</h2></div>
      <dl class="kv">
        <dt>版本</dt><dd class="mono">{{ health?.version ?? '—' }}</dd>
        <dt>数据库</dt><dd class="mono small">{{ (health?.runtime as Record<string, unknown> | undefined)?.db_path }}</dd>
        <dt>状态根</dt><dd class="mono small">{{ (health?.runtime as Record<string, unknown> | undefined)?.storage_root }}</dd>
        <dt>AI 服务数</dt><dd>{{ health?.providers ?? '—' }}</dd>
        <dt>空闲空间</dt><dd>{{ formatBytes(Number(resources?.free_bytes ?? 0)) }}</dd>
      </dl>
    </section>

    <section class="card" style="margin-top: 14px">
      <div class="card-head"><h2>诊断已并入 AI 助手</h2></div>
      <p class="small">
        原来的「高级诊断」页面已移除：网络测速、数据源连通性、存储诊断、失败文件分析都由
        AI 助手调用真实的后端工具完成，并给出一句结论 + 建议动作。
      </p>
      <RouterLink to="/assistant" class="btn primary sm">打开 AI 助手</RouterLink>
    </section>
  </template>
</template>

<style scoped>
.browse-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
  max-height: 220px;
  overflow-y: auto;
}
.browse-entry {
  font-family: inherit;
}
.preview {
  background: #f8fafc;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  padding: 8px;
  white-space: pre-wrap;
  margin-top: 4px;
}
</style>
