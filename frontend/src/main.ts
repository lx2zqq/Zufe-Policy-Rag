import {
  ElAlert,
  ElButton,
  ElDialog,
  ElDrawer,
  ElDropdown,
  ElDropdownItem,
  ElDropdownMenu,
  ElInput,
  ElOption,
  ElPopover,
  ElSelect,
  ElTooltip,
} from 'element-plus'
import 'element-plus/dist/index.css'
import { createPinia } from 'pinia'
import { createApp } from 'vue'

import App from './App.vue'
import router from './router'
import { useAuthStore } from './stores/auth'
import './styles/index.css'

const app = createApp(App)
const pinia = createPinia()

app.use(pinia)
app.use(router)
// 按需注册当前页面使用的 Element Plus 组件，避免整库进入首屏包。
app.use(ElAlert)
app.use(ElButton)
app.use(ElDialog)
app.use(ElDrawer)
app.use(ElDropdown)
app.use(ElDropdownItem)
app.use(ElDropdownMenu)
app.use(ElInput)
app.use(ElOption)
app.use(ElPopover)
app.use(ElSelect)
app.use(ElTooltip)

// JWT 失效时由 axios/SSE 广播事件：统一清理登录态，仅受保护页面跳转登录。
window.addEventListener('auth:unauthorized', () => {
  const auth = useAuthStore(pinia)
  auth.logout()
  const current = router.currentRoute.value
  if (current.meta.requiresAuth && current.name !== 'login') {
    void router.push({
      name: 'login',
      query: { redirect: current.fullPath },
    })
  }
})

app.mount('#app')
