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
  const assistanceRulesVersion = ref(0)
  const tasksVersion = ref(0)

  function bumpPolicies(): void {
    policiesVersion.value += 1
  }

  function bumpNotices(): void {
    noticesVersion.value += 1
  }

  function bumpProcesses(): void {
    processesVersion.value += 1
  }

  function bumpAssistanceRules(): void {
    assistanceRulesVersion.value += 1
  }

  function bumpTasks(): void {
    tasksVersion.value += 1
  }

  function reset(): void {
    policiesVersion.value = 0
    noticesVersion.value = 0
    processesVersion.value = 0
    assistanceRulesVersion.value = 0
    tasksVersion.value = 0
  }

  return {
    policiesVersion,
    noticesVersion,
    processesVersion,
    assistanceRulesVersion,
    tasksVersion,
    bumpPolicies,
    bumpNotices,
    bumpProcesses,
    bumpAssistanceRules,
    bumpTasks,
    reset,
  }
})
