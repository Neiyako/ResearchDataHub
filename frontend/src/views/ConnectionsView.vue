<script setup lang="ts">
// 「凭据与连接」中心：四类凭据分开呈现，状态用文字说明，而不是一个绿勾。
// A  AI Provider      B 科研数据源      C RDH Local API      D 可选集成（DBAS）
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import type { SetupStatus } from '../types'
import ProviderQuickSetup from '../components/ProviderQuickSetup.vue'

const status = ref<SetupStatus | null>(null)
const error = ref<string | null>(null)
const showSetup = ref(false)

const aiBadge = computed(() => {
  if (!status.value) return { cls: 'muted', text: '读取中' }
  if (!status.value.ai.configured) return { cls: 'warn', text: '未配置' }
  return { cls: 'ok', text: '已配置' }
})

const sourceBadge = (state: string) => {
  if (state === 'CONFIGURED') return { cls: 'ok', text: '已配置' }
  if (state === 'NOT_IMPLEMENTED') return { cls: 'muted', text: '暂未支持' }
  return { cls: 'warn', text: '未配置' }
}

const dbasReady = computed(() => {
  const dbas = (status.value?.dbas ?? {}) as { available?: boolean; enabled?: boolean }
  if (dbas.enabled === false) return { cls: 'muted', text: '未启用（可选）' }
  return dbas.available ? { cls: 'ok', text: '可用' } : { cls: 'warn', text: '未连接' }
})

const CAPABILITY_LABELS: Record<string, string> = {
  streaming: '流式',
  tool_calling: '工具调用',
  reasoning: '深度思考',
  vision: '图片理解',
  file_upload: '附件',
  web_search: '联网搜索',
  citation: '引用',
  speech: '语音',
  structured_output: '结构化输出'
}

async function load() {
  error.value = null
  try {
    status.value = await api.setupStatus()
  } catch (err) {
    error.value = (err as Error).message
  }
}

onMounted(load)

async function onSaved() {
  showSetup.value = false
  await load()
}
</script>

<template>
  <div class="page-head">
    <div>
      <h1>凭据与连接</h1>
      <div class="sub">
        这里按用途分开管理凭据：AI 服务的 Key 用来对话；科研数据源的认证用来下载数据；
        RDH Local API Key 只给本机 Agent 用。三者互不通用。
      </div>
    </div>
    <button class="btn" @click="load">刷新状态</button>
  </div>

  <div v-if="error" class="notice err" style="margin-bottom: 14px">{{ error }}</div>

  <!-- A. AI 服务 -->
  <section class="card">
    <div class="card-head">
      <h2>1 · AI 服务（对话与规划）</h2>
      <span class="badge" :class="aiBadge.cls">{{ aiBadge.text }}</span>
    </div>
    <template v-if="status?.ai.provider">
      <p>
        <strong>{{ status.ai.provider.label }}</strong>
        <span class="mono small muted"> · {{ status.ai.provider.default_model }}</span>
        <span class="small muted"> · 密钥后端：{{ status.ai.secret_backend === 'keyring' ? '系统钥匙串' : '本地加密文件（0600）' }}</span>
      </p>
      <div class="caps">
        <span
          v-for="(state, name) in status.ai.capabilities"
          :key="name"
          class="badge"
          :class="state === 'SUPPORTED' ? 'ok' : state === 'UNSUPPORTED' ? 'muted' : 'info'"
        >
          {{ CAPABILITY_LABELS[name] ?? name }}{{ state === 'SUPPORTED' ? '' : state === 'UNSUPPORTED' ? '（不支持）' : '（未验证）' }}
        </span>
      </div>
      <p class="small muted" style="margin-top: 8px">
        能力标签来自服务商目录与运行时探测；「未验证」不会被当成可用，相关功能会自动隐藏。
      </p>
    </template>
    <p v-else class="muted">
      还没有配置 AI 服务商。选择服务商、粘贴 Key 即可开始；不需要填 Base URL 或模型名。
    </p>
    <div class="row">
      <button class="btn primary" @click="showSetup = !showSetup">
        {{ showSetup ? '收起向导' : status?.ai.configured ? '更换服务商 / Key' : '开始配置' }}
      </button>
      <a class="btn ghost" href="/settings/providers">高级管理</a>
      <a class="btn ghost" href="/assistant">进入 AI 助手</a>
    </div>
    <div v-if="showSetup" style="margin-top: 14px">
      <ProviderQuickSetup @saved="onSaved" />
    </div>
  </section>

  <!-- B. 科研数据源 -->
  <section class="card" style="margin-top: 14px">
    <div class="card-head">
      <h2>2 · 科研数据源（下载数据）</h2>
      <a href="/sources" class="small">打开数据源页 →</a>
    </div>
    <div class="source-list">
      <div v-for="source in status?.sources ?? []" :key="source.source_id" class="source-row">
        <div>
          <strong>{{ source.label }}</strong>
          <div class="small muted">{{ source.auth_kind }}</div>
          <details class="small">
            <summary>怎么配置</summary>
            <ol>
              <li v-for="(step, index) in source.setup_steps" :key="index">{{ step }}</li>
            </ol>
            <a :href="source.docs_url" target="_blank" rel="noopener">官方入口 ↗</a>
          </details>
        </div>
        <span class="badge" :class="sourceBadge(source.status).cls">
          {{ source.status_label || sourceBadge(source.status).text }}
        </span>
      </div>
    </div>
    <p class="small muted" style="margin-top: 10px">
      连通性 ≠ 认证 ≠ 数据集权限。这里只显示配置状态；某个数据集能否下载，由真实探测与资格验证决定。
    </p>
  </section>

  <!-- C. 本地服务 -->
  <section class="card" style="margin-top: 14px">
    <div class="card-head">
      <h2>3 · 本地服务（Agent / MCP 接入）</h2>
      <span class="badge" :class="status?.local_api.exists ? 'ok' : 'warn'">
        {{ status?.local_api.exists ? '已初始化' : '未初始化' }}
      </span>
    </div>
    <p class="small muted">
      RDH Local API Key 由 RDH 自动生成，只用于本机 Agent / MCP 客户端访问 REST API，
      与 AI 服务商 Key 完全不同。浏览器同源访问不需要它。
    </p>
    <dl class="kv">
      <dt>监听范围</dt>
      <dd>{{ status?.local_api.scope }}</dd>
      <dt>密钥文件</dt>
      <dd class="mono small">{{ status?.local_api.key_path }}</dd>
      <dt>当前密钥</dt>
      <dd class="mono small">{{ status?.local_api.masked || '（不存在）' }}</dd>
    </dl>
    <p class="small muted">
      接入方式：请求头加 <code>Authorization: Bearer &lt;local key&gt;</code> 或
      <code>X-RDH-Key</code>。轮换请用 CLI（<code>rdh app rotate-key</code> 若可用）或删除密钥文件后重启服务。
    </p>
  </section>

  <!-- D. 可选集成 -->
  <section class="card" style="margin-top: 14px">
    <div class="card-head">
      <h2>4 · 可选集成（DBAS 等）</h2>
      <span class="badge" :class="dbasReady.cls">{{ dbasReady.text }}</span>
    </div>
    <p class="small muted">
      DBAS 用于把下载完成的数据集交给下游数据库。没有部署 DBAS 时跳过即可，不影响下载与验证。
    </p>
    <a class="btn ghost" href="/settings/integrations">配置 DBAS</a>
  </section>
</template>

<style scoped>
.caps {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.row {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 12px;
}
.source-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.source-row {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 14px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 9px;
}
.source-row details ol {
  margin: 6px 0;
  padding-left: 18px;
}
.kv {
  display: grid;
  grid-template-columns: 110px 1fr;
  gap: 4px 12px;
  margin: 10px 0;
}
.kv dt {
  color: var(--muted);
  font-size: 0.82rem;
}
.kv dd {
  margin: 0;
}
</style>
