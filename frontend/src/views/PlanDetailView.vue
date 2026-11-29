<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, formatBytes } from '../api'
import type { DownloadPlan, ValidationReport } from '../types'

const route = useRoute()
const router = useRouter()
const planId = computed(() => String(route.params.planId))
const plan = ref<DownloadPlan | null>(null)
const report = ref<ValidationReport | null>(null)
const versions = ref<Array<Record<string, unknown>>>([])
const history = ref<ValidationReport[]>([])
const confirmedBy = ref('')
const note = ref('')
const busy = ref(false)
const error = ref<string | null>(null)
const message = ref<string | null>(null)
const storagePreview = ref<{ root: string; targets: Array<Record<string, unknown>> } | null>(null)
const editing = ref(false)
const editorText = ref('')
const benchmarkUrl = ref('')
const probeResult = ref<Array<Record<string, unknown>>>([])
const qualifyResult = ref<Record<string, unknown> | null>(null)

async function load() {
  try {
    plan.value = await api.plan(planId.value)
    versions.value = (await api.planVersions(planId.value)).versions
    history.value = (await api.planValidations(planId.value)).validations
    storagePreview.value = await api.storagePreview(planId.value)
    error.value = null
  } catch (err) {
    error.value = (err as Error).message
  }
}

onMounted(load)

const groupedTargets = computed(() => {
  const groups = new Map<string, Array<{ file_name: string; expected_bytes: number; target_id: string }>>()
  for (const target of plan.value?.storage.targets ?? []) {
    const list = groups.get(target.relative_dir) ?? []
    list.push({ file_name: target.file_name, expected_bytes: target.expected_bytes, target_id: target.target_id })
    groups.set(target.relative_dir, list)
  }
  return Array.from(groups.entries())
})

const assertionsByKind = computed(() => {
  const map = new Map<string, Array<{ topic: string; statement: string; evidence: string[] }>>()
  for (const item of plan.value?.assertions ?? []) {
    const list = map.get(item.kind) ?? []
    list.push({ topic: item.topic, statement: item.statement, evidence: item.evidence })
    map.set(item.kind, list)
  }
  return Array.from(map.entries())
})

async function probeRoutes() {
  busy.value = true
  error.value = null
  try {
    probeResult.value = (await api.probeRoutes(planId.value)).decisions
    message.value = '已完成本地能力检查与探活（未下载科研数据）'
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

async function qualifySelected() {
  const selected = plan.value?.routes.find((route) => route.selected)
  if (!selected) {
    error.value = '请先在计划中选择一条路线'
    return
  }
  busy.value = true
  error.value = null
  try {
    qualifyResult.value = await api.qualifyRoute(
      planId.value,
      selected.route_id,
      benchmarkUrl.value || undefined
    )
    message.value = `资格验证完成：${qualifyResult.value.qualification}`
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

async function validate(stage: 'draft' | 'confirm') {
  busy.value = true
  error.value = null
  try {
    report.value = await api.validatePlan(planId.value, stage)
    message.value = report.value.passed ? '校验通过' : '校验未通过，见下方结论'
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

async function confirm() {
  if (!confirmedBy.value.trim()) {
    error.value = '请填写确认人（用于审计记录）'
    return
  }
  busy.value = true
  error.value = null
  try {
    plan.value = await api.confirmPlan(planId.value, confirmedBy.value, note.value || undefined)
    message.value = '计划已确认，内容冻结为不可变版本'
    await load()
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

async function reject() {
  busy.value = true
  try {
    plan.value = await api.rejectPlan(planId.value, confirmedBy.value || '用户', note.value || '用户拒绝')
    message.value = '计划已拒绝'
    await load()
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

function openEditor() {
  if (!plan.value) return
  editorText.value = JSON.stringify(plan.value, null, 2)
  editing.value = true
}

async function saveEditor() {
  busy.value = true
  error.value = null
  try {
    const parsed = JSON.parse(editorText.value) as Record<string, unknown>
    plan.value = await api.editPlan(planId.value, parsed)
    editing.value = false
    message.value = '已保存为新版本草稿；请重新校验'
    report.value = null
    await load()
  } catch (err) {
    error.value = `保存失败：${(err as Error).message}`
  } finally {
    busy.value = false
  }
}

async function execute() {
  busy.value = true
  error.value = null
  try {
    const job = await api.createJob(planId.value, true)
    message.value = `作业已启动：${job.job_id}`
    router.push('/downloads')
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

function badgeFor(kind: string) {
  return kind === 'PASS' || kind === 'QUALIFIED' || kind === 'VERIFIED' ? 'ok' : kind === 'UNSUPPORTED' || kind === 'FAILED' ? 'err' : 'warn'
}
</script>

<template>
  <div class="page-head">
    <div>
      <h1>{{ plan?.title || '计划' }}</h1>
      <div class="sub mono">{{ planId }}<span v-if="plan"> · v{{ plan.version }} · {{ plan.status }}</span></div>
    </div>
    <div class="row">
      <button v-if="plan && plan.status !== 'CONFIRMED'" class="btn ghost" :disabled="busy" @click="openEditor">编辑 JSON</button>
      <button class="btn" :disabled="busy" @click="validate('draft')">校验（draft）</button>
      <button class="btn" :disabled="busy" @click="validate('confirm')">严格校验（confirm）</button>
      <button v-if="plan?.status === 'CONFIRMED'" class="btn primary" :disabled="busy" @click="execute">启动下载</button>
    </div>
  </div>

  <div v-if="error" class="notice err" style="margin-bottom: 14px">{{ error }}</div>
  <div v-if="message" class="notice ok" style="margin-bottom: 14px">{{ message }}</div>

  <section v-if="editing" class="card" style="margin-bottom: 14px">
    <div class="card-head">
      <h2>编辑计划 JSON（高级）</h2>
      <span class="small muted">保存会生成新版本；已确认计划不可编辑。</span>
    </div>
    <textarea v-model="editorText" style="min-height: 320px" spellcheck="false" />
    <div class="row" style="margin-top: 10px">
      <button class="btn primary" :disabled="busy" @click="saveEditor">保存为新版本</button>
      <button class="btn ghost" @click="editing = false">取消</button>
    </div>
  </section>

  <div v-if="plan" class="split">
    <div class="stack">
      <section class="card">
        <div class="card-head"><h2>科学需求</h2><span class="badge muted">{{ plan.policy }}</span></div>
        <dl class="kv">
          <dt>数据集</dt><dd class="mono">{{ plan.dataset_id }}<span v-if="plan.dataset_version"> · {{ plan.dataset_version }}</span></dd>
          <dt>产品</dt><dd>{{ plan.product || plan.dataset_id }} / {{ plan.product_type }}</dd>
          <dt>时间定义</dt><dd class="mono">{{ plan.time_definition }}</dd>
          <dt>时间范围</dt><dd class="mono small">{{ plan.temporal.start }} → {{ plan.temporal.end }}（[start, end)）</dd>
          <dt>空间范围</dt>
          <dd class="mono small">
            {{ plan.spatial.west }}–{{ plan.spatial.east }}°E，{{ plan.spatial.south }}–{{ plan.spatial.north }}°N
          </dd>
          <dt>水平分辨率</dt><dd>{{ plan.spatial.grid_degrees ?? '未声明' }}°</dd>
          <dt>垂直层级</dt><dd>{{ plan.vertical.kind }} · {{ plan.vertical.levels.length }} 层 <span class="mono small">{{ plan.vertical.units || '' }}</span></dd>
          <dt>变量</dt><dd>{{ plan.variables.map((v) => `${v.name} (${v.units})`).join('、') }}</dd>
        </dl>
      </section>

      <section class="card">
        <div class="card-head"><h2>路线</h2></div>
        <table>
          <thead><tr><th>路线</th><th>来源</th><th>资格</th><th>能力</th><th>说明</th></tr></thead>
          <tbody>
            <tr v-for="route in plan.routes" :key="route.route_id">
              <td class="mono small">
                {{ route.route_id }}
                <div v-if="route.selected" class="badge ok">已选</div>
              </td>
              <td class="mono small">{{ route.source_id }} · {{ route.transport }}</td>
              <td><span class="badge" :class="badgeFor(route.qualification)">{{ route.qualification }}</span></td>
              <td><span class="badge" :class="badgeFor(route.capability_status)">{{ route.capability_status }}</span></td>
              <td class="small muted">{{ route.reason }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="card stack">
        <div class="card-head"><h2>路线证据（本地）</h2></div>
        <p class="small muted">
          计划里自报的“已验证”不作为证据。确认前必须在这里完成探测/资格验证，
          结果写入本地路线经验库；没有证据的路线在确认阶段会被拒绝。
        </p>
        <div class="row">
          <button class="btn" :disabled="busy" @click="probeRoutes">探测全部路线</button>
        </div>
        <label class="field">
          该路线的小型公开测试文件 URL（用于真实吞吐基准；留空只做健康探活，不会授予资格）
          <input v-model="benchmarkUrl" class="mono" placeholder="https://…/small-test-file.bin" />
        </label>
        <div class="row">
          <button class="btn" :disabled="busy" @click="qualifySelected">对已选路线做资格验证</button>
          <span v-if="qualifyResult" class="small muted">
            {{ qualifyResult.qualification }} · 探针 {{ qualifyResult.probe_status }}
            <span v-if="qualifyResult.error"> · {{ qualifyResult.error }}</span>
          </span>
        </div>
        <table v-if="probeResult.length">
          <thead><tr><th>路线</th><th>可用</th><th>排名</th><th>说明</th></tr></thead>
          <tbody>
            <tr v-for="item in probeResult" :key="String(item.route_id)">
              <td class="mono small">{{ item.route_id }}</td>
              <td><span class="badge" :class="item.eligible ? 'ok' : 'warn'">{{ item.eligible ? '是' : '否' }}</span></td>
              <td class="num">{{ item.rank }}</td>
              <td class="small muted">{{ item.rejection || item.rationale }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="card">
        <div class="card-head">
          <h2>存储规划</h2>
          <span class="small muted">预估 {{ formatBytes(plan.storage.estimated_bytes) }} · {{ plan.storage.targets.length }} 个目标</span>
        </div>
        <dl class="kv">
          <dt>存储根</dt><dd class="mono small">{{ plan.storage.root }}</dd>
          <dt>目录模板</dt><dd class="mono small">{{ plan.storage.dataset_dir_template }}</dd>
          <dt>文件模板</dt><dd class="mono small">{{ plan.storage.file_name_template }}</dd>
        </dl>
        <div class="scroll" style="margin-top: 10px">
          <table>
            <thead><tr><th>目录</th><th>文件</th><th class="num">预估</th></tr></thead>
            <tbody>
              <template v-for="[dir, files] in groupedTargets" :key="dir">
                <tr v-for="file in files" :key="file.target_id">
                  <td class="mono small">{{ dir }}</td>
                  <td class="mono small">{{ file.file_name }}</td>
                  <td class="num">{{ (file.expected_bytes / 1024 ** 2).toFixed(1) }} MiB</td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
      </section>

      <section class="card">
        <div class="card-head"><h2>断言与证据</h2></div>
        <div v-if="!assertionsByKind.length" class="empty">计划没有登记断言。UNKNOWN 不会被当作 FAILED。</div>
        <div v-for="[kind, items] in assertionsByKind" :key="kind" style="margin-bottom: 10px">
          <span class="badge" :class="badgeFor(kind)">{{ kind }}</span>
          <ul style="margin: 6px 0 0 18px">
            <li v-for="item in items" :key="item.topic" class="small">
              <strong>{{ item.topic }}</strong>：{{ item.statement }}
              <div v-if="item.evidence.length" class="muted mono small">证据：{{ item.evidence.join('；') }}</div>
            </li>
          </ul>
        </div>
      </section>
    </div>

    <div class="stack">
      <section class="card">
        <div class="card-head"><h2>执行策略</h2></div>
        <dl class="kv">
          <dt>并发 workers</dt><dd>{{ plan.execution.workers }}</dd>
          <dt>单源并发</dt><dd>{{ plan.execution.per_source_limit }}</dd>
          <dt>重试上限</dt><dd>{{ plan.execution.max_attempts }} 次 · 退避 {{ plan.execution.backoff_seconds }} s</dd>
          <dt>优先级</dt><dd>{{ plan.execution.priority }}</dd>
          <dt>完整性检查</dt><dd class="mono small">{{ plan.checks.join(', ') }}</dd>
          <dt>拆分粒度</dt><dd>{{ plan.split.granularity }}</dd>
          <dt>请求数</dt><dd>{{ plan.split.request_count }}</dd>
          <dt>AI 来源</dt>
          <dd class="small">
            {{ plan.ai_trace.provider_id || '未使用 AI' }}
            <span v-if="plan.ai_trace.model" class="mono"> · {{ plan.ai_trace.model }}</span>
          </dd>
        </dl>
      </section>

      <section class="card">
        <div class="card-head"><h2>校验结论</h2></div>
        <div v-if="!report" class="empty">尚未校验。确认前必须通过严格校验。</div>
        <template v-else>
          <div class="notice" :class="report.passed ? 'ok' : 'err'" style="margin-bottom: 8px">
            {{ report.passed ? '通过' : '未通过' }} · {{ report.validated_at }}
          </div>
          <table>
            <thead><tr><th>级别</th><th>结论</th></tr></thead>
            <tbody>
              <tr v-for="finding in report.findings" :key="finding.code + finding.message">
                <td>
                  <span class="badge" :class="finding.severity === 'ERROR' ? 'err' : finding.severity === 'WARNING' ? 'warn' : 'muted'">
                    {{ finding.severity }}
                  </span>
                </td>
                <td>
                  {{ finding.message }}
                  <div class="small muted mono">{{ finding.code }}<span v-if="finding.field"> · {{ finding.field }}</span></div>
                  <div v-if="finding.hint" class="small muted">{{ finding.hint }}</div>
                </td>
              </tr>
            </tbody>
          </table>
        </template>
      </section>

      <section v-if="plan.status !== 'CONFIRMED'" class="card stack">
        <div class="card-head"><h2>人工确认</h2></div>
        <p class="small muted">
          确认会对计划再做一次严格校验，并生成不可变版本。确认后计划内容冻结，AI 不再参与。
        </p>
        <label class="field">确认人<input v-model="confirmedBy" placeholder="姓名或工号，写入审计记录" /></label>
        <label class="field">备注（可选）<input v-model="note" /></label>
        <div class="row">
          <button class="btn primary" :disabled="busy" @click="confirm">确认计划</button>
          <button class="btn danger" :disabled="busy" @click="reject">拒绝</button>
        </div>
      </section>

      <section class="card">
        <div class="card-head"><h2>版本历史</h2></div>
        <table>
          <thead><tr><th class="num">版本</th><th>状态</th><th>时间</th><th>确认人</th></tr></thead>
          <tbody>
            <tr v-for="version in versions" :key="String(version.version_id)">
              <td class="num">{{ version.version }}</td>
              <td><span class="badge" :class="version.status === 'CONFIRMED' ? 'ok' : 'muted'">{{ version.status }}</span></td>
              <td class="mono small">{{ new Date(String(version.created_at)).toLocaleString() }}</td>
              <td class="small">{{ version.confirmed_by || '—' }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section v-if="history.length" class="card">
        <div class="card-head"><h2>校验历史</h2></div>
        <div v-for="item in history.slice(0, 5)" :key="item.validated_at" class="small" style="margin-bottom: 6px">
          <span class="badge" :class="item.passed ? 'ok' : 'err'">{{ item.passed ? 'PASS' : 'FAIL' }}</span>
          <span class="mono muted"> {{ new Date(item.validated_at).toLocaleString() }}</span>
          <span class="muted"> · {{ item.findings.filter((f) => f.severity === 'ERROR').length }} 个错误</span>
        </div>
      </section>
    </div>
  </div>
</template>
