import { createRouter, createWebHistory } from 'vue-router'

// 导航只保留五项（首页 / AI 助手 / 下载中心 / 数据源 / 设置）。
// 旧的独立「验证报告」「高级诊断」「计划列表」页面已合并，路径保留重定向，
// 避免书签与深链接 404。
const routes = [
  { path: '/', name: 'home', component: () => import('./views/DashboardView.vue') },
  { path: '/assistant', name: 'assistant', component: () => import('./views/AssistantView.vue') },
  // 旧的规划对话页（表单式计划生成）保留在二级路径，历史书签仍可用。
  { path: '/assistant/planning', name: 'planning', component: () => import('./views/PlanningView.vue') },
  { path: '/downloads', name: 'downloads', component: () => import('./views/DownloadsView.vue') },
  {
    path: '/downloads/:viewId',
    name: 'download-detail',
    component: () => import('./views/TaskDetailView.vue')
  },
  { path: '/plans/:planId', name: 'plan-detail', component: () => import('./views/PlanDetailView.vue') },
  { path: '/sources', name: 'sources', component: () => import('./views/SourcesView.vue') },
  {
    path: '/connections',
    name: 'connections',
    component: () => import('./views/ConnectionsView.vue')
  },
  { path: '/settings/:section?', name: 'settings', component: () => import('./views/SettingsView.vue') },

  // 兼容旧路径
  { path: '/planning', redirect: '/assistant' },
  { path: '/plans', redirect: '/downloads' },
  { path: '/validation', redirect: '/downloads' },
  { path: '/benchmark', redirect: '/settings/advanced' },
  { path: '/storage', redirect: '/settings/storage' },
  { path: '/providers', redirect: '/settings/providers' },
  { path: '/:pathMatch(.*)*', redirect: '/' }
]

export default createRouter({
  history: createWebHistory(),
  routes
})
