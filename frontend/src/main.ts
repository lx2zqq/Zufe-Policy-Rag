import {
  ElAlert,
  ElButton,
  ElCheckbox,
  ElConfigProvider,
  ElDialog,
  ElDrawer,
  ElDropdown,
  ElDropdownItem,
  ElDropdownMenu,
  ElImage,
  ElInput,
  ElMessage,
  ElOption,
  ElPopover,
  ElSelect,
  ElSwitch,
  ElTooltip,
} from 'element-plus'
import 'element-plus/dist/index.css'
import { createPinia } from 'pinia'
import { createApp } from 'vue'

import App from './App.vue'
import router from './router'
import { useAuthStore } from './stores/auth'
import { useChatStore } from './stores/chat'
import './styles/index.css'

const app = createApp(App)
const pinia = createPinia()

app.use(pinia)
app.use(router)
// 按需注册当前页面使用的 Element Plus 组件，避免整库进入首屏包。
app.use(ElAlert)
app.use(ElButton)
app.use(ElCheckbox)
app.use(ElConfigProvider)
app.use(ElDialog)
app.use(ElDrawer)
app.use(ElDropdown)
app.use(ElDropdownItem)
app.use(ElDropdownMenu)
app.use(ElImage)
app.use(ElInput)
app.use(ElOption)
app.use(ElPopover)
app.use(ElSelect)
app.use(ElSwitch)
app.use(ElTooltip)

// JWT 失效时由 axios/SSE 广播事件：并发 401 只处理一次，统一清理登录态与对话状态。
let unauthorizedHandling = false
window.addEventListener('auth:unauthorized', () => {
  const auth = useAuthStore(pinia)
  if (!auth.isAuthenticated || unauthorizedHandling) {
    return
  }
  unauthorizedHandling = true
  auth.setLoggingOut(true)
  void (async () => {
    try {
      useChatStore(pinia).reset()
      const current = router.currentRoute.value
      if (current.meta.requiresAuth && current.name !== 'login') {
        await router.replace({
          name: 'login',
          query: { redirect: current.fullPath },
        })
        ElMessage.warning('登录已过期，请重新登录')
      } else {
        ElMessage.warning('登录已过期，已切换为访客模式')
      }
    } finally {
      auth.logout()
      auth.setLoggingOut(false)
      unauthorizedHandling = false
    }
  })()
})

app.mount('#app')
