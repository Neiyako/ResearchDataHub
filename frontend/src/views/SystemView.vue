<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api } from '../api'
import type {
  AgentBootstrap,
  AgentHealth,
  AgentPolicyRow,
  AgentProfileRow,
  AgentSkill
} from '../types'

const loading = ref(true)
const error = ref<string | null>(null)
const bootstrap = ref<AgentBootstrap | null>(null)
const health = ref<AgentHealth | null>(null)
const skills = ref<AgentSkill[]>([])
const profiles = ref<AgentProfileRow[]>([])
const policies = ref<AgentPolicyRow[]>([])
const registryVersion = ref('')
const keyword = ref('')

function statusClass(status: string): string {
  if (status === 'PASS' || status === 'ok') return 'badge ok'
  if (status === 'WARN') return 'badge warn'
  if (status === 'FAIL') return 'badge err'
  return 'badge muted'
}

async function load() {
  loading.value = true
  error.value = null
  try {
    const [boot, healthResult, skillResult, profileResult, policyResult] = await Promise.all([
      api.agentBootstrap(),
      api.agentHealth(),
      api.agentSkills(),
      api.profiles(keyword.value),
      api.policies()
    ])
    bootstrap.value = boot
    health.value = healthResult
    skills.value = skillResult.skills
    profiles.value = profileResult.profiles
    policies.value = policyResult.policies
    registryVersion.value = policyResult.registry_version
  } catch (err) {
    error.value = (err as Error).message
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <section>
    <header class="page-head">
      <div>
        <h1>Agent 集成</h1>
        <div class="sub">
          外部 Agent 通过 Bootstrap 了解 RDH；这里展示它们实际看到的版本、Skills、Profiles 与 Policies。
        </div>
      </div>
      <button class="btn" :disabled="loading" @click="load">{{ loading ? '读取中…' : '刷新' }}</button>
    </header>

    <div v-if="error" class="notice err">读取失败：{{ error }}</div>

    <div
      v-if="bootstrap"
      style="display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; margin-bottom: 14px"
    >
      <div class="card">
        <div class="metric">
          <span class="label">RDH 版本</span>
          <span class="value">{{ bootstrap.runtime.package_version }}</span>
          <span class="hint mono">{{ bootstrap.runtime.install_mode }}</span>
        </div>
      </div>
      <div class="card">
        <div class="metric">
          <span class="label">数据库 schema</span>
          <span class="value">{{ bootstrap.environment.schema_version ?? '—' }}</span>
          <span class="hint">{{ bootstrap.environment.database_ready ? '已就绪' : '未就绪' }}</span>
        </div>
      </div>
      <div class="card">
        <div class="metric">
          <span class="label">数据源</span>
          <span class="value">{{ bootstrap.environment.sources_enabled }}/{{ bootstrap.environment.sources_configured }}</span>
          <span class="hint">已启用 / 已配置</span>
        </div>
      </div>
      <div class="card">
        <div class="metric">
          <span class="label">Skills</span>
          <span class="value">{{ bootstrap.agent.skill_count }}</span>
          <span class="hint">工具 {{ bootstrap.agent.tool_count }} 个</span>
        </div>
      </div>
      <div class="card">
        <div class="metric">
          <span class="label">Profiles</span>
          <span class="value">{{ bootstrap.knowledge.profiles_available }}</span>
          <span class="hint">可复用科学配置</span>
        </div>
      </div>
      <div class="card">
        <div class="metric">
          <span class="label">Policies</span>
          <span class="value">{{ bootstrap.knowledge.policy_count }}</span>
          <span class="hint mono">{{ bootstrap.knowledge.policies_version }}</span>
        </div>
      </div>
    </div>

    <div v-if="health" class="card" style="margin-bottom: 14px">
      <div class="card-head">
        <strong>就绪度</strong>
        <span :class="statusClass(health.status)">{{ health.status }}</span>
      </div>
      <table style="width: 100%">
        <thead>
          <tr><th style="white-space: nowrap">检查项</th><th>状态</th><th>明细</th></tr>
        </thead>
        <tbody>
          <tr v-for="item in health.checks" :key="item.check">
            <td class="mono" style="white-space: nowrap">{{ item.check }}</td>
            <td><span :class="statusClass(item.status)">{{ item.status }}</span></td>
            <td class="small muted">{{ item.detail }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="bootstrap && bootstrap.next_actions.length" class="card" style="margin-bottom: 14px">
      <div class="card-head"><strong>Agent 下一步</strong></div>
      <ul class="small">
        <li v-for="(action, index) in bootstrap.next_actions" :key="index">
          <code>{{ action.action }}</code>
          <span v-if="action.tool"> → <code>{{ action.tool }}</code></span>
          <span v-else-if="action.command"> → <code>{{ action.command }}</code></span>
          <span class="muted"> — {{ action.reason }}</span>
        </li>
      </ul>
    </div>

    <div class="card" style="margin-bottom: 14px">
      <div class="card-head"><strong>Skills</strong><span class="small muted">{{ skills.length }} 个</span></div>
      <table style="width: 100%">
        <thead><tr><th>名称</th><th>版本</th><th>说明</th></tr></thead>
        <tbody>
          <tr v-for="skill in skills" :key="skill.name">
            <td class="mono">{{ skill.name }}</td>
            <td>{{ skill.version }}</td>
            <td class="small muted">{{ skill.description }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="card" style="margin-bottom: 14px">
      <div class="card-head">
        <strong>Profiles</strong>
        <div style="display: flex; gap: 8px">
          <input v-model="keyword" placeholder="搜索变量 / 区域" @keyup.enter="load" />
          <button class="btn sm" :disabled="loading" @click="load">搜索</button>
        </div>
      </div>
      <table style="width: 100%">
        <thead><tr><th>Profile</th><th>数据集</th><th>版本</th><th>验证状态</th></tr></thead>
        <tbody>
          <tr v-for="profile in profiles" :key="`${profile.profile_id}@${profile.version}`">
            <td class="mono">{{ profile.profile_id }}</td>
            <td class="mono">{{ profile.dataset_id }}</td>
            <td>{{ profile.version }}</td>
            <td>
              <span :class="profile.verification_status === 'verified' ? 'badge ok' : 'badge warn'">
                {{ profile.verification_status }}
              </span>
            </td>
          </tr>
          <tr v-if="!profiles.length"><td colspan="4" class="muted small">没有匹配的 Profile</td></tr>
        </tbody>
      </table>
    </div>

    <div class="card" style="margin-bottom: 14px">
      <div class="card-head">
        <strong>Policies</strong>
        <span class="small muted mono">{{ registryVersion }}</span>
      </div>
      <table style="width: 100%">
        <thead><tr><th>策略</th><th>作用域</th><th>版本</th><th>状态</th></tr></thead>
        <tbody>
          <tr v-for="policy in policies" :key="`${policy.policy_id}@${policy.version}`">
            <td>
              <div class="mono">{{ policy.policy_id }}</div>
              <div class="small muted">{{ policy.title }}</div>
            </td>
            <td class="small">
              {{ policy.scope }}
              <span v-if="policy.source" class="muted"> / {{ policy.source }}</span>
              <span v-if="policy.dataset" class="muted"> / {{ policy.dataset }}</span>
            </td>
            <td>{{ policy.version }}</td>
            <td><span class="badge muted">{{ policy.status }}</span></td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-if="bootstrap && bootstrap.warnings.length" class="card">
      <div class="card-head"><strong>告警</strong></div>
      <ul class="small">
        <li v-for="(warning, index) in bootstrap.warnings" :key="index" class="muted">{{ warning }}</li>
      </ul>
    </div>
  </section>
</template>
