// 与本地 FastAPI 通信的唯一出口。所有请求同源（生产由后端托管，开发由 Vite 代理）。
import type {
  BenchmarkSummary,
  BrowseResponse,
  DashboardResponse,
  DbasHandoffResult,
  DbasImportRecord,
  DbasSettings,
  DbasStatus,
  DiskBrowseResponse,
  DiskCreateDirResponse,
  DiskListResponse,
  DiskProbeResponse,
  DownloadPlan,
  DownloadSnapshot,
  DownloadView,
  HealthResponse,
  JobRecord,
  Provider,
  ProviderPreset,
  SnapshotFrame,
  SourceDescription,
  SourceRuntimeStatus,
  SourceSetupCard,
  StorageConfigResponse,
  StorageProbe,
  TaskRow,
  ValidationReport,
  ViewDetail
} from './types'

export class ApiError extends Error {
  readonly code: string
  readonly detail: unknown

  constructor(message: string, code: string, detail: unknown) {
    super(message)
    this.code = code
    this.detail = detail
  }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    headers: { 'content-type': 'application/json', ...init.headers },
    ...init
  })
  if (response.status === 204) {
    return undefined as T
  }
  const text = await response.text()
  let payload: unknown = {}
  if (text) {
    try {
      payload = JSON.parse(text)
    } catch {
      // 非 JSON（网关错误页/代理 502）不应把 SyntaxError 抛给调用方。
      payload = {}
    }
  }
  if (!response.ok) {
    const envelope = (payload as { error?: { code?: string; message?: string; detail?: unknown } }).error
    const detail = (payload as { detail?: unknown }).detail
    throw new ApiError(
      envelope?.message ?? (typeof detail === 'string' ? detail : `HTTP ${response.status}`),
      envelope?.code ?? `http_${response.status}`,
      envelope?.detail ?? detail ?? null
    )
  }
  return payload as T
}

const get = <T>(path: string) => request<T>(path)
const post = <T>(path: string, body?: unknown) =>
  request<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) })
const patch = <T>(path: string, body: unknown) =>
  request<T>(path, { method: 'PATCH', body: JSON.stringify(body) })
const put = <T>(path: string, body: unknown) =>
  request<T>(path, { method: 'PUT', body: JSON.stringify(body) })
const del = <T>(path: string) => request<T>(path, { method: 'DELETE' })

export const api = {
  health: () => get<HealthResponse>('/api/health'),
  powerStatus: () => get<import('./types').KeepAwakeStatus>('/api/system/power'),
  agentBootstrap: () => get<import('./types').AgentBootstrap>('/api/agent/bootstrap'),
  agentHealth: () => get<import('./types').AgentHealth>('/api/agent/health'),
  agentSkills: () =>
    get<{ count: number; skills: import('./types').AgentSkill[] }>('/api/agent/skills'),
  profiles: (query = '') =>
    get<{ count: number; profiles: import('./types').AgentProfileRow[] }>(
      `/api/profiles${query ? `?q=${encodeURIComponent(query)}` : ''}`
    ),
  policies: () =>
    get<{
      count: number
      registry_version: string
      policies: import('./types').AgentPolicyRow[]
    }>('/api/policies'),
  setupStatus: () => get<import('./types').SetupStatus>('/api/setup/status'),
  completeSetup: () => post<{ completed_at: string }>('/api/setup/complete'),
  dashboard: () => get<DashboardResponse>('/api/system/dashboard'),
  workers: () => get<Record<string, unknown>>('/api/system/workers'),
  resources: () => get<Record<string, unknown>>('/api/system/resources'),
  logs: (lines = 200) => get<{ available: boolean; lines: string[] }>(`/api/system/logs?lines=${lines}`),

  providers: () =>
    get<{ providers: Provider[]; default_provider_id: string | null }>('/api/providers'),
  createProvider: (body: Record<string, unknown>) => post<Provider>('/api/providers', body),
  updateProvider: (id: string, body: Record<string, unknown>) => patch<Provider>(`/api/providers/${id}`, body),
  deleteProvider: (id: string) => del<void>(`/api/providers/${id}`),
  testProvider: (id: string) =>
    post<{ ok: boolean; model?: string; latency_ms?: number; error?: string; reply?: string }>(`/api/providers/${id}/test`),
  providerModels: (id: string) => get<{ models: string[] }>(`/api/providers/${id}/models`),
  providerPresets: () => get<{ presets: ProviderPreset[]; error?: string }>('/api/providers/presets'),
  discoverPresetModels: (body: { api_key: string; base_url?: string; protocol?: string }) =>
    post<{ ok: boolean; models?: string[]; count?: number; error?: string; detail?: unknown }>(
      '/api/providers/presets/discover',
      body
    ),
  createProviderFromPreset: (body: Record<string, unknown>) =>
    post<Provider>('/api/providers/from-preset', body),
  setDefaultProvider: (providerId: string | null) =>
    put<{ default_provider_id: string | null }>('/api/providers/default', { provider_id: providerId }),
  confirmApproval: (approvalId: string) =>
    post<Record<string, unknown>>(`/api/approvals/${approvalId}/confirm`),

  conversations: () => get<{ conversations: Array<Record<string, unknown>> }>('/api/conversations'),
  createConversation: (body: { title: string; provider_id?: string | null }) =>
    post<{ conversation_id: string }>('/api/conversations', body),
  getConversation: (id: string) => get<Record<string, unknown>>(`/api/conversations/${id}`),
  sendMessage: (id: string, body: Record<string, unknown>) =>
    post<{
      conversation_id: string
      action: string
      message: string
      questions: string[]
      plan: DownloadPlan | null
      model: string
      latency_ms: number
      tool_calls?: Array<{
        name: string
        arguments: Record<string, unknown>
        ok: boolean
        summary: string
      }>
    }>(`/api/conversations/${id}/messages`, body),

  plans: (status?: string) =>
    get<{ plans: Array<{ plan_id: string; title: string; dataset_id: string; status: string; version: number; updated_at: string }> }>(
      `/api/plans${status ? `?status=${status}` : ''}`
    ),
  plan: (id: string) => get<DownloadPlan>(`/api/plans/${id}`),
  saveDraft: (plan: Record<string, unknown>) => post<DownloadPlan>('/api/plans/drafts', { plan }),
  editPlan: (id: string, plan: Record<string, unknown>) => put<DownloadPlan>(`/api/plans/${id}`, { plan }),
  validatePlan: (id: string, stage: 'draft' | 'confirm' = 'draft') =>
    post<ValidationReport>(`/api/plans/${id}/validate`, { stage }),
  confirmPlan: (id: string, confirmedBy: string, note?: string) =>
    post<DownloadPlan>(`/api/plans/${id}/confirm`, { confirmed_by: confirmedBy, note }),
  rejectPlan: (id: string, confirmedBy: string, note?: string) =>
    post<DownloadPlan>(`/api/plans/${id}/reject`, { confirmed_by: confirmedBy, note }),
  planVersions: (id: string) => get<{ versions: Array<Record<string, unknown>> }>(`/api/plans/${id}/versions`),
  probeRoutes: (id: string) => post<{ decisions: Array<Record<string, unknown>> }>(`/api/plans/${id}/routes/probe`),
  qualifyRoute: (id: string, routeId: string, benchmarkUrl?: string) =>
    post<Record<string, unknown>>(`/api/plans/${id}/routes/qualify`, {
      route_id: routeId,
      benchmark_url: benchmarkUrl || null
    }),
  planValidations: (id: string) =>
    get<{ validations: ValidationReport[] }>(`/api/plans/${id}/validations`),
  storagePreview: (id: string) =>
    get<{ root: string; targets: Array<Record<string, unknown>>; estimated_bytes: number }>(`/api/plans/${id}/storage-preview`),

  createJob: (planId: string, runNow = true, maxWorkers?: number) =>
    post<Record<string, unknown>>('/api/jobs', { plan_id: planId, run_now: runNow, max_workers: maxWorkers ?? null }),
  jobs: () => get<{ jobs: JobRecord[] }>('/api/jobs'),
  stopJob: (id: string) => post<Record<string, unknown>>(`/api/jobs/${id}/stop`),

  snapshot: (planId?: string) =>
    get<DownloadSnapshot>(`/api/downloads/snapshot${planId ? `?plan_id=${planId}` : ''}`),
  tasks: (planId?: string) =>
    get<{ tasks: TaskRow[] }>(`/api/downloads/tasks${planId ? `?plan_id=${planId}` : ''}`),
  taskAction: (taskId: string, action: 'pause' | 'resume' | 'cancel' | 'retry', reason?: string) =>
    post<Record<string, unknown>>(`/api/downloads/tasks/${taskId}/${action}`, { reason }),
  taskEvents: (taskId: string) => get<Record<string, unknown>>(`/api/downloads/tasks/${taskId}/events`),
  setPriority: (taskId: string, priority: 'low' | 'normal' | 'high') =>
    patch<Record<string, unknown>>(`/api/downloads/tasks/${taskId}/priority`, { priority }),

  quickDownload: (body: { url: string; size_bytes: number; name: string; title?: string }) =>
    post<{ request_id: string; plan_id: string; task_ids: string[]; running: boolean }>(
      '/api/downloads/quick',
      body
    ),

  validationReport: (requestId: string) => get<Record<string, unknown>>(`/api/validation/${requestId}`),

  // 用户级下载视图（第三轮）
  downloadViews: (includeArchived = false) =>
    get<{ views: DownloadView[] }>(`/api/downloads/views${includeArchived ? '?include_archived=true' : ''}`),
  downloadView: (viewId: string) => get<ViewDetail>(`/api/downloads/views/${viewId}`),
  revalidateView: (viewId: string) =>
    post<{ conclusion: string; total: number; passed: number; failed: number; unknown: number }>(
      `/api/downloads/views/${viewId}/revalidate`
    ),
  retryFailed: (viewId: string) =>
    post<{ requeued: string[]; started: boolean; message: string }>(
      `/api/downloads/views/${viewId}/retry-failed`
    ),
  archiveView: (viewId: string) =>
    post<{ archived: boolean; message: string }>(`/api/downloads/views/${viewId}/archive`),
  unarchiveView: (viewId: string) =>
    post<{ archived: boolean; message: string }>(`/api/downloads/views/${viewId}/unarchive`),
  revealView: (viewId: string) =>
    post<{ ok: boolean; path: string; detail: string }>(`/api/downloads/views/${viewId}/reveal`),
  cleanupFiles: (viewId: string, confirm = false) =>
    post<{
      dry_run: boolean
      files: number
      bytes: number
      message: string
      verified?: boolean
      still_present?: string[]
      archived?: boolean
      targets?: Array<Record<string, unknown>>
    }>(
      `/api/downloads/views/${viewId}/cleanup-files`,
      { confirm }
    ),
  renameFiles: (viewId: string, confirm = false) =>
    post<{ dry_run: boolean; files: number; message: string; failed?: string[] }>(
      `/api/downloads/views/${viewId}/rename-files`,
      { confirm }
    ),

  sourceStatus: () =>
    get<{ sources: SourceRuntimeStatus[]; config_ready: boolean; config_error: string | null }>(
      '/api/sources/status'
    ),
  pauseSource: (sourceId: string, paused = true, reason?: string) =>
    post<Record<string, unknown>>(`/api/sources/${sourceId}/${paused ? 'pause' : 'resume'}`, {
      paused,
      reason
    }),

  sources: () => get<{ ready: boolean; error: string | null; sources: SourceDescription[] }>('/api/sources'),
  sourcesSetup: () => get<{ sources: SourceSetupCard[] }>('/api/sources/setup'),
  testSourceSetup: (sourceId: string) =>
    post<{
      source_id: string
      state: string
      probed: boolean
      latency_ms: number | null
      http_status: number | null
      reason?: string | null
      hint?: string
    }>(`/api/sources/setup/${sourceId}/test`),
  policy: () => get<Record<string, unknown>>('/api/sources/policy'),
  proxySettings: () =>
    get<{
      mode: 'system' | 'manual' | 'none'
      manual_url: string | null
      effective: string | null
      suggested_url: string | null
      system: { configured: boolean; url: string | null; source: string | null; platform: string }
      socks_support: boolean
      note: string
    }>('/api/network/proxy'),
  saveProxySettings: (body: { mode: 'system' | 'manual' | 'none'; url?: string | null }) =>
    put<Record<string, unknown>>('/api/network/proxy', body),
  testProxy: () =>
    post<{
      state: string
      reason?: string | null
      latency_ms: number | null
      http_status: number | null
      via_proxy?: boolean
      target?: string
    }>('/api/network/proxy/test'),

  benchmarks: () => get<{ records: Array<Record<string, unknown>> }>('/api/benchmarks'),
  runBenchmark: (body: Record<string, unknown>) => post<BenchmarkSummary>('/api/benchmarks', body),

  storageConfig: () => get<StorageConfigResponse>('/api/storage/config'),
  storageUsage: () => get<Record<string, unknown>>('/api/storage/usage'),
  validateStorage: (path: string, requiredBytes = 0) =>
    post<{ ok: boolean; detail: string }>('/api/storage/validate', { path, required_bytes: requiredBytes }),
  probeStorage: (path: string, requiredBytes = 0) =>
    post<StorageProbe>('/api/storage/probe', { path, required_bytes: requiredBytes }),
  browseStorage: (path: string | null) =>
    post<BrowseResponse>('/api/storage/browse', { path }),
  createStorageDir: (path: string) => post<StorageProbe>('/api/storage/create-dir', { path }),
  saveStorageSettings: (defaultRoot: string | null) =>
    put<{ saved: { default_root: string | null }; default_data_root: string; note: string }>(
      '/api/storage/settings',
      { default_root: defaultRoot }
    ),
  storageStructurePreview: (root?: string) =>
    get<{ root: string; example_directory: string; example_file: string; lines: string[] }>(
      `/api/storage/preview${root ? `?root=${encodeURIComponent(root)}` : ''}`
    ),

  // 磁盘选择器（安装程序式两阶段：先选磁盘，再选目录）
  storageDisks: (includeNetwork = false) =>
    get<DiskListResponse>(`/api/storage/disks${includeNetwork ? '?include_network=true' : ''}`),
  browseDisk: (diskId: string, path?: string | null) =>
    post<DiskBrowseResponse>('/api/storage/disks/browse', { disk_id: diskId, path: path ?? null }),
  probeDisk: (diskId: string, requiredBytes = 0) =>
    post<DiskProbeResponse>('/api/storage/disks/probe', {
      disk_id: diskId,
      required_bytes: requiredBytes
    }),
  createDiskDir: (diskId: string, parent: string, name: string) =>
    post<DiskCreateDirResponse>('/api/storage/disks/create-dir', {
      disk_id: diskId,
      parent,
      name
    }),

  // DBAS 交接
  dbasStatus: (probe = false) =>
    probe
      ? post<DbasStatus>('/api/integrations/dbas/probe', {})
      : get<DbasStatus>('/api/integrations/dbas/status'),
  saveDbasSettings: (body: Partial<DbasSettings>) =>
    put<{ saved: DbasSettings; status: DbasStatus }>('/api/integrations/dbas/settings', body),
  exportToDbas: (viewId: string, body: Record<string, unknown> = {}) =>
    post<DbasHandoffResult>(`/api/integrations/dbas/export/${encodeURIComponent(viewId)}`, body),
  sendToDbas: (viewId: string, body: Record<string, unknown> = {}) =>
    post<DbasHandoffResult>(`/api/integrations/dbas/send/${encodeURIComponent(viewId)}`, body),
  dbasImports: (viewId?: string, limit = 50) =>
    get<{ imports: DbasImportRecord[] }>(
      `/api/integrations/dbas/imports?limit=${limit}${viewId ? `&view_id=${encodeURIComponent(viewId)}` : ''}`
    ),
  retryDbasImport: (importId: string) =>
    post<{ import: DbasImportRecord | null; result: Record<string, unknown> }>(
      `/api/integrations/dbas/imports/${encodeURIComponent(importId)}/retry`
    ),
  syncDbas: (limit = 10) =>
    post<{ attempted: number; results: Array<Record<string, unknown>> }>(
      '/api/integrations/dbas/sync',
      { limit }
    ),
  migrateStorage: (requestId: string, targetRoot: string, dryRun = true) =>
    post<Record<string, unknown>>('/api/storage/migrate', { request_id: requestId, target_root: targetRoot, dry_run: dryRun })
}

export function openDownloadSocket(
  onFrame: (frame: SnapshotFrame) => void,
  planId?: string,
  since?: number
): WebSocket {
  const protocol = window.location.protocol === 'https:' ? 'wss' : 'ws'
  const params = new URLSearchParams()
  if (planId) params.set('plan_id', planId)
  if (since && since > 0) params.set('since', String(since))
  const query = params.toString() ? `?${params.toString()}` : ''
  const socket = new WebSocket(`${protocol}://${window.location.host}/ws/downloads${query}`)
  socket.onmessage = (event) => {
    try {
      onFrame(JSON.parse(event.data) as SnapshotFrame)
    } catch {
      // 忽略无法解析的帧；快照会重新对齐
    }
  }
  return socket
}

export function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  if (value < 1024) return `${value} B`
  const units = ['KiB', 'MiB', 'GiB', 'TiB']
  let size = value / 1024
  let index = 0
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024
    index += 1
  }
  return `${size.toFixed(size >= 100 ? 0 : 1)} ${units[index]}`
}

export function formatRate(value: number | null | undefined): string {
  if (!value) return '—'
  return `${formatBytes(value)}/s`
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return '—'
  if (seconds < 60) return `${Math.round(seconds)} s`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} 分 ${Math.round(seconds % 60)} 秒`
  const hours = Math.floor(minutes / 60)
  return `${hours} 时 ${minutes % 60} 分`
}

export interface ToolEventPayload {
  name: string
  arguments: Record<string, unknown>
  ok: boolean
  summary: string
  detail?: Record<string, unknown>
}

export interface StreamHandlers {
  onMeta?: (data: { conversation_id: string; model?: string | null }) => void
  onDelta?: (text: string) => void
  onTool?: (tool: ToolEventPayload) => void
  onFinal?: (data: Record<string, unknown>) => void
  onError?: (message: string, code?: string) => void
}

/** 用 fetch + ReadableStream 消费 SSE（EventSource 不支持 POST）。 */
export async function streamMessage(
  conversationId: string,
  body: Record<string, unknown>,
  handlers: StreamHandlers,
  signal?: AbortSignal
): Promise<void> {
  const response = await fetch(`/api/conversations/${conversationId}/messages/stream`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
    signal
  })
  if (!response.ok || !response.body) {
    const text = await response.text()
    let message = `HTTP ${response.status}`
    try {
      const payload = JSON.parse(text) as { error?: { message?: string } }
      message = payload.error?.message ?? message
    } catch {
      // 保持原始状态码
    }
    throw new ApiError(message, `http_${response.status}`, null)
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  const dispatch = (block: string) => {
    let event = 'message'
    const dataLines: string[] = []
    for (const line of block.split('\n')) {
      if (line.startsWith('event:')) event = line.slice(6).trim()
      else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
    }
    if (!dataLines.length) return
    let data: Record<string, unknown>
    try {
      data = JSON.parse(dataLines.join('\n')) as Record<string, unknown>
    } catch {
      return
    }
    if (event === 'meta') handlers.onMeta?.(data as { conversation_id: string; model?: string | null })
    else if (event === 'delta') handlers.onDelta?.(String(data.text ?? ''))
    else if (event === 'tool') handlers.onTool?.(data as unknown as ToolEventPayload)
    else if (event === 'final') handlers.onFinal?.(data)
    else if (event === 'error') handlers.onError?.(String(data.message ?? '未知错误'), String(data.code ?? ''))
  }

  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    let boundary = buffer.indexOf('\n\n')
    while (boundary !== -1) {
      dispatch(buffer.slice(0, boundary))
      buffer = buffer.slice(boundary + 2)
      boundary = buffer.indexOf('\n\n')
    }
  }
  if (buffer.trim()) dispatch(buffer)
}
