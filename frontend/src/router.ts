import { createRouter, createWebHistory } from 'vue-router'

// 只保留下载中心：所有旧入口一律回到 /downloads。
const routes = [
  { path: '/', redirect: '/downloads' },
  { path: '/downloads', name: 'downloads', component: () => import('./views/DownloadsView.vue') },
  {
    path: '/downloads/:viewId',
    name: 'download-detail',
    component: () => import('./views/TaskDetailView.vue')
  },
  {
    path: '/system',
    name: 'system',
    component: () => import('./views/SystemView.vue')
  },
  { path: '/:pathMatch(.*)*', redirect: '/downloads' }
]

export default createRouter({
  history: createWebHistory(),
  routes
})
