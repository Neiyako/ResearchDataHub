// 与后端 FastAPI 响应保持一致的传输层类型。
// 只声明前端实际消费的字段；后端多返回字段不影响使用。

export interface HealthResponse {
  status: string
  version: string
  runtime: Record<string, unknown>
  providers: number
}

/** 后端防休眠/防挂起状态（platform/power.py）。 */
export interface KeepAwakeStatus {
  active: boolean
  status: 'idle' | 'active' | 'disabled' | 'unavailable'
  backend: string | null
  supported: boolean
  disabled: boolean
  leases: number
  detail: string | null
  platform: string
}

export interface DownloadSnapshot {
  plan_id: string | null
  counts: Record<string, number>
  total_tasks: number
  remaining_tasks: number
  completed_tasks: number
  failed_tasks: number
  quarantined_tasks: number
  completed_files: number
  completed_bytes: number
  expected_bytes: number
  throughput_bps: number
  active_workers: number
  eta_seconds: number | null
  generated_at: string
}

export interface TaskRow {
  task_id: string
  plan_id: string
  request_id: string
  state: string
  priority: number
  attempt: number
  max_attempts: number
  started_at: string | null
  finished_at: string | null
  last_error: string | null
  worker_id: string | null
  file_name: string
  size_bytes: number
  source_id: string
  access_route: string
}

export interface DashboardResponse {
  downloads: DownloadSnapshot
  views: DownloadView[]
  plans: Array<{
    plan_id: string
    title: string
    status: string
    version: number
    updated_at: string
  }>
  jobs: JobRecord[]
  storage: {
    root: string
    state_root?: string
    usable: boolean
    free_bytes: number | null
    total_bytes: number | null
  }
  sources: SourceRuntimeStatus[]
  sources_ready: boolean
  sources_error: string | null
}

export interface JobRecord {
  job_id: string
  plan_id: string
  plan_version: number
  state: string
  error: string | null
  acquisition_plan_id?: string | null
  created_at: string
  updated_at: string
}

export interface Provider {
  provider_id: string
  label: string
  protocol: string
  base_url: string
  default_model: string
  models: string[]
  timeout_seconds: number
  max_output_tokens: number | null
  temperature: number | null
  supports_temperature: boolean
  has_secret: boolean
  credential_backend: string | null
  created_at: string
  updated_at: string
}

export interface SourceSetupCard {
  source_id: string
  label: string
  provider: string
  auth_kind: string
  docs_url: string
  setup_steps: string[]
  implemented: boolean
  note: string | null
  status: string
  status_label: string
  next_action: string
  connectivity: Record<string, unknown> | null
}

export interface ProviderPreset {
  preset_id: string
  label: string
  protocol: string
  base_url: string
  model_listing: boolean
  key_url: string
  docs_url: string
  /** 厂商控制台首页（可选） */
  console_url?: string | null
  notes: string | null
  /** 目录声明能力：SUPPORTED / UNSUPPORTED / UNKNOWN */
  capabilities?: Record<string, string>
  /** 目录核对日期（YYYY-MM-DD） */
  last_verified_at?: string | null
}

export interface SetupStatus {
  first_run_completed: boolean
  completed_at: string | null
  ai: {
    configured: boolean
    provider: Provider | null
    capabilities: Record<string, string>
    secret_backend: string
    preset: string | null
  }
  sources: Array<{
    source_id: string
    label: string
    provider: string
    auth_kind: string
    status: string
    status_label?: string
    next_action?: string
    configured?: boolean
    implemented: boolean
    docs_url: string
    setup_steps: string[]
    note?: string | null
  }>
  storage: { root: string; free_gib: number; total_gib: number; writable: boolean }
  local_api: { key_path: string; exists: boolean; masked: string | null; scope: string }
  dbas: Record<string, unknown>
}

export interface ValidationFinding {
  code: string
  message: string
  severity: 'ERROR' | 'WARNING' | 'INFO'
  field: string | null
  hint: string | null
}

export interface ValidationReport {
  plan_id: string
  plan_digest: string
  passed: boolean
  findings: ValidationFinding[]
  validated_at: string
}

export interface StorageTargetView {
  target_id: string
  request_key: string
  relative_dir: string
  file_name: string
  expected_bytes: number
  full_path?: string
}

export interface DownloadPlan {
  plan_id: string
  version: number
  status: string
  title: string
  dataset_id: string
  dataset_version: string | null
  product: string | null
  product_type: string
  time_definition: string
  variables: Array<{ name: string; units: string }>
  temporal: { start: string; end: string }
  spatial: { west: number; east: number; south: number; north: number; grid_degrees: number | null }
  vertical: { kind: string; levels: number[]; units: string | null }
  routes: Array<{
    route_id: string
    source_id: string
    transport: string
    adapter: string
    qualification: string
    capability_status: string
    selected: boolean
    reason: string
  }>
  split: { granularity: string; request_count: number; file_count: number; estimated_bytes: number }
  storage: {
    root: string
    dataset_dir_template: string
    file_name_template: string
    targets: StorageTargetView[]
    estimated_bytes: number
  }
  execution: {
    workers: number
    per_source_limit: number
    max_attempts: number
    backoff_seconds: number
    priority: string
  }
  checks: string[]
  assertions: Array<{ topic: string; statement: string; kind: string; evidence: string[] }>
  policy: string
  ai_trace: { provider_id: string | null; model: string | null; generated_at: string }
  created_at: string
  updated_at: string
}

export interface BenchmarkSummary {
  target: string
  method: string
  status: string
  ok_count: number
  failed_count: number
  error_rate: number | null
  avg_throughput_bps: number | null
  peak_throughput_bps: number | null
  avg_ttfb_ms: number | null
  avg_dns_ms: number | null
  avg_tcp_ms: number | null
  avg_tls_ms: number | null
  stability: number | null
  concurrent_throughput_bps: number | null
}

export interface SourceDescription {
  source_id: string
  display_name: string
  adapter: string
  enabled: boolean
  implemented: boolean
  transports: Array<{ route: string; endpoint: string | null }>
  usable_routes: string[]
}

export interface ProgressEvent {
  event_id: string
  event_type: string
  task_id: string | null
  plan_id: string | null
  job_id: string | null
  source_id: string | null
  request_id: string | null
  timestamp: string
  sequence: number
  payload: Record<string, unknown>
}

export interface LiveTaskState {
  task_id: string
  plan_id: string | null
  request_id: string | null
  source_id: string | null
  job_id: string | null
  file_name: string
  phase: string
  bytes_written: number
  expected_bytes: number
  fraction: number | null
  speed_bps: number
  avg_speed_bps: number
  eta_seconds: number | null
  elapsed_seconds: number
  attempt: number
  max_attempts: number
  resumed: boolean
}

export type SnapshotFrame =
  | {
      type: 'snapshot'
      seq: number
      snapshot: DownloadSnapshot
      tasks: TaskRow[]
      views: DownloadView[]
      live: Record<string, LiveTaskState>
      power?: KeepAwakeStatus
      resync?: boolean
    }
  | { type: 'events'; seq: number; events: ProgressEvent[] }
  | { type: 'heartbeat'; seq: number }
  | { type: 'error'; message: string }

/** 一份"用户任务"的只读快照（后端 api/task_view.py）。 */
export interface DownloadView {
  view_id: string
  title: string
  subtitle: string
  description: string
  plan_id: string | null
  request_ids: string[]
  dataset_id: string | null
  product: string | null
  variables: string[]
  temporal: { start: string; end: string } | null
  source_ids: string[]
  status: string
  status_label: string
  storage_root: string | null
  task_count: number
  counts: Record<string, number>
  total_files: number
  completed_files: number
  failed_files: number
  quarantined_files: number
  total_bytes: number
  completed_bytes: number
  expected_bytes: number
  throughput_bps: number
  integrity: {
    passed: number
    failed: number
    skipped: number
    unknown: number
    checked_at: string | null
    failures: string[]
    verified: number
  }
  retried_tasks: number
  max_attempt: number
  created_at: string | null
  updated_at: string | null
  finished_at: string | null
  archived: boolean
}

export interface ViewFile {
  file_id: string
  task_id: string
  local_path: string
  size_bytes: number
  checksum: string
  source_id: string
  retrieved_at: string
  deleted: boolean
  integrity: {
    report_id: string
    status: string
    failures: string[]
    checked_at: string
    checker_id: string
  } | null
}

export interface ViewTask {
  task_id: string
  state: string
  attempt: number
  max_attempts: number
  last_error: string | null
  worker_id: string | null
  file_name: string
  size_bytes: number
  source_id: string
  access_route: string
  origin_uri: string
  started_at: string | null
  finished_at: string | null
  archived: boolean
  integrity: {
    report_id: string
    status: string
    failures: string[]
    checked_at: string
    checker_id: string
  } | null
}

export interface ViewDetail {
  view: DownloadView
  user_request: string | null
  plan: Record<string, unknown> | null
  storage: {
    root: string | null
    targets: Array<{
      target_id: string
      request_key: string
      relative_dir: string
      file_name: string
      expected_bytes: number
      full_path: string
    }>
    expected_bytes: number
  }
  tasks: ViewTask[]
  files: ViewFile[]
  integrity_reports: Array<Record<string, unknown>>
  retries: Array<{ task_id: string; event_type: string; message: string; timestamp: string }>
  events: Array<{
    task_id: string
    event_type: string
    message: string
    bytes_transferred: number
    timestamp: string
  }>
}

export interface SourceRuntimeStatus {
  source_id: string
  display_name: string
  configured: boolean
  enabled: boolean
  implemented: boolean
  paused: boolean
  health: string
  circuit_open: boolean
  consecutive_failures: number
  rate_limit_per_minute: number | null
  queue_length: number
  in_flight: number
  failed_tasks: number
  quarantined_tasks: number
  completed_tasks: number
  throughput_bps: number
  metrics: {
    claimed: number
    completed: number
    failed: number
    quarantined: number
    retried: number
    bytes_transferred: number
    rate_limit_deferrals: number
    last_error: string | null
    last_activity_at: string | null
  }
}

export type StorageStatus =
  | 'VALID'
  | 'NOT_EXISTS'
  | 'READ_ONLY'
  | 'PERMISSION_DENIED'
  | 'INSUFFICIENT_SPACE'
  | 'INVALID_PATH'
  | 'STORAGE_UNAVAILABLE'

export interface StorageProbe {
  path: string
  expanded_path: string | null
  status: StorageStatus
  exists: boolean
  is_dir: boolean
  writable: boolean
  creatable: boolean
  free_bytes: number | null
  total_bytes: number | null
  required_bytes: number
  mount_point: string | null
  is_external_volume: boolean
  detail: string
  created?: boolean
}

export interface StorageConfigResponse {
  root: string
  resolved_root: string
  state_root: string
  default_data_root: string
  custom_data_root: string | null
  usable: boolean
  raw_dir: string
  staging_dir: string
  quarantine_dir: string
  temp_dir: string
  archive_dir: string
  free_space_floor_gb: number
  free_bytes: number | null
  total_bytes: number | null
  note: string
}

export interface BrowseResponse {
  path: string
  parent: string | null
  entries: Array<{ name: string; path: string; is_dir: boolean }>
  error: string | null
}

// ---------------------------------------------------------------- 磁盘选择器
export interface DiskInfo {
  disk_id: string
  name: string
  label: string
  mount_point: string
  total_bytes: number | null
  used_bytes: number | null
  free_bytes: number | null
  used_ratio: number | null
  filesystem: string
  kind: 'system' | 'external' | 'removable' | 'network' | 'unknown'
  writable: boolean
  status: 'ONLINE' | 'READ_ONLY' | 'PERMISSION_DENIED' | 'UNAVAILABLE' | 'UNMOUNTED' | string
  is_system: boolean
  external: boolean
  removable: boolean
  suggested_path: string
}

export interface DiskListResponse {
  platform: string
  disks: DiskInfo[]
}

export interface DiskBrowseResponse extends BrowseResponse {
  disk_id: string
  mount_point: string
  status?: string
}

export interface DiskProbeResponse extends StorageProbe {
  disk_id: string
}

export interface DiskCreateDirResponse extends StorageProbe {
  disk_id: string
  ok: boolean
  created: boolean
}

// ---------------------------------------------------------------- DBAS 交接
export interface DbasSettings {
  enabled: boolean
  python: string
  project_root: string
  dataset_id: string | null
  volume_id: string | null
  mode: 'reference' | 'copy'
  target_dir: string | null
  auto_import: boolean
  timeout_seconds: number
}

export interface DbasImportRecord {
  import_id: string
  view_id: string
  plan_id: string | null
  request_id: string | null
  manifest_id: string
  manifest_path: string
  dataset_id: string
  dataset_name: string | null
  mode: string
  state: string
  remote_dataset_id: string | null
  remote_volume_id: string | null
  files_total: number
  files_registered: number
  files_verified: number
  files_failed: number
  error: string | null
  attempts: number
  requested_at: string
  started_at: string | null
  finished_at: string | null
  updated_at: string
}

export interface DbasStatus {
  enabled: boolean
  configured: boolean
  project_root: string
  project_root_exists: boolean
  python: string
  python_exists: boolean
  catalog_db: string
  catalog_exists: boolean
  mode: string
  auto_import: boolean
  reachable: boolean
  probe: string
  detail?: string
  settings: DbasSettings
  queue: Record<string, number>
  recent: DbasImportRecord[]
}

export interface DbasHandoffResult {
  import: DbasImportRecord | null
  manifest: {
    manifest_id: string
    path: string
    integrity: Record<string, unknown>
    files: number
  }
  result: {
    ok?: boolean
    status?: string
    message?: string
    result?: Record<string, unknown>
  }
}

export interface AgentCheck {
  check: string
  status: string
  detail: string
}

export interface AgentHealth {
  ok: boolean
  status: string
  checks: AgentCheck[]
  ready_for: string[]
  warnings: string[]
}

export interface AgentBootstrap {
  ok: boolean
  versions: Record<string, string>
  identity: { name: string; purpose: string }
  runtime: {
    status: string
    install_mode: string
    package_path: string
    package_version: string
    python_version: string
    task_engine: string
    task_engine_running: string
  }
  agent: {
    instructions_version: string
    skills: string[]
    skill_count: number
    tool_groups: Record<string, number>
    tool_count: number
  }
  knowledge: {
    profiles_available: number
    profile_ids: string[]
    policies_version: string
    policy_count: number
    capabilities_version: string
  }
  environment: {
    install_mode: string
    sources_configured: number
    sources_enabled: number
    storage_root: string
    storage_writable: boolean
    database_ready: boolean
    schema_version: number | null
    dbas_configured: boolean
    connectivity: string
  }
  warnings: string[]
  next_actions: Array<{ action: string; tool?: string; command?: string; reason: string }>
}

export interface AgentSkill {
  name: string
  version: string
  description: string
  triggers: string[]
  dependencies: string[]
  required_tools: string[]
}

export interface AgentProfileRow {
  profile_id: string
  version: number
  name: string
  dataset_id: string
  verification_status: string
  score: number
  match_reasons: string[]
}

export interface AgentPolicyRow {
  policy_id: string
  version: number
  title: string
  scope: string
  source: string | null
  dataset: string | null
  status: string
}
