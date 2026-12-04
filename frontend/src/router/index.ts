import { createRouter, createWebHistory } from 'vue-router'

import MainLayout from '@/layouts/MainLayout.vue'
import { useAuthStore } from '@/stores/auth'

declare module 'vue-router' {
  interface RouteMeta {
    title?: string
    requiresAuth?: boolean
    adminOnly?: boolean
  }
}

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  // 浏览器前进/后退时恢复原滚动位置，直接进入新页面时回到顶部。
  scrollBehavior: (_to, _from, savedPosition) => savedPosition ?? { top: 0 },
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
      meta: { title: '登录' },
    },
    {
      path: '/',
      component: MainLayout,
      redirect: '/chat',
      children: [
        {
          path: 'chat',
          name: 'chat',
          component: () => import('@/views/ChatView.vue'),
          meta: { title: '问答' },
        },
        {
          path: 'versions',
          name: 'versions',
          component: () => import('@/views/VersionCompareView.vue'),
          meta: { title: '政策库' },
        },
        {
          path: 'processes',
          name: 'processes',
          component: () => import('@/views/ProcessView.vue'),
          meta: { title: '办事清单' },
        },
        {
          path: 'notices',
          name: 'notices',
          component: () => import('@/views/NoticeView.vue'),
          meta: { title: '通知' },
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
      redirect: '/chat',
    },
  ],
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()

  // 已有 Token 时静默校验，失效只清理登录态，公开页面继续访问。
  if (auth.token && !auth.user) {
    try {
      await auth.fetchCurrentUser()
    } catch {
      auth.logout()
    }
  }

  if (to.name === 'login' && auth.isAuthenticated) {
    return { name: 'chat' }
  }

  if (to.meta.requiresAuth && !auth.isAuthenticated) {
    return {
      name: 'login',
      query: { redirect: to.fullPath },
    }
  }

  if (to.meta.adminOnly && !auth.isAdmin) {
    return { name: 'chat' }
  }

  return true
})

router.afterEach((to) => {
  const title = to.meta.title ? `${to.meta.title} · 浙财政策` : '浙财政策'
  document.title = title
})

export default router
