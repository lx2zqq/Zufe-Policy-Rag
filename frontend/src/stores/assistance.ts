import { ref } from 'vue'
import { defineStore } from 'pinia'

export interface PendingDrawerRestore {
  fromRoute: 'chat' | 'processes' | 'tasks'
  ruleKey: string
  qaRecordId: number | null
  initialInputs: Record<string, unknown> | null
  updateTaskId?: number | null
}

const DRAFTS_STORAGE_KEY = 'zufe_policy_assistance_drafts_v1'
const RESTORE_STORAGE_KEY = 'zufe_policy_assistance_restore_v1'

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function readStoredDrafts(): Record<string, Record<string, unknown>> {
  if (typeof window === 'undefined') {
    return {}
  }
  try {
    const raw = window.sessionStorage.getItem(DRAFTS_STORAGE_KEY)
    if (!raw) {
      return {}
    }
    const parsed: unknown = JSON.parse(raw)
    if (!isPlainRecord(parsed)) {
      return {}
    }
    const result: Record<string, Record<string, unknown>> = {}
    for (const [key, val] of Object.entries(parsed)) {
      if (isPlainRecord(val)) {
        result[key] = { ...val }
      }
    }
    return result
  } catch {
    return {}
  }
}

function persistDrafts(drafts: Record<string, Record<string, unknown>>): void {
  if (typeof window === 'undefined') {
    return
  }
  try {
    if (Object.keys(drafts).length === 0) {
      window.sessionStorage.removeItem(DRAFTS_STORAGE_KEY)
    } else {
      window.sessionStorage.setItem(DRAFTS_STORAGE_KEY, JSON.stringify(drafts))
    }
  } catch {
    // 忽略无痕模式或存储配额异常，内存态仍可正常使用。
  }
}

function readStoredRestore(): PendingDrawerRestore | null {
  if (typeof window === 'undefined') {
    return null
  }
  try {
    const raw = window.sessionStorage.getItem(RESTORE_STORAGE_KEY)
    if (!raw) {
      return null
    }
    const parsed: unknown = JSON.parse(raw)
    if (!isPlainRecord(parsed)) {
      return null
    }
    const fromRoute = parsed.fromRoute
    const ruleKey = parsed.ruleKey
    if (
      (fromRoute !== 'chat' && fromRoute !== 'processes' && fromRoute !== 'tasks') ||
      typeof ruleKey !== 'string' ||
      !ruleKey
    ) {
      return null
    }
    return {
      fromRoute,
      ruleKey,
      qaRecordId: typeof parsed.qaRecordId === 'number' ? parsed.qaRecordId : null,
      initialInputs: isPlainRecord(parsed.initialInputs)
        ? { ...parsed.initialInputs }
        : null,
      updateTaskId:
        typeof parsed.updateTaskId === 'number' ? parsed.updateTaskId : null,
    }
  } catch {
    return null
  }
}

function persistRestore(context: PendingDrawerRestore | null): void {
  if (typeof window === 'undefined') {
    return
  }
  try {
    if (!context) {
      window.sessionStorage.removeItem(RESTORE_STORAGE_KEY)
    } else {
      window.sessionStorage.setItem(RESTORE_STORAGE_KEY, JSON.stringify(context))
    }
  } catch {
    // 忽略存储写入异常。
  }
}

export const useAssistanceStore = defineStore('assistance', () => {
  const drafts = ref<Record<string, Record<string, unknown>>>(readStoredDrafts())
  const pendingRestore = ref<PendingDrawerRestore | null>(readStoredRestore())

  function getDraft(ruleKey: string): Record<string, unknown> | null {
    const stored = drafts.value[ruleKey]
    return stored ? { ...stored } : null
  }

  function saveDraft(ruleKey: string, values: Record<string, unknown>): void {
    if (!ruleKey) {
      return
    }
    drafts.value[ruleKey] = { ...values }
    persistDrafts(drafts.value)
  }

  function clearDraft(ruleKey: string): void {
    if (!ruleKey || !(ruleKey in drafts.value)) {
      return
    }
    delete drafts.value[ruleKey]
    persistDrafts(drafts.value)
  }

  function markPendingRestore(context: PendingDrawerRestore): void {
    pendingRestore.value = {
      fromRoute: context.fromRoute,
      ruleKey: context.ruleKey,
      qaRecordId: context.qaRecordId,
      initialInputs: context.initialInputs ? { ...context.initialInputs } : null,
      updateTaskId: context.updateTaskId ?? null,
    }
    persistRestore(pendingRestore.value)
  }

  function consumePendingRestore(
    fromRoute: PendingDrawerRestore['fromRoute'],
  ): PendingDrawerRestore | null {
    if (pendingRestore.value?.fromRoute !== fromRoute) {
      return null
    }
    const matched = pendingRestore.value
    pendingRestore.value = null
    persistRestore(null)
    return matched
  }

  function clearPendingRestore(): void {
    pendingRestore.value = null
    persistRestore(null)
  }

  function reset(): void {
    drafts.value = {}
    pendingRestore.value = null
    persistDrafts(drafts.value)
    persistRestore(null)
  }

  return {
    drafts,
    pendingRestore,
    getDraft,
    saveDraft,
    clearDraft,
    markPendingRestore,
    consumePendingRestore,
    clearPendingRestore,
    reset,
  }
})
