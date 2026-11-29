<script setup lang="ts">
// 首次启动向导：让没有 API 使用经验的人也能完成基础配置。
// 原则：每一步只问一件事；可选服务可跳过；跳过不阻塞后续使用。
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import type { SetupStatus } from '../types'
import ProviderQuickSetup from './ProviderQuickSetup.vue'

const open = ref(false)
const step = ref(0)
const status = ref<SetupStatus | null>(null)
const busy = ref(false)
const error = ref<string | null>(null)
const aiSaved = ref<string | null>(null)

const steps = ['欢迎', '配置 AI', '数据源', '存储位置', 'DBAS（可选）', '完成']

const aiReady = computed(() => status.value?.ai.configured || !!aiSaved.value)
const dbas = computed(() => (status.value?.dbas ?? {}) as { available?: boolean; enabled?: boolean })

async function load() {
  try {
    status.value = await api.setupStatus()
    if (!status.value.first_run_completed) {
      open.value = true
    }
  } catch (err) {
    error.value = (err as Error).message
  }
}

onMounted(load)

function next() {
  step.value = Math.min(step.value + 1, steps.length - 1)
}

function back() {
  step.value = Math.max(step.value - 1, 0)
}

async function refresh() {
  try {
    status.value = await api.setupStatus()
  } catch {
    // 刷新失败不打断向导
  }
}

async function finish() {
  busy.value = true
  try {
    await api.completeSetup()
    open.value = false
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    busy.value = false
  }
}

function skip() {
  // 跳过只关闭本次弹窗，不写入"已完成"，下次启动会再出现。
  open.value = false
}
</script>

<template>
  <div v-if="open" class="wizard-mask" role="dialog" aria-modal="true" aria-label="首次配置向导">
    <div class="wizard">
      <header>
        <div>
          <div class="eyebrow">首次配置 · 大约 3 分钟</div>
          <h2>{{ steps[step] }}</h2>
        </div>
        <button class="btn ghost sm" @click="skip">稍后配置</button>
      </header>

      <ol class="dots" aria-hidden>
        <li v-for="(label, index) in steps" :key="label" :class="{ active: index === step, done: index < step }" />
      </ol>

      <div class="body">
        <div v-if="error" class="notice err">{{ error }}</div>

        <template v-if="step === 0">
          <p>RDH 是一个跑在你自己电脑上的科研数据工作台。配置好之后，你可以：</p>
          <ul>
            <li>用自然语言描述数据需求，让 AI 理解变量、时间范围与空间范围；</li>
            <li>自动规划从 NCAR / CDS 等数据源下载，并实时看到进度；</li>
            <li>下载完成后自动校验完整性，并把结果交接给 DBAS。</li>
          </ul>
          <p class="small muted">
            你的 Key、下载计划与数据都留在本机。AI 不可用时，已确认的下载计划照样执行。
          </p>
        </template>

        <template v-else-if="step === 1">
          <div v-if="aiReady" class="notice ok">
            已配置 AI 服务：<strong>{{ status?.ai.provider?.label || aiSaved }}</strong>
            <span v-if="status?.ai.provider?.default_model" class="mono small">
              · {{ status.ai.provider.default_model }}
            </span>
          </div>
          <template v-else>
            <p class="small muted">
              没有 API Key 也能使用 RDH 的下载功能，但 AI 对话与规划需要它。
              密钥只保存在本机后端，不会进入浏览器存储或聊天记录。
            </p>
            <ProviderQuickSetup compact @saved="(id) => { aiSaved = id; refresh() }" />
          </template>
        </template>

        <template v-else-if="step === 2">
          <p class="small muted">
            数据源决定你能下载什么。可以只配置一个，也可以先跳过，之后在「数据源」页随时补。
          </p>
          <ul class="source-list">
            <li v-for="source in status?.sources ?? []" :key="source.source_id">
              <strong>{{ source.label }}</strong>
              <span class="badge" :class="source.status === 'CONFIGURED' ? 'ok' : source.status === 'NOT_IMPLEMENTED' ? 'muted' : 'warn'">
                {{ source.status_label || source.status }}
              </span>
              <div class="small muted">{{ source.auth_kind }}</div>
            </li>
          </ul>
          <a class="btn ghost" href="/sources" target="_blank" rel="noopener">打开数据源页配置 →</a>
        </template>

        <template v-else-if="step === 3">
          <p>
            数据默认保存在工作目录下：
            <code class="mono">{{ status?.storage.root }}</code>
          </p>
          <p class="small muted">
            可用空间 {{ status?.storage.free_gib }} GiB（共 {{ status?.storage.total_gib }} GiB）。
            换到更大的磁盘、或使用外接 SSD，可以在存储设置里修改。
          </p>
          <a class="btn ghost" href="/settings/storage" target="_blank" rel="noopener">打开存储设置 →</a>
        </template>

        <template v-else-if="step === 4">
          <div class="notice" :class="dbas.available ? 'ok' : ''">
            {{ dbas.available ? '检测到 DBAS 可用。' : '未检测到 DBAS——这是可选的，跳过不影响下载与验证。' }}
          </div>
          <a class="btn ghost" href="/settings/integrations" target="_blank" rel="noopener">配置 DBAS →</a>
        </template>

        <template v-else>
          <p>配置完成。当前状态：</p>
          <ul class="summary">
            <li>AI 服务：{{ aiReady ? '已配置' : '未配置（可稍后补）' }}</li>
            <li>
              数据源：{{ (status?.sources ?? []).filter((item) => item.status === 'CONFIGURED').length }} 个已配置
            </li>
            <li>存储：<span class="mono small">{{ status?.storage.root }}</span></li>
            <li>DBAS：{{ dbas.available ? '可用' : '未连接（可选）' }}</li>
            <li>Local API Key：{{ status?.local_api.exists ? '已初始化' : '未初始化' }}</li>
          </ul>
        </template>
      </div>

      <footer>
        <button class="btn ghost" :disabled="step === 0" @click="back">上一步</button>
        <div class="spacer" />
        <button v-if="step < steps.length - 1" class="btn primary" @click="next">
          {{ step === 0 ? '开始配置' : aiReady && step === 1 ? '下一步' : '下一步（可跳过）' }}
        </button>
        <button v-else class="btn primary" :disabled="busy" @click="finish">
          {{ busy ? '保存中…' : '完成并进入工作台' }}
        </button>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.wizard-mask {
  position: fixed;
  inset: 0;
  z-index: 60;
  background: rgba(12, 20, 16, 0.45);
  display: grid;
  place-items: center;
  padding: 24px;
}
.wizard {
  width: min(720px, 100%);
  max-height: 86vh;
  overflow: auto;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 14px;
  box-shadow: var(--shadow);
  padding: 20px 22px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
}
.eyebrow {
  font-size: 0.72rem;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--muted);
}
.dots {
  display: flex;
  gap: 6px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.dots li {
  height: 3px;
  flex: 1;
  background: var(--line);
  border-radius: 2px;
}
.dots li.active {
  background: var(--accent);
}
.dots li.done {
  background: var(--accent-soft);
}
.body {
  display: flex;
  flex-direction: column;
  gap: 10px;
  font-size: 0.88rem;
}
.body ul {
  margin: 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.source-list {
  list-style: none !important;
  padding-left: 0 !important;
}
.source-list li {
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
}
.summary {
  list-style: none !important;
  padding-left: 0 !important;
}
footer {
  display: flex;
  gap: 10px;
  align-items: center;
  border-top: 1px solid var(--line);
  padding-top: 12px;
}
.spacer {
  flex: 1;
}
</style>
