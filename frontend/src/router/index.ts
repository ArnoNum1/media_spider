import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'

import AccountsView from '@/views/AccountsView.vue'
import CollectView from '@/views/CollectView.vue'
import DashboardView from '@/views/DashboardView.vue'
import RecordsView from '@/views/RecordsView.vue'

const routes: RouteRecordRaw[] = [
  {
    path: '/',
    redirect: '/dashboard',
  },
  {
    path: '/dashboard',
    name: 'dashboard',
    component: DashboardView,
    meta: { title: '仪表盘' },
  },
  {
    path: '/collect',
    name: 'collect',
    component: CollectView,
    meta: { title: '自动化采集' },
  },
  {
    path: '/records',
    name: 'records',
    component: RecordsView,
    meta: { title: '执行记录' },
  },
  {
    path: '/accounts',
    name: 'accounts',
    component: AccountsView,
    meta: { title: '登录管理' },
  },
  {
    path: '/:pathMatch(.*)*',
    redirect: '/dashboard',
  },
]

const router = createRouter({
  history: createWebHistory('/'),
  routes,
})

router.afterEach((to) => {
  const pageTitle = typeof to.meta.title === 'string' ? to.meta.title : ''
  document.title = pageTitle ? `${pageTitle} - 舆情采集工作台` : '舆情采集工作台'
})

export default router
