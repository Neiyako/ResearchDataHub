<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { api } from '../api'
import type { Provider, ProviderPreset } from '../types'

type Status = { kind: 'ok' | 'err' | 'info'; text: string } | null

const presets = ref<ProviderPreset[]>([])
const providers = ref<Provider[]>([])
const defaultId = ref<string | null>(null)
const selected = ref<string | null>(null)
const apiKey = ref('')
const models = ref<string[]>([])
const model = ref('')
const manualModel = ref('')
const busy = ref(false)
const status = ref<Status>(null)
const testing = ref<Record<string, string>>({})
const error = ref<string | null>(null)

const advanced = reactive({
  provider_id: '',
  label: '',
  protocol: 'openai-compatible',
  base_url: '',
  timeout_seconds: 60,
  max_output_tokens: null as number | null,
  temperature: null as number | null,
  supports_temperature: true
})

const chosenPreset = computed(() => presets.value.find((item) => item.preset_id === selected.value) ?? null)
const isCustom = computed(() => selected.value === 'custom')
const canDiscover = computed(() => !!apiKey.value && !busy.value)
const canSave = computed(() => {
  if (!selected.value || busy.value) return false
  if (isCustom.value) {
    return !!advanced.provider_id && !!advanced.base_url && !!(model.value || manualModel.value)
  }
  return !!apiKey.value && !!(model.value || manualModel.value)
})

async function load() {
  try {
    const [presetResponse, providerResponse] = await Promise.all([api.providerPresets(), api.providers()])
    presets.value = presetResponse.presets
    providers.value = providerResponse.providers
    defaultId.value = providerResponse.default_provider_id
    if (presetResponse.error) error.value = presetResponse.error
  } catch (err) {
    error.value = (err as Error).message
  }
}

onMounted(load)

function choose(id: string) {
  selected.value = id
  apiKey.value = ''
  models.value = []
  model.value = ''
  manualModel.value = ''
  status.value = null
  const preset = presets.value.find((item) => item.preset_id === id)
  Object.assign(advanced, {
    provider_id: preset ? preset.preset_id : '',
    label: preset ? preset.label : '',
    protocol: preset ? preset.protocol : 'openai-compatible',
    base_url: preset ? preset.base_url : 'https://api.example.com/v1',
    timeout_seconds: 60,
    max_output_tokens: null,
    temperature: null,
    supports_temperature: true
  })
}

async function discover() {
  if (!selected.value) return
  busy.value = true
  status.value = { kind: 'info', text: '正在连接并获取模型列表…' }
  models.value = []
  try {
    const result = await api.discoverPresetModels({
      api_key: apiKey.value,
      base_url: advanced.base_url || undefined,
      protocol: advanced.protocol
    })
    if (!result.ok) {
      status.value = { kind: 'err', text: `连接失败：${result.error ?? '未知错误'}` }
      return
    }
    models.value = result.models ?? []
    if (models.value.length) {
      model.value = models.value[0]
      status.value = { kind: 'ok', text: `连接成功，服务返回 ${models.value.length} 个模型。` }
    } else {
      status.value = { kind: 'info', text: '连接成功，但服务没有返回模型列表；请手动填写模型名。' }
    }
  } catch (err) {
    status.value = { kind: 'err', text: `连接失败：${(err as Error).message}` }
  } finally {
    busy.value = false
  }
}

async function save() {
  if (!selected.value) return
  busy.value = true
  status.value = null
  const chosen = model.value || manualModel.value
  try {
    if (isCustom.value) {
      await api.createProvider({
        provider_id: advanced.provider_id,
        label: advanced.label || advanced.provider_id,
        protocol: advanced.protocol,
        base_url: advanced.base_url,
        default_model: chosen,
        models: chosen ? [chosen] : [],
        api_key: apiKey.value || undefined,
        timeout_seconds: advanced.timeout_seconds,
        max_output_tokens: advanced.max_output_tokens,
        temperature: advanced.supports_temperature ? advanced.temperature : null,
        supports_temperature: advanced.supports_temperature
      })
    } else {
      await api.createProviderFromPreset({
        preset_id: selected.value,
        api_key: apiKey.value,
        model: chosen,
        label: advanced.label || undefined,
        base_url: advanced.base_url && advanced.base_url !== chosenPreset.value?.base_url
          ? advanced.base_url
          : undefined,
        timeout_seconds: advanced.timeout_seconds,
        max_output_tokens: advanced.max_output_tokens,
        temperature: advanced.supports_temperature ? advanced.temperature : null,
        supports_temperature: advanced.supports_temperature
      })
    }
    status.value = { kind: 'ok', text: '已保存。API Key 只在本地保存，页面不会再显示明文。' }
    apiKey.value = ''
    selected.value = null
    await load()
  } catch (err) {
    status.value = { kind: 'err', text: (err as Error).message }
  } finally {
    busy.value = false
  }
}

async function test(provider: Provider) {
  testing.value = { ...testing.value, [provider.provider_id]: '测试中…' }
  try {
    const result = await api.testProvider(provider.provider_id)
    testing.value = {
      ...testing.value,
      [provider.provider_id]: result.ok
        ? `可用 · ${result.model} · ${result.latency_ms} ms`
        : `失败 · ${result.error}`
    }
  } catch (err) {
    testing.value = { ...testing.value, [provider.provider_id]: `失败 · ${(err as Error).message}` }
  }
}

async function makeDefault(provider: Provider) {
  try {
    await api.setDefaultProvider(provider.provider_id)
    defaultId.value = provider.provider_id
  } catch (err) {
    error.value = (err as Error).message
  }
}

async function remove(provider: Provider) {
  if (!window.confirm(`删除 ${provider.label} 及其本地密钥？`)) return
  try {
    await api.deleteProvider(provider.provider_id)
    await load()
  } catch (err) {
    error.value = (err as Error).message
  }
}
</script>

<template>
  <div class="page-head">
    <div>
      <h1>AI 服务</h1>
      <div class="sub">
        选择你正在使用的服务商，粘贴 API Key 即可。模型列表会自动获取，不需要填写协议、超时等技术参数。
      </div>
    </div>
  </div>

  <div v-if="error" class="notice err" style="margin-bottom: 14px">{{ error }}</div>
  <div v-if="status" class="notice" :class="status.kind" style="margin-bottom: 14px">
    {{ status.text }}
  </div>

  <section class="card">
    <div class="card-head"><h2>1. 选择 AI 服务商</h2></div>
    <div class="preset-grid">
      <button
        v-for="preset in presets"
        :key="preset.preset_id"
        class="preset-card"
        :class="{ active: selected === preset.preset_id }"
        @click="choose(preset.preset_id)"
      >
        <strong>{{ preset.label }}</strong>
        <span class="mono small muted">{{ preset.protocol }}</span>
      </button>
      <button class="preset-card" :class="{ active: isCustom }" @click="choose('custom')">
        <strong>自定义服务</strong>
        <span class="small muted">其他兼容 OpenAI / Anthropic 的服务</span>
      </button>
    </div>
    <div v-if="!presets.length" class="empty">预置目录不可用；仍可选择「自定义服务」手动填写。</div>
  </section>

  <section v-if="selected" class="card" style="margin-top: 14px">
    <div class="card-head">
      <h2>2. 填写凭据</h2>
      <a v-if="chosenPreset" :href="chosenPreset.key_url" target="_blank" rel="noopener" class="small">
        去哪里获取 API Key ↗
      </a>
    </div>

    <div v-if="isCustom" class="form-grid">
      <label class="field">标识（小写）<input v-model="advanced.provider_id" placeholder="my-service" /></label>
      <label class="field">显示名<input v-model="advanced.label" placeholder="我的服务" /></label>
    </div>

    <label class="field" style="margin-top: 10px">
      API Key
      <input
        v-model="apiKey"
        type="password"
        autocomplete="off"
        spellcheck="false"
        placeholder="粘贴后点击下面的按钮；不会显示在日志、响应或下载计划里"
      />
    </label>

    <div class="row" style="margin-top: 10px">
      <button class="btn primary" :disabled="!canDiscover" @click="discover">
        {{ busy ? '请稍候…' : '测试连接并获取模型' }}
      </button>
      <span v-if="chosenPreset" class="small muted mono">{{ advanced.base_url }}</span>
    </div>


    <div v-if="models.length" class="field" style="margin-top: 14px">
      <div class="spread">
        <span>选择模型（{{ models.length }} 个可用）</span>
        <button class="btn sm ghost" @click="models = []; manualModel = ''">手动填写</button>
      </div>
      <select v-model="model">
        <option v-for="name in models" :key="name" :value="name">{{ name }}</option>
      </select>
    </div>
    <label v-else class="field" style="margin-top: 14px">
      模型名称
      <input v-model="manualModel" placeholder="例如服务商文档里给出的模型 ID" />
      <span class="small muted">
        没有自动获取到列表时手动填写；可参考
        <a v-if="chosenPreset" :href="chosenPreset.docs_url" target="_blank" rel="noopener">官方文档 ↗</a>
      </span>
    </label>

    <details style="margin-top: 14px">
      <summary class="small muted">高级设置（一般不需要修改）</summary>
      <div class="form-grid" style="margin-top: 10px">
        <label class="field">Base URL<input v-model="advanced.base_url" class="mono" /></label>
        <label class="field" v-if="!isCustom">
          协议
          <select v-model="advanced.protocol">
            <option value="openai-compatible">openai-compatible</option>
            <option value="anthropic-compatible">anthropic-compatible</option>
          </select>
        </label>
        <label class="field">超时（秒）<input v-model.number="advanced.timeout_seconds" type="number" min="1" /></label>
        <label class="field">
          最大输出 Token（留空用服务默认）
          <input v-model.number="advanced.max_output_tokens" type="number" min="1" placeholder="默认" />
        </label>
        <label class="field">
          Temperature（留空用服务默认）
          <input v-model.number="advanced.temperature" type="number" step="0.1" min="0" max="2" placeholder="默认" />
        </label>
      </div>
    </details>

    <div class="row" style="margin-top: 14px">
      <button class="btn primary" :disabled="!canSave" @click="save">保存</button>
      <button class="btn ghost" @click="selected = null">取消</button>
    </div>
  </section>

  <section class="card" style="margin-top: 14px">
    <div class="card-head"><h2>已配置的服务</h2></div>
    <div v-if="!providers.length" class="empty">
      还没有配置 AI 服务。不配置也能手工导入计划并下载，只是不能使用对话规划。
    </div>
    <div v-for="provider in providers" :key="provider.provider_id" class="card tight" style="margin-bottom: 10px">
      <div class="spread">
        <div>
          <strong>{{ provider.label }}</strong>
          <span v-if="defaultId === provider.provider_id" class="badge ok" style="margin-left: 8px">默认</span>
          <div class="mono small muted">{{ provider.base_url }}</div>
          <div class="mono small muted">当前模型：{{ provider.default_model }}</div>
        </div>
        <span class="badge" :class="provider.has_secret ? 'ok' : 'warn'">
          {{ provider.has_secret ? 'Key 已保存' : '缺少 Key' }}
        </span>
      </div>
      <div class="row" style="margin-top: 8px">
        <button class="btn sm" @click="test(provider)">测试</button>
        <button
          v-if="defaultId !== provider.provider_id"
          class="btn sm"
          @click="makeDefault(provider)"
        >
          设为默认
        </button>
        <button class="btn sm danger" @click="remove(provider)">删除</button>
        <span v-if="testing[provider.provider_id]" class="small muted">{{ testing[provider.provider_id] }}</span>
      </div>
    </div>
  </section>
</template>

<style scoped>
.preset-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 10px;
}
.preset-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  align-items: flex-start;
  padding: 12px 14px;
  border: 1px solid var(--line, #ddd);
  border-radius: 10px;
  background: transparent;
  cursor: pointer;
  text-align: left;
}
.preset-card:hover {
  border-color: var(--accent, #2f6fed);
}
.preset-card.active {
  border-color: var(--accent, #2f6fed);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent, #2f6fed) 25%, transparent);
}
</style>
