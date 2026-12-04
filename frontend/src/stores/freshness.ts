import { defineStore } from 'pinia'
import { ref } from 'vue'

/**
 * 前台数据版本号：管理端写操作成功后递增，业务页在重新激活时按版本静默刷新。
 * 仅保存在内存中，刷新浏览器后归零（页面本就会重新拉取最新数据）。
 */
export const useFreshnessStore = defineStore('freshness', () => {
  const policiesVersion = ref(0)
  const noticesVersion = ref(0)
  const processesVersion = ref(0)

  function bumpPolicies(): void {
    policiesVersion.value += 1
  }

  function bumpNotices(): void {
    noticesVersion.value += 1
  }

  function bumpProcesses(): void {
    processesVersion.value += 1
  }

  return {
    policiesVersion,
    noticesVersion,
    processesVersion,
    bumpPolicies,
    bumpNotices,
    bumpProcesses,
  }
})
