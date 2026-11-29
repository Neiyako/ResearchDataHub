<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { api } from '../api'
import type { SourceDescription, SourceRuntimeStatus, SourceSetupCard } from '../types'

const sources = ref<SourceDescription[]>([])
const setup = ref<SourceSetupCard[]>([])
const ready = ref(false)
const error = ref<string | null>(null)
const policy = ref<Record<string, unknown> | null>(null)
const probeState = reactive<Record<string, string>>({})

const runtime = ref<SourceRuntimeStatus[]>([])
const runtimeBusy = ref<string | null>(null)

const badgeClass: Record<string, string> = {
  CONNECTED: 'ok',
  SLOW: 'warn',
  CONFIGURED: 'warn',
  NOT_CONFIGURED: 'warn',
  PARTIAL: 'warn',
  NOT_IMPLEMENTED: 'muted',
  UNREACHABLE: 'err'
}

async function load() {
  error.value = null
  try {
    const [sourceResult, setupResult] = await Promise.all([api.sources(), api.sourcesSetup()])
    sources.value = sourceResult.sources
    ready.value = sourceResult.ready
    error.value = sourceResult.error
    setup.value = setupResult.sources
    policy.value = await api.policy()
    runtime.value = (await api.sourceStatus()).sources
  } catch (err) {
    error.value = (err as Error).message
  }
}

onMounted(load)

async function probe(card: SourceSetupCard) {
  if (!card.implemented) {
    probeState[card.source_id] = '本轮未实现，未发起任何请求。'
    return
  }
  probeState[card.source_id] = '测试中…'
  try {
    const result = await api.testSourceSetup(card.source_id)
    if (!result.probed) {
      probeState[card.source_id] = '未实现，未发起请求'
      return
    }
    const latency = result.latency_ms === null ? '—' : `${result.latency_ms} ms`
    const http = result.http_status === null ? '无 HTTP 响应' : `HTTP ${result.http_status}`
    if (result.state === 'CONNECTED' || result.state === 'SLOW') {
      probeState[card.source_id] =
        `${result.state === 'SLOW' ? '连接缓慢' : '可连接'} · ${latency} · ${http}（连通性 ≠ 认证）`
    } else if (result.state === 'SERVICE_ERROR') {
      probeState[card.source_id] = `服务异常 · ${http} · ${latency}`
    } else {
      probeState[card.source_id] = `无法连接 · ${result.reason ?? 'unknown'}`
    }
  } catch (err) {
    probeState[card.source_id] = `失败 · ${(err as Error).message}`
  }
}

async function testAll() {
  for (const card of setup.value) {
    if (card.implemented) await probe(card)
  }
}

async function toggleSource(item: SourceRuntimeStatus) {
  runtimeBusy.value = item.source_id
  try {
    await api.pauseSource(item.source_id, !item.paused)
    runtime.value = (await api.sourceStatus()).sources
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    runtimeBusy.value = null
  }
}

function healthClass(item: SourceRuntimeStatus) {
  if (item.paused) return 'muted'
  if (item.circuit_open) return 'err'
  if (item.health === 'HEALTHY') return 'ok'
  if (item.health === 'DEGRADED') return 'warn'
  return 'muted'
}

function healthLabel(item: SourceRuntimeStatus) {
  if (item.paused) return '已暂停'
  if (item.circuit_open) return '熔断中'
  if (item.health === 'HEALTHY') return '正常'
  if (item.health === 'DEGRADED') return '有失败'
  return '未运行'
}

</script>

<template>
  <div class="page-head">
    <div>
      <h1>数据源</h1>
      <div class="sub">
        三个预置入口。状态只反映真实配置与真实的连通性测试；未实现的能力不会显示为已连接。
      </div>
    </div>
    <div class="row">
      <button class="btn primary" @click="testAll">测试所有数据源</button>
      <button class="btn ghost" @click="load">刷新</button>
    </div>
  </div>

  <div v-if="error" class="notice warn" style="margin-bottom: 14px">{{ error }}</div>

  <section class="card" style="margin-bottom: 14px">
    <div class="card-head"><h2>预置数据源</h2></div>
    <div class="source-grid">
      <article v-for="card in setup" :key="card.source_id" class="card tight source-card">
        <div class="spread">
          <strong>{{ card.label }}</strong>
          <span class="badge" :class="badgeClass[card.status] ?? 'muted'">{{ card.status_label }}</span>
        </div>
        <div class="small muted">{{ card.provider }}</div>
        <div class="small"><span class="muted">认证方式：</span>{{ card.auth_kind }}</div>
        <ol class="small steps">
          <li v-for="step in card.setup_steps" :key="step">{{ step }}</li>
        </ol>
        <div v-if="card.note" class="notice info small">{{ card.note }}</div>
        <div class="row" style="margin-top: 8px">
          <button class="btn sm" :class="{ ghost: !card.implemented }" @click="probe(card)">
            测试连通性
          </button>
          <a :href="card.docs_url" target="_blank" rel="noopener" class="small">官方文档 ↗</a>
        </div>
        <div v-if="probeState[card.source_id]" class="small muted" style="margin-top: 6px">
          {{ probeState[card.source_id] }}
        </div>
        <div class="small" style="margin-top: 6px">{{ card.next_action }}</div>
      </article>
    </div>
    <div v-if="!setup.length" class="empty">预置目录不可用；检查后端是否启动。</div>
  </section>

  <section class="card" style="margin-bottom: 14px">
    <div class="card-head">
      <h2>运行状态（数据源隔离）</h2>
      <button class="btn sm ghost" @click="load">刷新</button>
    </div>
    <p class="small muted">
      每个数据源有独立的队列、Worker、并发额度、重试与熔断。暂停或失败一个源，
      不会影响其它源继续下载。
    </p>
    <div v-if="!runtime.length" class="empty">还没有运行记录。发起一次下载后这里会出现各源的实时状态。</div>
    <table v-else>
      <thead>
        <tr>
          <th>数据源</th><th>状态</th><th class="num">队列</th><th class="num">在途</th>
          <th class="num">失败</th><th class="num">重试</th><th class="num">限流</th><th></th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in runtime" :key="item.source_id">
          <td>
            <strong>{{ item.display_name }}</strong>
            <div class="mono small muted">{{ item.source_id }}</div>
            <div v-if="item.metrics.last_error" class="small muted">{{ item.metrics.last_error }}</div>
          </td>
          <td>
            <span class="badge" :class="healthClass(item)">{{ healthLabel(item) }}</span>
            <div v-if="item.rate_limit_per_minute" class="small muted">限流 {{ item.rate_limit_per_minute }}/分钟</div>
          </td>
          <td class="num">{{ item.queue_length }}</td>
          <td class="num">{{ item.in_flight }}</td>
          <td class="num">{{ item.failed_tasks }}</td>
          <td class="num">{{ item.metrics.retried }}</td>
          <td class="num">{{ item.metrics.rate_limit_deferrals }}</td>
          <td>
            <button
              class="btn sm"
              :class="{ danger: !item.paused }"
              :disabled="runtimeBusy === item.source_id"
              @click="toggleSource(item)"
            >
              {{ item.paused ? '恢复' : '暂停' }}
            </button>
          </td>
        </tr>
      </tbody>
    </table>
  </section>

  <section class="card" style="margin-bottom: 14px">
    <div class="card-head"><h2>路线策略</h2></div>
    <dl class="kv">
      <dt>默认策略</dt><dd class="mono">{{ policy?.default_policy }}</dd>
      <dt>来源优先级</dt>
      <dd>
        <span class="mono">NCAR &gt; GEE &gt; CDS</span>
        <span class="small muted"> · 只在资格与能力相同的合格路线之间生效，不会为了优先级选错数据</span>
      </dd>
      <dt>可选策略</dt><dd class="mono small">{{ (policy?.policies as string[] | undefined)?.join(' · ') }}</dd>
      <dt>CDS 是否默认</dt><dd><span class="badge warn">否</span> CDS 只在用户允许或被资格验证后作为候选</dd>
      <dt>UNKNOWN 语义</dt><dd>未验证，不等于失败；确认阶段要求资格生效</dd>
    </dl>
  </section>

  <section class="card">
    <div class="card-head">
      <h2>适配器明细</h2>
      <span class="badge" :class="ready ? 'ok' : 'warn'">{{ ready ? '配置已加载' : '配置未就绪' }}</span>
    </div>
    <div v-if="!sources.length" class="empty">
      没有可展示的适配器。检查 <code>configs/sources.yaml</code> 是否存在、凭据环境变量是否齐全。
    </div>
    <table v-else>
      <thead><tr><th>数据源</th><th>适配器</th><th>状态</th><th>传输</th></tr></thead>
      <tbody>
        <tr v-for="source in sources" :key="source.source_id">
          <td>
            <strong>{{ source.display_name }}</strong>
            <div class="mono small muted">{{ source.source_id }}</div>
          </td>
          <td class="mono small">{{ source.adapter }}</td>
          <td>
            <span class="badge" :class="source.implemented ? (source.enabled ? 'ok' : 'muted') : 'warn'">
              {{ source.implemented ? (source.enabled ? '已实现' : '已禁用') : '未实现' }}
            </span>
          </td>
          <td class="small">
            <div v-for="transport in source.transports" :key="transport.route" class="mono">
              {{ transport.route }}
              <span v-if="transport.endpoint" class="muted"> · {{ transport.endpoint }}</span>
            </div>
            <div class="muted">可用路线：{{ source.usable_routes.join(', ') || '无' }}</div>
          </td>
        </tr>
      </tbody>
    </table>
  </section>
</template>

<style scoped>
.source-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 12px;
}
.source-card {
  display: flex;
  flex-direction: column;
  gap: 6px;
  height: 100%;
}
.steps {
  margin: 4px 0 0 1.1rem;
  padding: 0;
}
.steps li {
  margin-bottom: 2px;
}
</style>
