import { onBeforeUnmount, watch } from 'vue'
import type { WatchSource } from 'vue'

/**
 * 在长耗时请求或异步写队列进行中阻止误刷新/关标签页。
 */
export function useBeforeUnloadGuard(active: WatchSource<boolean>): void {
  const handleBeforeUnload = (event: BeforeUnloadEvent): void => {
    event.preventDefault()
    event.returnValue = ''
  }

  let attached = false

  function sync(shouldAttach: boolean): void {
    if (typeof window === 'undefined') {
      return
    }
    if (shouldAttach && !attached) {
      window.addEventListener('beforeunload', handleBeforeUnload)
      attached = true
    } else if (!shouldAttach && attached) {
      window.removeEventListener('beforeunload', handleBeforeUnload)
      attached = false
    }
  }

  watch(active, (isActive) => sync(Boolean(isActive)), { immediate: true })

  onBeforeUnmount(() => {
    sync(false)
  })
}
