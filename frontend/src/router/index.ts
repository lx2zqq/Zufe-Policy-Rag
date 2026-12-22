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
  // 浏览器前进/后退时恢复原滚动位置；同路径仅 query 变化（如管理端切换 Tab）保持当前位置。
  scrollBehavior: (to, from, savedPosition) => {
    if (savedPosition) {
      return savedPosition
    }
    if (to.path === from.path) {
      return false
    }
    return { top: 0 }
  },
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
          // 兼容旧链接与管理概览跳转使用的 /policies 路径，保留筛选查询参数。
          path: 'policies',
          redirect: (to) => ({ name: 'versions', query: to.query }),
        },
        {
          path: 'notices',
          name: 'notices',
          component: () => import('@/views/NoticeView.vue'),
          meta: { title: '通知', requiresAuth: true },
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
          path: 'admin',
          name: 'admin',
          component: () => import('@/views/AdminView.vue'),
          meta: { title: '管理中心', requiresAuth: true, adminOnly: true },
        },
      ],
    },
    {
      path: '/:pathMatch(.*)*',
      redirect: landingRoute,
    },
  ],
})

function safeRedirectTarget(raw: unknown): string | null {
  const value = Array.isArray(raw) ? raw[0] : raw
  if (typeof value === 'string' && value.startsWith('/') && !value.startsWith('//')) {
    return value
  }
  return null
}

function isAuthRejectedError(error: unknown): boolean {
  return (
    error instanceof ApiRequestError &&
    (error.status === 401 || error.status === 403)
  )
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, ms)
  })
}

router.beforeEach(async (to) => {
  const auth = useAuthStore()

  // 已有 Token 时校验用户；瞬时网络/5xx 异常自动重试一次，不误清理登录态。
  if (auth.token && !auth.user) {
    try {
      await auth.fetchCurrentUser()
    } catch (error) {
      if (isAuthRejectedError(error)) {
        auth.logout()
      } else {
        await delay(500)
        try {
          await auth.fetchCurrentUser()
        } catch (retryError) {
          if (isAuthRejectedError(retryError)) {
            auth.logout()
          }
        }
      }
    }
  }

  if (to.name === 'login' && auth.isAuthenticated && !auth.loggingOut) {
    const redirectTarget = safeRedirectTarget(to.query.redirect)
    return redirectTarget ?? { name: 'chat' }
  }

  if (to.meta.requiresAuth && !auth.isAuthenticated) {
    return {
      name: 'login',
      query: { redirect: to.fullPath },
    }
  }

  if (to.meta.adminOnly) {
    // 仅在明确拿到用户信息且非管理员时踢回问答页；网络异常导致 user 为空时留在原页由页面重试。
    if (auth.user && !auth.isAdmin) {
      ElMessage.warning({
        message: '仅管理员可访问管理页面，已返回问答',
        grouping: true,
      })
      return { name: 'chat' }
    }
    if (!auth.user) {
      ElMessage.warning({
        message: '暂时无法验证管理员身份，请稍后重试',
        grouping: true,
      })
    }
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
