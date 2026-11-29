<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import { api, streamMessage, type ToolEventPayload } from '../api'
import type { DownloadPlan, Provider } from '../types'

const router = useRouter()
const providers = ref<Provider[]>([])
const providerId = ref('')
const model = ref('')
const policy = ref('bulk-first')
const conversations = ref<Array<Record<string, unknown>>>([])
const currentId = ref<string | null>(null)
const input = ref('')
const busy = ref(false)
const error = ref<string | null>(null)
const showSettings = ref(false)
const thread = ref<HTMLElement | null>(null)
let abort: AbortController | null = null

interface ApprovalInfo {
  approval_id: string
  action: string
  summary: string
  status: 'pending' | 'running' | 'done' | 'failed'
  message?: string
}

type Item =
  | { kind: 'user' | 'assistant' | 'system'; text: string; streaming?: boolean }
  | { kind: 'tool'; tool: ToolEventPayload }
  | { kind: 'plan'; plan: DownloadPlan }
  | { kind: 'questions'; questions: string[] }
  | { kind: 'approval'; approval: ApprovalInfo }

const items = ref<Item[]>([])
const pendingPlan = computed(() => {
  for (let index = items.value.length - 1; index >= 0; index -= 1) {
    const item = items.value[index]
    if (item.kind === 'plan') return item.plan
  }
  return null
})

const suggestions = [
  '下载 ERA5 2010—2015 年逐小时云水数据，青藏高原区域，包含 clwc、ciwc、crwc、cswc。',
  '为什么我的 NCAR 数据源连不上？帮我检查一下。',
  'CDS 连不上，检查一下配置。',
  '这次 ERA5 下载是否完整？帮我找出失败文件并重新下载。',
  '我的外置硬盘是不是没有挂载？',
  '看看当前哪个数据源速度最快。',
  '把默认存储位置改到外置磁盘，并告诉我还剩多少空间。'
]

const toolLabels: Record<string, string> = {
  list_data_sources: '查看数据源',
  get_source_status: '查看数据源状态',
  test_source_connection: '测试数据源连接',
  get_storage_config: '查看存储配置',
  list_ai_providers: '查看 AI 服务',
  list_download_tasks: '查看下载任务',
  get_download_snapshot: '查看下载总览',
  list_plans: '查看下载计划',
  get_environment_status: '检查环境状态',
  validate_storage_path: '验证存储路径',
  probe_network: '测试网络链路',
  propose_action: '提议一个操作',
  list_download_views: '查看下载任务',
  get_download_view: '查看任务详情',
  get_failed_files: '查看失败文件',
  get_task_errors: '查看任务错误',
  get_source_metrics: '查看数据源指标',
  get_source_queue_status: '查看数据源队列',
  get_source_worker_status: '查看数据源 Worker',
  test_all_sources: '测试全部数据源',
  benchmark_source_download: '数据源下载测速',
  get_storage_status: '查看存储状态',
  inspect_storage_space: '检查存储空间',
  diagnose_source_failure: '诊断数据源故障',
  diagnose_slow_download: '诊断下载变慢',
  diagnose_download_integrity: '诊断下载完整性',
  diagnose_storage_failure: '诊断存储故障',
  diagnose_task_failure: '诊断任务失败'
}

onMounted(async () => {
  try {
    const result = await api.providers()
    providers.value = result.providers
    const preferred =
      providers.value.find((item) => item.provider_id === result.default_provider_id) ??
      providers.value[0]
    if (preferred) {
      providerId.value = preferred.provider_id
      model.value = preferred.default_model
    }
    await loadHistory()
  } catch (err) {
    error.value = (err as Error).message
  }
})

async function loadHistory() {
  const result = await api.conversations()
  conversations.value = result.conversations
}

function newChat() {
  currentId.value = null
  items.value = []
  error.value = null
  input.value = ''
}

async function openConversation(id: string) {
  if (busy.value) return
  try {
    const record = await api.getConversation(id)
    currentId.value = id
    const raw = (record.messages as Array<{ role: string; content: string }> | undefined) ?? []
    const next: Item[] = []
    for (const message of raw) {
      if (message.role === 'user') next.push({ kind: 'user', text: message.content })
      else if (message.role === 'assistant') next.push({ kind: 'assistant', text: message.content })
    }
    const draft = record.draft as DownloadPlan | null | undefined
    if (draft) next.push({ kind: 'plan', plan: draft })
    items.value = next
    error.value = null
    scrollToBottom()
  } catch (err) {
    error.value = (err as Error).message
  }
}

async function ensureConversation(text: string): Promise<string> {
  if (currentId.value) return currentId.value
  const created = await api.createConversation({
    title: text.slice(0, 30) || '新的科研数据需求',
    provider_id: providerId.value || null
  })
  currentId.value = created.conversation_id
  await loadHistory()
  return created.conversation_id
}

function scrollToBottom() {
  nextTick(() => {
    if (thread.value) thread.value.scrollTop = thread.value.scrollHeight
  })
}

watch(
  () => items.value.length,
  () => scrollToBottom()
)

async function send(text?: string) {
  const message = (text ?? input.value).trim()
  if (!message || busy.value) return
  if (!providerId.value) {
    error.value = '请先在「AI 服务」里配置一个模型'
    return
  }
  input.value = ''
  error.value = null
  items.value.push({ kind: 'user', text: message })
  const assistant: Item = { kind: 'assistant', text: '', streaming: true }
  items.value.push(assistant)
  busy.value = true
  scrollToBottom()
  abort = new AbortController()
  try {
    const conversationId = await ensureConversation(message)
    await streamMessage(
      conversationId,
      {
        provider_id: providerId.value,
        message,
        model: model.value || null,
        policy: policy.value
      },
      {
        onDelta: (delta) => {
          assistant.text += delta
          scrollToBottom()
        },
        onTool: (tool) => {
          if (tool.name === 'propose_action' && tool.detail?.approval_id) {
            items.value.push({
              kind: 'approval',
              approval: {
                approval_id: String(tool.detail.approval_id),
                action: String(tool.detail.action ?? ''),
                summary: String(tool.detail.summary ?? tool.summary),
                status: 'pending'
              }
            })
          } else {
            items.value.push({ kind: 'tool', tool })
          }
        },
        onFinal: (data) => {
          assistant.streaming = false
          const finalMessage = String(data.message ?? '')
          if (finalMessage.trim()) assistant.text = finalMessage
          const questions = (data.questions as string[] | undefined) ?? []
          if (questions.length) items.value.push({ kind: 'questions', questions })
          const plan = data.plan as DownloadPlan | null | undefined
          if (plan) items.value.push({ kind: 'plan', plan })
          void loadHistory()
        },
        onError: (messageText) => {
          assistant.streaming = false
          error.value = messageText
          items.value.push({ kind: 'system', text: `调用失败：${messageText}` })
        }
      },
      abort.signal
    )
  } catch (err) {
    assistant.streaming = false
    if ((err as Error).name !== 'AbortError') {
      error.value = (err as Error).message
      items.value.push({ kind: 'system', text: `调用失败：${(err as Error).message}` })
    }
  } finally {
    assistant.streaming = false
    busy.value = false
    abort = null
    scrollToBottom()
  }
}

function stop() {
  abort?.abort()
}

function renderMarkdown(text: string): string {
  // 计划 JSON 只通过卡片呈现，不在气泡里铺一大段代码。
  const visible = text.replace(/```json[\s\S]*?```/g, '').trim()
  const html = marked.parse(visible, { async: false, breaks: true }) as string
  return DOMPurify.sanitize(html, { USE_PROFILES: { html: true } })
}

const dispatching = ref<string | null>(null)

async function dispatchPlan(plan: DownloadPlan) {
  if (dispatching.value) return
  dispatching.value = plan.plan_id ?? 'draft'
  error.value = null
  try {
    const saved = await api.saveDraft(plan as unknown as Record<string, unknown>)
    const report = await api.validatePlan(saved.plan_id, 'confirm')
    if (!report.passed) {
      const failures = report.findings
        .filter((finding) => finding.severity === 'ERROR')
        .map((finding) => finding.message)
      items.value.push({
        kind: 'system',
        text: `本地校验未通过，未开始下载：${failures.join('；') || '查看计划详情'}`
      })
      return
    }
    await api.confirmPlan(saved.plan_id, 'chat-user')
    const job = await api.createJob(saved.plan_id, true)
    items.value.push({
      kind: 'system',
      text: `已确认计划并派发下载（job ${String(job.job_id ?? '')}）。可以在「下载中心」查看进度。`
    })
    router.push('/downloads')
  } catch (err) {
    error.value = (err as Error).message
    items.value.push({ kind: 'system', text: `派发失败：${(err as Error).message}` })
  } finally {
    dispatching.value = null
  }
}

async function resolveApproval(approval: ApprovalInfo) {
  if (approval.status !== 'pending') return
  approval.status = 'running'
  try {
    const result = await api.confirmApproval(approval.approval_id)
    if (result.started === false) {
      approval.status = 'failed'
      approval.message = '本地校验未通过，未开始下载'
      return
    }
    approval.status = 'done'
    if (result.started) {
      approval.message = `已开始下载（job ${String(result.job_id ?? '')}）`
      items.value.push({
        kind: 'system',
        text: '下载任务已派发。AI 不再参与执行，可在「下载中心」暂停或恢复。'
      })
      router.push('/downloads')
    } else {
      approval.message = '已执行'
    }
  } catch (err) {
    approval.status = 'failed'
    approval.message = (err as Error).message
  }
}

function formatBytes(value: number): string {
  if (!value) return '—'
  if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(1)} MiB`
  return `${(value / 1024 ** 3).toFixed(2)} GiB`
}

function relativeTime(raw: unknown): string {
  if (typeof raw !== 'string') return ''
  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) return ''
  return date.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
}
</script>

<template>
  <div class="chat-shell">
    <aside class="chat-side">
      <button class="btn primary new-chat" @click="newChat">＋ 新对话</button>
      <div class="side-label">历史会话</div>
      <div class="history">
        <button
          v-for="conversation in conversations"
          :key="String(conversation.conversation_id)"
          class="history-item"
          :class="{ active: currentId === conversation.conversation_id }"
          @click="openConversation(String(conversation.conversation_id))"
        >
          <span class="title">{{ conversation.title }}</span>
          <span class="meta">
            {{ relativeTime(conversation.updated_at) }} · {{ conversation.message_count }} 条
          </span>
        </button>
        <div v-if="!conversations.length" class="small muted empty-side">还没有历史会话</div>
      </div>
    </aside>

    <section class="chat-main">
      <header class="chat-head">
        <div>
          <h1>AI 助手</h1>
          <div class="sub">描述你要的数据；AI 会先查数据源与存储，再给出可确认的下载计划。</div>
        </div>
        <button class="btn ghost sm" @click="showSettings = !showSettings">
          {{ showSettings ? '收起设置' : '模型设置' }}
        </button>
      </header>

      <div v-if="showSettings" class="chat-settings">
        <label class="field">
          AI 服务
          <select v-model="providerId">
            <option v-for="item in providers" :key="item.provider_id" :value="item.provider_id">
              {{ item.label }}{{ item.has_secret ? '' : '（缺 Key）' }}
            </option>
          </select>
        </label>
        <label class="field">模型<input v-model="model" placeholder="留空用默认模型" /></label>
        <label class="field">
          路线策略
          <select v-model="policy">
            <option value="bulk-first">bulk-first（资格优先，其次 NCAR &gt; GEE &gt; CDS）</option>
            <option value="official-first">official-first</option>
            <option value="best-qualified">best-qualified</option>
            <option value="cds-restricted">cds-restricted（禁止 CDS）</option>
          </select>
        </label>
      </div>

      <div v-if="error" class="notice err chat-notice">{{ error }}</div>

      <div ref="thread" class="thread">
        <div v-if="!items.length" class="welcome">
          <h2>告诉我你要下载什么数据</h2>
          <p class="muted">
            例如时间范围、变量、空间区域和数据源偏好。AI 会调用本地工具检查环境，
            然后给出计划；下载开始前一定需要你确认。
          </p>
          <div class="chips">
            <button v-for="tip in suggestions" :key="tip" class="chip" @click="send(tip)">
              {{ tip }}
            </button>
          </div>
        </div>

        <template v-for="(item, index) in items" :key="index">
          <div v-if="item.kind === 'user'" class="msg-row user">
            <div class="bubble user">{{ item.text }}</div>
          </div>

          <div v-else-if="item.kind === 'assistant'" class="msg-row assistant">
            <div class="avatar">AI</div>
            <div class="bubble assistant">
              <div v-if="item.text" class="markdown" v-html="renderMarkdown(item.text)" />
              <div v-else-if="item.streaming" class="typing"><span></span><span></span><span></span></div>
            </div>
          </div>

          <div v-else-if="item.kind === 'system'" class="msg-row system">
            <div class="system-line">{{ item.text }}</div>
          </div>

          <div v-else-if="item.kind === 'tool'" class="tool-card">
            <div class="tool-head">
              <span class="badge" :class="item.tool.ok ? 'ok' : 'err'">{{ item.tool.ok ? '完成' : '失败' }}</span>
              <strong>{{ toolLabels[item.tool.name] ?? item.tool.name }}</strong>
              <span class="mono small muted">{{ item.tool.name }}</span>
            </div>
            <div class="small muted">{{ item.tool.summary }}</div>
            <details v-if="Object.keys(item.tool.arguments).length" class="small">
              <summary>参数</summary>
              <pre class="mono">{{ JSON.stringify(item.tool.arguments, null, 2) }}</pre>
            </details>
          </div>

          <div v-else-if="item.kind === 'questions'" class="questions">
            <strong>需要你确认：</strong>
            <ul>
              <li v-for="question in item.questions" :key="question">{{ question }}</li>
            </ul>
          </div>

          <div v-else-if="item.kind === 'approval'" class="approval-card">
            <div class="spread">
              <strong>需要你确认的操作</strong>
              <span class="badge" :class="item.approval.status === 'done' ? 'ok' : item.approval.status === 'failed' ? 'err' : 'warn'">
                {{ item.approval.status === 'pending' ? '待确认' : item.approval.status === 'running' ? '执行中' : item.approval.status === 'done' ? '已执行' : '失败' }}
              </span>
            </div>
            <div>{{ item.approval.summary }}</div>
            <div class="row">
              <button
                v-if="item.approval.status === 'pending'"
                class="btn primary sm"
                @click="resolveApproval(item.approval)"
              >
                确认执行
              </button>
              <span v-if="item.approval.message" class="small muted">{{ item.approval.message }}</span>
            </div>
          </div>

          <div v-else-if="item.kind === 'plan'" class="plan-card">
            <div class="spread">
              <strong>{{ item.plan.title }}</strong>
              <span class="badge info">计划草稿</span>
            </div>
            <dl class="kv small">
              <dt>数据集</dt><dd class="mono">{{ item.plan.dataset_id }}</dd>
              <dt>时间</dt>
              <dd class="mono">{{ item.plan.temporal.start.slice(0, 10) }} → {{ item.plan.temporal.end.slice(0, 10) }}</dd>
              <dt>空间</dt>
              <dd class="mono">
                {{ item.plan.spatial.west }}–{{ item.plan.spatial.east }}°E ·
                {{ item.plan.spatial.south }}–{{ item.plan.spatial.north }}°N
              </dd>
              <dt>变量</dt><dd>{{ item.plan.variables.map((v) => v.name).join('、') }}</dd>
              <dt>请求</dt>
              <dd>{{ item.plan.split.request_count }} 个 · 估算 {{ formatBytes(item.plan.split.estimated_bytes) }}</dd>
              <dt>路线</dt>
              <dd>{{ item.plan.routes.length }} 条候选（已选 {{ item.plan.routes.filter((r) => r.selected).length }}）</dd>
              <dt>保存到</dt><dd class="mono small">{{ item.plan.storage.root }}</dd>
            </dl>
            <div class="row">
              <button class="btn primary sm" :disabled="!!dispatching" @click="dispatchPlan(item.plan)">
                {{ dispatching ? '正在校验…' : '确认并开始下载' }}
              </button>
              <button
                class="btn sm ghost"
                @click="router.push(`/plans/${item.plan.plan_id}`)"
              >
                先审核再派发
              </button>
            </div>
            <div class="small muted">
              点按后会依次执行本地校验 → 人工确认 → 创建下载作业；校验不通过不会开始下载。
            </div>
          </div>
        </template>
      </div>

      <footer class="composer">
        <textarea
          v-model="input"
          rows="1"
          placeholder="描述你的科研数据需求，Enter 发送，Shift + Enter 换行"
          @keydown.enter.exact.prevent="send()"
        />
        <div class="composer-actions">
          <span class="small muted">AI 不会执行下载；计划与配置变更都需要你确认。</span>
          <button v-if="busy" class="btn ghost" @click="stop">停止</button>
          <button class="btn primary" :disabled="busy || !input.trim()" @click="send()">
            {{ busy ? '生成中…' : '发送' }}
          </button>
        </div>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.chat-shell {
  display: grid;
  grid-template-columns: 240px minmax(0, 1fr);
  gap: 14px;
  height: calc(100vh - 48px);
}
.chat-side {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 0;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface);
}
.new-chat { width: 100%; }
.side-label {
  font-size: 0.72rem;
  color: var(--muted);
  letter-spacing: 0.04em;
  text-transform: uppercase;
}
.history {
  display: flex;
  flex-direction: column;
  gap: 4px;
  overflow-y: auto;
  min-height: 0;
}
.history-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 10px;
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  text-align: left;
  cursor: pointer;
}
.history-item:hover { background: var(--surface-2); }
.history-item.active { border-color: var(--accent); background: var(--accent-soft); }
.history-item .title { font-size: 0.82rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.history-item .meta { font-size: 0.7rem; color: var(--muted); }
.empty-side { padding: 10px 4px; }
.chat-main {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border: 1px solid var(--line);
  border-radius: 12px;
  background: var(--surface);
}
.chat-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  padding: 14px 18px 8px;
}
.chat-head h1 { font-size: 1.05rem; margin: 0; }
.chat-head .btn { white-space: nowrap; flex: none; }
.chat-head .sub { font-size: 0.78rem; color: var(--muted); margin-top: 3px; }
.chat-settings {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 10px;
  padding: 10px 18px;
  border-bottom: 1px solid var(--line);
}
.chat-notice { margin: 8px 18px 0; }
.thread {
  flex: 1;
  overflow-y: auto;
  padding: 18px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.welcome {
  margin: auto;
  max-width: 640px;
  text-align: center;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.welcome h2 { margin: 0; font-size: 1.25rem; }
.chips { display: flex; flex-direction: column; gap: 8px; margin-top: 8px; }
.chip {
  padding: 10px 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface-2);
  cursor: pointer;
  text-align: left;
  font-size: 0.82rem;
}
.chip:hover { border-color: var(--accent); }
.msg-row { display: flex; gap: 8px; }
.msg-row.user { justify-content: flex-end; }
.avatar {
  width: 28px;
  height: 28px;
  flex: none;
  border-radius: 8px;
  background: var(--accent-soft);
  color: var(--accent);
  display: grid;
  place-items: center;
  font-size: 0.7rem;
  font-weight: 600;
}
.bubble {
  max-width: min(760px, 82%);
  padding: 10px 14px;
  border-radius: 12px;
  font-size: 0.86rem;
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.bubble.user { background: var(--accent); color: #fff; border-bottom-right-radius: 3px; }
.bubble.assistant { background: var(--surface-2); border-bottom-left-radius: 3px; }
.msg-row.system { justify-content: center; }
.system-line {
  font-size: 0.75rem;
  color: var(--muted);
  background: var(--surface-2);
  padding: 5px 10px;
  border-radius: 999px;
}
.tool-card {
  margin-left: 36px;
  padding: 9px 12px;
  border: 1px dashed var(--line);
  border-radius: 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  background: var(--surface);
}
.tool-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.tool-card pre { margin: 6px 0 0; white-space: pre-wrap; font-size: 0.72rem; }
.questions {
  margin-left: 36px;
  padding: 10px 14px;
  border-left: 3px solid var(--warn);
  background: var(--warn-soft);
  border-radius: 0 8px 8px 0;
  font-size: 0.82rem;
}
.questions ul { margin: 6px 0 0 18px; padding: 0; }
.approval-card,
.plan-card {
  margin-left: 36px;
  padding: 12px 14px;
  border: 1px solid var(--accent);
  border-radius: 12px;
  background: var(--surface);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.plan-card .kv { grid-template-columns: 88px 1fr; }
.markdown :deep(p) { margin: 0 0 8px; }
.markdown :deep(p:last-child) { margin-bottom: 0; }
.markdown :deep(pre) {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 10px;
  overflow-x: auto;
  font-size: 0.76rem;
}
.markdown :deep(code) { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.8em; }
.markdown :deep(ul), .markdown :deep(ol) { margin: 4px 0 8px 20px; padding: 0; }
.typing { display: inline-flex; gap: 4px; padding: 4px 0; }
.typing span {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--muted);
  animation: blink 1.2s infinite ease-in-out;
}
.typing span:nth-child(2) { animation-delay: 0.15s; }
.typing span:nth-child(3) { animation-delay: 0.3s; }
@keyframes blink {
  0%, 80%, 100% { opacity: 0.25; }
  40% { opacity: 1; }
}
.composer {
  border-top: 1px solid var(--line);
  padding: 10px 18px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.composer textarea {
  width: 100%;
  min-height: 46px;
  max-height: 180px;
  resize: vertical;
  border-radius: 10px;
}
.composer-actions { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
@media (max-width: 860px) {
  .chat-shell { grid-template-columns: 1fr; height: auto; }
  .chat-side { display: none; }
}
</style>
