<script setup lang="ts">
// 新手向的 AI 服务商配置：选择服务商 → 粘贴 Key → 测试并自动发现模型 → 保存。
// 默认不出现 Base URL / 协议 / 超时等术语，高级项折叠在「高级设置」里。
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import type { ProviderPreset } from '../types'

const emit = defineEmits<{ saved: [providerId: string] }>()
const props = defineProps<{ compact?: boolean }>()

type Phase = 'choose' | 'credential' | 'done'
type Status = { kind: 'ok' | 'err' | 'info'; text: string } | null

const presets = ref<ProviderPreset[]>([])
const phase = ref<Phase>('choose')
const selected = ref<string | null>(null)
const apiKey = ref('')
const models = ref<string[]>([])
const model = ref('')
const manualModel = ref('')
const busy = ref(false)
const status = ref<Status>(null)
const savedProvider = ref<string | null>(null)
const showAdvanced = ref(false)
const advancedBaseUrl = ref('')

const chosen = computed(() => presets.value.find((item) => item.preset_id === selected.value) ?? null)
const canTest = computed(() => !!selected.value && apiKey.value.trim().length > 0 && !busy.value)
const canSave = computed(() => !busy.value && !!(model.value || manualModel.value.trim()))

const CAPABILITY_LABELS: Record<string, string> = {
  streaming: '流式输出',
  tool_calling: '工具调用',
  reasoning: '深度思考',
  vision: '图片理解',
  structured_output: '结构化输出',
}

onMounted(async () => {
  try {
    const response = await api.providerPresets()
    presets.value = response.presets
  } catch (error) {
    status.value = { kind: 'err', text: `读取服务商目录失败：${(error as Error).message}` }
  }
})

function choose(preset: ProviderPreset) {
  selected.value = preset.preset_id
  phase.value = 'credential'
  apiKey.value = ''
  models.value = []
  model.value = ''
  manualModel.value = ''
  advancedBaseUrl.value = ''
  status.value = null
}

/** 把后端错误码翻成可执行提示；不把 401 一律说成"网络错误"。 */
function explain(result: { error?: string; detail?: unknown }): string {
  const detail = (result.detail ?? {}) as { code?: string; hint?: string }
  const code = detail.code ?? ''
  if (code === 'ai.unauthorized') {
    return '这个 Key 无法通过认证：请确认复制完整、未被撤销，并且是当前服务商的 Key。'
  }
  if (code === 'ai.endpoint_not_found') {
    return '服务地址或模型不可用。先确认网络能访问该服务，再重试。'
  }
  if (code === 'ai.rate_limited') {
    return '请求太频繁，被服务商限流了。等一分钟再试。'
  }
  if (code === 'ai.server_error') {
    return '服务商暂时不可用（5xx）。稍后重试，或换一个服务商。'
  }
  return result.error || detail.hint || '连接失败，请检查 Key 与网络。'
}

async function testConnection() {
  if (!canTest.value || !chosen.value) return
  busy.value = true
  status.value = { kind: 'info', text: '正在向服务商验证 Key 并获取模型列表…' }
  models.value = []
  try {
    const result = await api.discoverPresetModels({
      api_key: apiKey.value.trim(),
      base_url: advancedBaseUrl.value.trim() || undefined,
      protocol: chosen.value.protocol
    })
    if (!result.ok) {
      status.value = { kind: 'err', text: explain(result) }
      return
    }
    models.value = result.models ?? []
    if (models.value.length) {
      model.value = models.value[0]
      status.value = {
        kind: 'ok',
        text: `Key 有效，服务返回 ${models.value.length} 个可用模型。选择默认模型后保存。`
      }
    } else {
      status.value = {
        kind: 'info',
        text: 'Key 有效，但服务没有返回模型列表。请在下方按官方文档填写模型名。'
      }
    }
  } catch (error) {
    status.value = { kind: 'err', text: `连接失败：${(error as Error).message}` }
  } finally {
    busy.value = false
  }
}

async function save() {
  if (!canSave.value || !chosen.value) return
  busy.value = true
  try {
    const chosenModel = model.value || manualModel.value.trim()
    await api.createProviderFromPreset({
      preset_id: chosen.value.preset_id,
      api_key: apiKey.value.trim(),
      model: chosenModel,
      base_url: advancedBaseUrl.value.trim() || undefined
    })
    savedProvider.value = chosen.value.preset_id
    apiKey.value = ''
    phase.value = 'done'
    status.value = { kind: 'ok', text: '已保存。密钥只在本机后端，页面与聊天记录都不会再出现它。' }
    emit('saved', chosen.value.preset_id)
  } catch (error) {
    status.value = { kind: 'err', text: `保存失败：${(error as Error).message}` }
  } finally {
    busy.value = false
  }
}

function restart() {
  phase.value = 'choose'
  selected.value = null
  status.value = null
  savedProvider.value = null
}
</script>

<template>
  <div class="quick-setup" :class="{ compact: props.compact }">
    <div v-if="status" class="notice" :class="status.kind" style="margin-bottom: 12px">
      {{ status.text }}
    </div>

    <template v-if="phase === 'choose'">
      <div class="preset-grid">
        <button
          v-for="preset in presets"
          :key="preset.preset_id"
          class="preset-card"
          @click="choose(preset)"
        >
          <strong>{{ preset.label }}</strong>
          <span class="small muted">{{ preset.notes || preset.protocol }}</span>
        </button>
      </div>
      <div v-if="!presets.length" class="empty">服务商目录不可用；请到「设置 → AI 服务」使用自定义服务。</div>
    </template>

    <template v-else-if="phase === 'credential' && chosen">
      <ol class="steps">
        <li>
          <span class="step-no">1</span>
          <div>
            打开
            <a :href="chosen.key_url" target="_blank" rel="noopener">「{{ chosen.label }}」控制台 ↗</a>
            ，登录后创建 API Key。
          </div>
        </li>
        <li>
          <span class="step-no">2</span>
          <div>复制生成的 Key（只显示一次，别关掉页面）。</div>
        </li>
        <li>
          <span class="step-no">3</span>
          <div>粘贴到下面，点「测试连接」。Key 只保存在本机。</div>
        </li>
      </ol>

      <label class="field">
        API Key
        <input v-model="apiKey" type="password" autocomplete="off" placeholder="粘贴到这里" />
      </label>

      <div class="row">
        <button class="btn primary" :disabled="!canTest" @click="testConnection">
          {{ busy ? '正在测试…' : '测试连接并获取模型' }}
        </button>
        <a :href="chosen.docs_url" target="_blank" rel="noopener" class="small muted">官方文档 ↗</a>
      </div>

      <div v-if="Object.keys(chosen.capabilities ?? {}).length" class="caps">
        <span class="small muted">该服务商声明的能力：</span>
        <span
          v-for="(state, name) in chosen.capabilities"
          :key="name"
          class="badge"
          :class="state === 'SUPPORTED' ? 'ok' : state === 'UNSUPPORTED' ? 'muted' : 'info'"
        >
          {{ CAPABILITY_LABELS[name] ?? name }}{{ state === 'SUPPORTED' ? '' : state === 'UNSUPPORTED' ? '（不支持）' : '（未验证）' }}
        </span>
      </div>

      <div v-if="models.length" class="field">
        <span>选择默认模型</span>
        <select v-model="model">
          <option v-for="item in models" :key="item" :value="item">{{ item }}</option>
        </select>
      </div>

      <details class="advanced">
        <summary>高级设置（一般不需要）</summary>
        <label class="field">
          自定义 Base URL（中转站/兼容网关）
          <input v-model="advancedBaseUrl" :placeholder="chosen.base_url" />
        </label>
        <label class="field">
          自定义模型 ID
          <input v-model="manualModel" placeholder="服务返回的模型名，例如 vendor-model-1" />
        </label>
        <p class="small muted">
          协议：{{ chosen.protocol }} · 目录核对日期：{{ chosen.last_verified_at || '未记录' }}
        </p>
      </details>

      <div class="row" style="margin-top: 12px">
        <button class="btn primary" :disabled="!canSave" @click="save">保存并开始使用</button>
        <button class="btn ghost" @click="restart">换一个服务商</button>
      </div>
    </template>

    <template v-else-if="phase === 'done'">
      <p>
        已保存 <strong>{{ savedProvider }}</strong>。现在可以直接
        <a href="/assistant">进入 AI 助手</a> 对话，它会调用本机的 RDH 工具查询数据源、任务与存储。
      </p>
      <button class="btn" @click="restart">再配置一个服务商</button>
    </template>
  </div>
</template>

<style scoped>
.quick-setup {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.preset-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 8px;
}
.preset-card {
  text-align: left;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--surface);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.preset-card:hover {
  border-color: var(--accent);
}
.steps {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 0.84rem;
}
.steps li {
  display: flex;
  gap: 8px;
  align-items: flex-start;
}
.step-no {
  flex: none;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 0.72rem;
  display: grid;
  place-items: center;
  font-weight: 600;
}
.row {
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
}
.caps {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
  align-items: center;
}
.advanced {
  border: 1px dashed var(--line);
  border-radius: 8px;
  padding: 8px 12px;
}
.advanced summary {
  cursor: pointer;
  font-size: 0.82rem;
  color: var(--muted);
}
</style>
