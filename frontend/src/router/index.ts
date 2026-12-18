import { ElMessage } from 'element-plus'
import { createRouter, createWebHistory } from 'vue-router'

import { ApiRequestError } from '@/api/http'
import MainLayout from '@/layouts/MainLayout.vue'
import { useAuthStore } from '@/stores/auth'

declare module 'vue-router' {
  interface RouteMeta {
    title?: string
    requiresAuth?: boolean
    adminOnly?: boolean
  }
}

// 已登录进入工作台，未登录先看产品展示页。
function landingRoute() {
  return useAuthStore().isAuthenticated ? { name: 'chat' } : { name: 'welcome' }
}

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  // 浏览器前进/后退时恢复原滚动位置，直接进入新页面时回到顶部。
  scrollBehavior: (_to, _from, savedPosition) => savedPosition ?? { top: 0 },
  routes: [
    {
      path: '/welcome',
      name: 'welcome',
      component: () => import('@/views/WelcomeView.vue'),
      meta: { title: '浙财政策 · 智能政策问答' },
    },
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
      meta: { title: '登录' },
    },
    {
      path: '/',
      component: MainLayout,
      redirect: landingRoute,
      children: [
        {
          path: 'chat',
          name: 'chat',
          component: () => import('@/views/ChatView.vue'),
          meta: { title: '问答', requiresAuth: true },
        },
        {
          path: 'versions',
          name: 'versions',
          component: () => import('@/views/VersionCompareView.vue'),
          meta: { title: '政策库', requiresAuth: true },
        },
        {
          path: 'processes',
          name: 'processes',
          component: () => import('@/views/ProcessView.vue'),
          meta: { title: '办事清单', requiresAuth: true },
        },
        {
          path: 'tasks',
          name: 'tasks',
          component: () => import('@/views/TasksView.vue'),
          meta: { title: '我的事项', requiresAuth: true },
        },
        {
          path: 'notices',
          name: 'notices',
          component: () => import('@/views/NoticeView.vue'),
          meta: { title: '通知', requiresAuth: true },
        },
        {
          path: 'admin',
          name: 'admin',
          component: () => import('@/views/AdminView.vue'),
          meta: { title: '管理', requiresAuth: true, adminOnly: true },
        },
      ],
    },
    {
      path: '/:pathMatch(.*)*',
      redirect: landingRoute,
    },
  ],
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()

  // 已有 Token 时静默校验，仅鉴权失败清理登录态；网络或服务异常保留登录态。
  if (auth.token && !auth.user) {
    try {
      await auth.fetchCurrentUser()
    } catch (error) {
      if (
        error instanceof ApiRequestError &&
        (error.status === 401 || error.status === 403)
      ) {
        auth.logout()
      }
    }
  }

  if (to.name === 'login' && auth.isAuthenticated && !auth.loggingOut) {
    return { name: 'chat' }
  }

  if (to.meta.requiresAuth && !auth.isAuthenticated) {
    return {
      name: 'login',
      query: { redirect: to.fullPath },
    }
  }

  if (to.meta.adminOnly && !auth.isAdmin) {
    ElMessage.warning({
      message: '仅管理员可访问管理页面，已返回问答',
      grouping: true,
    })
    return { name: 'chat' }
  }

  return true
})

router.afterEach((to) => {
  if (!to.meta.title) {
    document.title = '浙财政策'
    return
  }
  // 展示页标题已包含品牌名，避免重复拼接。
  document.title = to.meta.title.includes('浙财政策')
    ? to.meta.title
    : `${to.meta.title} · 浙财政策`
})

export default router
