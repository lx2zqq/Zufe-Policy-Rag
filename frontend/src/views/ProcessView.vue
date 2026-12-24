<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, nextTick, onActivated, onDeactivated, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import { deleteProcess } from '@/api/admin'
import { listAssistanceScenarios } from '@/api/assistance'
import type { EvaluationDetailResponse, ScenarioCatalogItem } from '@/api/assistance'
import { listProcesses } from '@/api/processes'
import { createTask, listTasks } from '@/api/tasks'
import type { ProcessChecklistItem, ProcessStepsMode } from '@/api/processes'
import AssistanceDrawer from '@/components/assistance/AssistanceDrawer.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import PillTabs from '@/components/common/PillTabs.vue'
import ProcessFormDialog from '@/components/process/ProcessFormDialog.vue'
import { useAssistanceStore } from '@/stores/assistance'
import { useAuthStore } from '@/stores/auth'
import { useFreshnessStore } from '@/stores/freshness'
import { errorMessage, isMissingField } from '@/utils/display'

defineOptions({ name: 'ProcessView' })

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const assistance = useAssistanceStore()
const freshness = useFreshnessStore()
// 记录最近一次同步办事清单的版本，激活时据此判断是否需要静默刷新。
const seenProcessesVersion = ref(freshness.processesVersion)
const seenAssistanceVersion = ref(freshness.assistanceRulesVersion)
const seenTasksVersion = ref(freshness.tasksVersion)

const processes = ref<ProcessChecklistItem[]>([])
const scenarios = ref<ScenarioCatalogItem[]>([])
const drawerVisible = ref(false)
const activeRuleKey = ref<string | null>(null)
// 打开核对抽屉时携带的原地升级目标，仅限尚未关联核对报告的直接导入事项。
const assistanceUpdateTaskId = ref<number | null>(null)
const importingTask = ref(false)
const loading = ref(true)
const loadError = ref('')
const activeCategory = ref('全部')
const activeId = ref<number | null>(null)
const detailRef = ref<HTMLElement | null>(null)
const processDialogVisible = ref(false)
const editingProcess = ref<ProcessChecklistItem | null>(null)
const deletingProcess = ref(false)
// 递增请求序号：静默刷新与用户切换并发时，只接受最后一次请求的响应。
let loadRequestSeq = 0
let tasksRequestSeq = 0
let viewActive = true
let tasksLoaded = false

const STEP_PREFIX_RE = /^【([^】]+)】\s*([\s\S]*)$/
// 时间/阶段节点前缀，如“第六学期第一轮选课前”“正常授予审核流程”。
const STAGE_LABEL_RE =
  /(?:第\s*[0-9一二三四五六七八九十百零〇]+\s*(?:学期|学年)|(?:选课|申请|报名|审核|办理|报到|毕业)(?:前|后)|(?:流程|阶段)\s*$)/

function isStageLabel(label: string): boolean {
  return STAGE_LABEL_RE.test(label)
}

function readStepsMode(value: unknown): ProcessStepsMode | null {
  return value === 'ordered' || value === 'category' ? value : null
}

interface ParsedProcessStep {
  label: string | null
  text: string
}

interface ProcessTaskLink {
  // 「已在我的事项 · 去查看」定位的事项：优先核对生成/升级后的事项，其次直接导入事项。
  taskId: number
  // 仅当该清单尚无核对生成事项时，记录直接导入事项 id 作为原地升级目标。
  upgradeTaskId: number | null
}

// 办事清单 id -> 关联的个人事项信息（直接导入与核对生成/升级后的事项都参与防重映射）。
const linkedTaskMap = ref<Record<number, ProcessTaskLink>>({})

const categories = computed(() => {
  const values = Array.from(
    new Set(
      processes.value
        .map((item) => item.category)
        .filter((category): category is string => Boolean(category)),
    ),
  )
  return ['全部', ...values]
})

const categoryOptions = computed(() =>
  categories.value.map((category) => ({
    value: category,
    label: category,
    count: categoryCount(category),
  })),
)

const filteredProcesses = computed(() => {
  if (activeCategory.value === '全部') {
    return processes.value
  }
  return processes.value.filter((item) => item.category === activeCategory.value)
})

const activeProcess = computed(
  () => processes.value.find((item) => item.id === activeId.value) ?? null,
)

const activeLinkedTask = computed<ProcessTaskLink | null>(() => {
  const process = activeProcess.value
  if (!process) {
    return null
  }
  return linkedTaskMap.value[process.id] ?? null
})

const activeProcessTaskId = computed<number | null>(
  () => activeLinkedTask.value?.taskId ?? null,
)

// 已关联核对报告的事项不作为升级目标，避免从办事清单再次核对时覆盖已有核对进度。
const activeDirectTaskId = computed<number | null>(
  () => activeLinkedTask.value?.upgradeTaskId ?? null,
)

const importButtonLabel = computed(() => {
  if (importingTask.value) {
    return '导入中…'
  }
  if (activeProcessTaskId.value !== null) {
    return '已在我的事项 · 去查看'
  }
  return matchedScenario.value ? '直接导入通用清单' : '导入我的事项'
})

const importButtonClass = computed(() => {
  if (activeProcessTaskId.value !== null) {
    return 'is-imported'
  }
  return matchedScenario.value ? 'is-secondary' : 'is-primary'
})

const parsedSteps = computed<ParsedProcessStep[]>(() => {
  const steps = activeProcess.value?.steps.steps ?? []
  return steps.map((step) => {
    const trimmed = step.trim()
    const matched = STEP_PREFIX_RE.exec(trimmed)
    if (!matched) {
      return { label: null, text: trimmed }
    }
    return {
      label: matched[1].trim(),
      text: matched[2].trim() || trimmed,
    }
  })
})

// 优先使用后端显式 steps_mode；缺省时按前缀语义兼容推断：
// 多数条目带前缀且以时间/阶段节点为主时按顺序步骤展示，其余按并行类别说明。
const stepDisplayMode = computed<ProcessStepsMode>(() => {
  const explicit = readStepsMode(activeProcess.value?.steps.steps_mode)
  if (explicit) {
    return explicit
  }
  const steps = parsedSteps.value
  if (!steps.length) {
    return 'ordered'
  }
  const prefixed = steps.filter((step) => step.label !== null)
  if (!prefixed.length) {
    return 'ordered'
  }
  if (steps.length === 1) {
    // 单条阶段标签仍按有序步骤展示；单条对象/类别说明走类别卡片。
    return isStageLabel(prefixed[0].label ?? '') ? 'ordered' : 'category'
  }
  if (prefixed.length >= 2 && prefixed.length / steps.length >= 0.5) {
    const stageCount = prefixed.filter((step) => isStageLabel(step.label ?? '')).length
    return stageCount * 2 < prefixed.length ? 'category' : 'ordered'
  }
  return 'ordered'
})

const stepsUseCategories = computed(() => stepDisplayMode.value === 'category')

const stepSectionTitle = computed(() => {
  if (stepDisplayMode.value !== 'category') {
    return '办理步骤'
  }
  return parsedSteps.value.length === 1 ? '办理说明' : '办理说明（按类别）'
})

const factItems = computed(() => {
  const item = activeProcess.value
  if (!item) {
    return []
  }
  return [
    { label: '申请材料', value: item.steps.materials.trim(), icon: 'materials' },
    { label: '办理地点', value: item.steps.location.trim(), icon: 'location' },
    { label: '办理时限', value: item.steps.deadline.trim(), icon: 'deadline' },
    { label: '依据条款', value: item.steps.basis_clauses.trim(), icon: 'basis' },
  ]
})

const categoryPalette = ['#1e3a5f', '#b23a2b', '#2f7d5b', '#9a6a3a']

function categoryColor(category?: string | null): string {
  const key = category ?? '未分类'
  let hash = 0
  for (const char of key) {
    hash = (hash * 31 + char.charCodeAt(0)) >>> 0
  }
  return categoryPalette[hash % categoryPalette.length]
}

const missingFactCount = computed(
  () => factItems.value.filter((fact) => isMissingField(fact.value)).length,
)

const stepsMissing = computed(() => {
  const item = activeProcess.value
  if (!item) {
    return true
  }
  return (
    item.steps.steps.length === 0 ||
    item.steps.steps.some((step) => isMissingField(step))
  )
})

const stepsAllMissing = computed(() => {
  const item = activeProcess.value
  if (!item) {
    return true
  }
  return (
    item.steps.steps.length === 0 ||
    item.steps.steps.every((step) => isMissingField(step))
  )
})

function readQueryString(raw: unknown): string {
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' ? value.trim() : ''
}

function routeProcessId(): number | null {
  const text = readQueryString(route.query.id)
  if (!text) {
    return null
  }
  const parsed = Number(text)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
}

function syncRouteQuery(): void {
  if (route.name !== 'processes') {
    return
  }
  const nextCategory = activeCategory.value !== '全部' ? activeCategory.value : undefined
  const nextId = activeId.value ? String(activeId.value) : undefined
  const currentCategory = readQueryString(route.query.category) || undefined
  const currentId = readQueryString(route.query.id) || undefined
  if (currentCategory === nextCategory && currentId === nextId) {
    return
  }
  const nextQuery = { ...route.query }
  if (nextCategory) {
    nextQuery.category = nextCategory
  } else {
    delete nextQuery.category
  }
  if (nextId) {
    nextQuery.id = nextId
  } else {
    delete nextQuery.id
  }
  void router.replace({ path: route.path, query: nextQuery })
}

function applyRouteSelectionFromLoaded(): void {
  const targetCategory = readQueryString(route.query.category)
  const targetId = routeProcessId()
  if (
    targetCategory &&
    processes.value.some((item) => item.category === targetCategory)
  ) {
    activeCategory.value = targetCategory
  } else {
    activeCategory.value = '全部'
  }
  if (targetId !== null && processes.value.some((item) => item.id === targetId)) {
    const matched = processes.value.find((item) => item.id === targetId)
    if (
      matched &&
      activeCategory.value !== '全部' &&
      matched.category !== activeCategory.value
    ) {
      activeCategory.value = matched.category ?? '全部'
    }
    activeId.value = targetId
  } else {
    activeId.value = filteredProcesses.value[0]?.id ?? null
  }
  syncRouteQuery()
}

onMounted(() => {
  void loadProcesses()
  void loadScenarios()
  if (auth.isAuthenticated && !auth.isAdmin) {
    void loadImportedTasks()
  }
})

onDeactivated(() => {
  viewActive = false
})

onActivated(() => {
  if (route.name === 'processes') {
    if (Object.keys(route.query).length === 0) {
      if (activeCategory.value !== '全部' || activeId.value !== null) {
        syncRouteQuery()
      }
    } else if (processes.value.length) {
      const targetCategory = readQueryString(route.query.category) || '全部'
      const targetId = routeProcessId()
      if (targetCategory !== activeCategory.value || targetId !== activeId.value) {
        applyRouteSelectionFromLoaded()
      }
    }
    const pending = assistance.consumePendingRestore('processes')
    if (pending && auth.isAuthenticated && !auth.isAdmin) {
      activeRuleKey.value = pending.ruleKey
      assistanceUpdateTaskId.value = pending.updateTaskId ?? null
      drawerVisible.value = true
    }
  }
  // 缓存页重新激活时，管理端有改动则静默刷新并保留当前分类与选中事项。
  if (seenProcessesVersion.value !== freshness.processesVersion) {
    seenProcessesVersion.value = freshness.processesVersion
    void loadProcesses({ silent: true, preserveSelection: true })
  }
  if (seenAssistanceVersion.value !== freshness.assistanceRulesVersion) {
    seenAssistanceVersion.value = freshness.assistanceRulesVersion
    void loadScenarios()
  }
  if (
    auth.isAuthenticated &&
    !auth.isAdmin &&
    (!tasksLoaded || seenTasksVersion.value !== freshness.tasksVersion)
  ) {
    seenTasksVersion.value = freshness.tasksVersion
    void loadImportedTasks()
  }
  viewActive = true
})

watch(
  () => [route.query.category, route.query.id],
  () => {
    if (!viewActive || route.name !== 'processes' || !processes.value.length) {
      return
    }
    const targetCategory = readQueryString(route.query.category) || '全部'
    const targetId = routeProcessId()
    if (targetCategory === activeCategory.value && targetId === activeId.value) {
      return
    }
    applyRouteSelectionFromLoaded()
  },
)

watch(
  () => auth.user?.student_type,
  (next, previous) => {
    if (!next || next === previous) {
      return
    }
    // 个人资料切换学生类别后，立即按新身份拉取裁剪后的清单并保留当前选中事项。
    seenProcessesVersion.value = freshness.processesVersion
    void loadProcesses({ silent: true, preserveSelection: true })
  },
)

async function loadScenarios(): Promise<void> {
  try {
    scenarios.value = await listAssistanceScenarios()
  } catch {
    // 场景目录辅助入口加载失败时静默降级，不干扰办事清单浏览。
  }
}

async function loadImportedTasks(): Promise<void> {
  if (!auth.isAuthenticated || auth.loggingOut || auth.isAdmin) {
    linkedTaskMap.value = {}
    tasksLoaded = false
    return
  }
  // 先标记已加载，避免 onMounted 与首次 onActivated 连续触发两次静默请求。
  tasksLoaded = true
  const requestId = ++tasksRequestSeq
  try {
    const items = await listTasks()
    if (requestId !== tasksRequestSeq) {
      return
    }
    // listTasks 已按更新时间倒序返回：同一清单内先遇到的就是最近更新的事项。
    const grouped: Record<
      number,
      { evalTaskId: number | null; directTaskId: number | null }
    > = {}
    for (const task of items) {
      const processId = task.source_process_id
      if (processId === null) {
        continue
      }
      const entry = grouped[processId] ?? { evalTaskId: null, directTaskId: null }
      if (task.source_evaluation_id === null) {
        if (entry.directTaskId === null) {
          entry.directTaskId = task.id
        }
      } else if (entry.evalTaskId === null) {
        entry.evalTaskId = task.id
      }
      grouped[processId] = entry
    }
    const mapping: Record<number, ProcessTaskLink> = {}
    for (const [processId, entry] of Object.entries(grouped)) {
      const taskId = entry.evalTaskId ?? entry.directTaskId
      if (taskId === null) {
        continue
      }
      mapping[Number(processId)] = {
        // 直接导入事项升级或由核对生成后仍保持关联，按钮不再退回「直接导入通用清单」。
        taskId,
        // 已存在核对生成事项时不再把直接导入事项作为升级目标，避免误覆盖核对进度。
        upgradeTaskId: entry.evalTaskId === null ? taskId : null,
      }
    }
    linkedTaskMap.value = mapping
  } catch {
    if (requestId === tasksRequestSeq) {
      // 失败时允许下次页面激活时重试。
      tasksLoaded = false
    }
  }
}

async function loadProcesses(
  options: { silent?: boolean; preserveSelection?: boolean } = {},
): Promise<void> {
  const requestId = ++loadRequestSeq
  const previousId = activeId.value
  if (!options.silent) {
    loading.value = true
    loadError.value = ''
  }
  try {
    const items = await listProcesses()
    if (requestId !== loadRequestSeq) {
      return
    }
    processes.value = items
    if (options.preserveSelection) {
      // 原分类可能已被删除，回退到“全部”再挑选选中项。
      if (
        activeCategory.value !== '全部' &&
        !processes.value.some((item) => item.category === activeCategory.value)
      ) {
        activeCategory.value = '全部'
      }
      const kept = filteredProcesses.value.some((item) => item.id === previousId)
      if (!kept) {
        activeId.value = filteredProcesses.value[0]?.id ?? null
        syncRouteQuery()
      }
    } else {
      applyRouteSelectionFromLoaded()
    }
  } catch (error) {
    if (requestId !== loadRequestSeq) {
      return
    }
    if (!options.silent) {
      loadError.value = errorMessage(error, '办事清单加载失败')
    }
  } finally {
    // 最新一次请求负责收尾，避免静默请求覆盖掉未完成请求的 loading 状态。
    if (requestId === loadRequestSeq) {
      loading.value = false
    }
  }
}

function selectCategory(category: string): void {
  activeCategory.value = category
  const first = filteredProcesses.value[0]
  activeId.value = first?.id ?? null
  syncRouteQuery()
}

function selectProcess(item: ProcessChecklistItem): void {
  activeId.value = item.id
  syncRouteQuery()
  if (window.matchMedia('(max-width: 860px)').matches) {
    void nextTick(() => {
      detailRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
  }
}

function categoryCount(category: string): number {
  if (category === '全部') {
    return processes.value.length
  }
  return processes.value.filter((item) => item.category === category).length
}

function askAboutProcess(): void {
  const process = activeProcess.value
  if (!process) {
    return
  }
  void router.push({
    path: '/chat',
    query: {
      draft: `关于「${process.process_name}」，`,
    },
  })
}

function openCreateProcess(): void {
  editingProcess.value = null
  processDialogVisible.value = true
}

function openEditProcess(): void {
  if (!activeProcess.value) {
    return
  }
  editingProcess.value = activeProcess.value
  processDialogVisible.value = true
}

async function handleProcessSaved(
  item: ProcessChecklistItem,
  _mode: 'create' | 'edit',
): Promise<void> {
  editingProcess.value = null
  freshness.bumpProcesses()
  freshness.bumpAssistanceRules()
  seenProcessesVersion.value = freshness.processesVersion
  seenAssistanceVersion.value = freshness.assistanceRulesVersion
  if (activeCategory.value !== '全部' && item.category !== activeCategory.value) {
    activeCategory.value = '全部'
  }
  activeId.value = item.id
  await loadProcesses({ silent: true, preserveSelection: true })
  if (processes.value.some((process) => process.id === item.id)) {
    activeId.value = item.id
  }
  syncRouteQuery()
  void loadScenarios()
}

async function removeActiveProcess(): Promise<void> {
  const process = activeProcess.value
  if (!process || deletingProcess.value) {
    return
  }
  try {
    await ElMessageBox.confirm(
      `删除办事清单「${process.process_name}」后不可恢复，相关来源关联也会一并移除。`,
      '删除办事清单',
      {
        confirmButtonText: '确认删除',
        cancelButtonText: '取消',
        type: 'warning',
        confirmButtonClass: 'el-button--danger',
      },
    )
  } catch {
    return
  }
  deletingProcess.value = true
  try {
    await deleteProcess(process.id)
    ElMessage.success('办事清单已删除')
    freshness.bumpProcesses()
    freshness.bumpAssistanceRules()
    seenProcessesVersion.value = freshness.processesVersion
    seenAssistanceVersion.value = freshness.assistanceRulesVersion
    activeId.value = null
    await loadProcesses({ silent: true, preserveSelection: true })
    void loadScenarios()
  } catch (error) {
    ElMessage.error(errorMessage(error, '办事清单删除失败'))
  } finally {
    deletingProcess.value = false
  }
}

const matchedScenario = computed<ScenarioCatalogItem | null>(() => {
  const process = activeProcess.value
  if (!process || !scenarios.value.length) {
    return null
  }
  return (
    scenarios.value.find((item) => item.process_id === process.id) ??
    scenarios.value.find(
      (item) =>
        item.process_name === process.process_name ||
        item.keywords.some((kw) => process.process_name.includes(kw)),
    ) ??
    null
  )
})

function openAssistanceCheck(): void {
  if (!matchedScenario.value) {
    return
  }
  if (!auth.isAuthenticated) {
    void router.push({
      name: 'login',
      query: { redirect: route.fullPath },
    })
    return
  }
  assistance.clearPendingRestore()
  assistanceUpdateTaskId.value = activeDirectTaskId.value
  activeRuleKey.value = matchedScenario.value.rule_key
  drawerVisible.value = true
}

function handleAssistanceNavigateSource(): void {
  if (!activeRuleKey.value) {
    return
  }
  assistance.markPendingRestore({
    fromRoute: 'processes',
    ruleKey: activeRuleKey.value,
    qaRecordId: null,
    initialInputs: null,
    updateTaskId: assistanceUpdateTaskId.value,
  })
}

function handleAssistanceSaved(detail: EvaluationDetailResponse): void {
  if (detail.is_draft) {
    return
  }
  // 完整报告保存可能已将直接导入事项原地升级，刷新映射避免继续沿用旧升级目标。
  void loadImportedTasks()
}

function handleAssistanceTaskCreated(): void {
  void loadImportedTasks()
}

async function importProcessToTask(): Promise<void> {
  const process = activeProcess.value
  if (!process || importingTask.value) {
    return
  }
  if (!auth.isAuthenticated) {
    void router.push({
      name: 'login',
      query: { redirect: route.fullPath },
    })
    return
  }
  const existingTaskId = activeLinkedTask.value?.taskId ?? null
  if (existingTaskId !== null) {
    void router.push({ path: '/tasks', query: { task: String(existingTaskId) } })
    return
  }
  importingTask.value = true
  try {
    const task = await createTask({ source_process_id: process.id })
    if (typeof task.id === 'number') {
      // 后端可能复用已升级的关联事项，只有仍为直接导入的事项才可继续作为升级目标。
      const isDirect = task.source_evaluation_id === null
      linkedTaskMap.value = {
        ...linkedTaskMap.value,
        [process.id]: {
          taskId: task.id,
          upgradeTaskId: isDirect ? task.id : null,
        },
      }
    }
    freshness.bumpTasks()
    seenTasksVersion.value = freshness.tasksVersion
    ElMessage.success(`「${process.process_name}」已导入我的事项`)
  } catch (error) {
    ElMessage.error(errorMessage(error, '导入个人办理事项失败'))
  } finally {
    importingTask.value = false
  }
}

const missingDocSourceIds = computed(() => {
  const process = activeProcess.value
  if (!process) {
    return []
  }
  const linked = new Set(process.source_docs.map((item) => item.id))
  return process.source_doc_ids.filter((id) => !linked.has(id))
})

const missingNoticeSourceIds = computed(() => {
  const process = activeProcess.value
  if (!process) {
    return []
  }
  const linked = new Set(process.source_notices.map((item) => item.id))
  return process.source_notice_ids.filter((id) => !linked.has(id))
})
</script>

<template>
  <section class="page-shell process-page">
    <div class="filter-bar">
      <PillTabs
        :model-value="activeCategory"
        :options="categoryOptions"
        aria-label="事项分类"
        @change="selectCategory"
      />
      <div class="filter-actions">
        <span class="filter-count">{{ filteredProcesses.length }} 项</span>
        <el-button
          v-if="auth.isAdmin"
          type="primary"
          size="small"
          @click="openCreateProcess"
        >
          新建办事清单
        </el-button>
      </div>
    </div>

    <div v-if="loading" class="loading-panel surface">
      <span v-for="index in 5" :key="index" class="skeleton-line"></span>
    </div>

    <ErrorBanner v-else-if="loadError" class="surface" :message="loadError" />

    <div v-else-if="!processes.length" class="empty surface">
      <div>
        <strong>暂无办事清单</strong>
        <p>完成办事流程解析后会显示在这里</p>
      </div>
    </div>

    <div v-else class="process-layout">
      <aside class="process-list surface">
        <div class="list-head">
          <span>事项</span>
          <span>{{ filteredProcesses.length }}</span>
        </div>

        <div class="list-body">
          <button
            v-for="item in filteredProcesses"
            :key="item.id"
            type="button"
            class="process-item"
            :class="{ active: item.id === activeId }"
            :style="{ '--category-color': categoryColor(item.category) }"
            @click="selectProcess(item)"
          >
            <span class="item-mark" aria-hidden="true">
              <svg viewBox="0 0 20 20">
                <path
                  d="M6 3.5h5.2L14.5 7v9.5H6V3.5Z"
                  fill="none"
                  stroke="currentColor"
                  stroke-linejoin="round"
                  stroke-width="1.3"
                />
                <path
                  d="M11 3.7V7h3.2M8.2 10h4.2M8.2 12.6h4.2"
                  fill="none"
                  stroke="currentColor"
                  stroke-linecap="round"
                  stroke-width="1.2"
                />
              </svg>
            </span>
            <span class="item-main">
              <strong>{{ item.process_name }}</strong>
              <small>{{ item.category ?? '未分类' }}</small>
            </span>
          </button>
        </div>
      </aside>

      <section
        v-if="activeProcess"
        :key="activeProcess.id"
        ref="detailRef"
        class="process-detail surface"
        :style="{ '--category-color': categoryColor(activeProcess.category) }"
      >
        <header class="detail-head">
          <div>
            <span class="detail-category">{{ activeProcess.category ?? '未分类' }}</span>
            <h2>{{ activeProcess.process_name }}</h2>
          </div>
          <div class="detail-head-actions">
            <button
              v-if="matchedScenario && !auth.isAdmin"
              type="button"
              class="check-button"
              @click="openAssistanceCheck"
            >
              按我的情况核对
            </button>
            <button
              v-if="!auth.isAdmin"
              type="button"
              class="ask-button"
              :class="importButtonClass"
              :disabled="importingTask"
              @click="importProcessToTask"
            >
              {{ importButtonLabel }}
            </button>
            <button type="button" class="ask-button" @click="askAboutProcess">
              在问答中咨询
            </button>
            <template v-if="auth.isAdmin">
              <el-button size="small" @click="openEditProcess">编辑</el-button>
              <el-button
                size="small"
                type="danger"
                plain
                :loading="deletingProcess"
                @click="removeActiveProcess"
              >
                删除
              </el-button>
            </template>
            <span
              v-if="auth.isAdmin"
              class="status-tag"
              :class="missingFactCount || stepsMissing ? 'is-pending' : 'is-active'"
            >
              {{ missingFactCount || stepsMissing ? '待核验' : '完整' }}
            </span>
          </div>
        </header>

        <div class="detail-body">
          <section class="step-section">
            <h3>{{ stepSectionTitle }}</h3>

            <p v-if="stepsAllMissing" class="missing-line">未在公开材料中找到</p>

            <div v-else-if="stepsUseCategories" class="category-list">
              <article
                v-for="(item, index) in parsedSteps"
                :key="index"
                class="category-item"
                :style="{ '--step-index': index }"
              >
                <span v-if="item.label" class="category-label">{{ item.label }}</span>
                <p>{{ item.text }}</p>
              </article>
            </div>

            <ol v-else class="step-list">
              <li
                v-for="(item, index) in parsedSteps"
                :key="index"
                :style="{ '--step-index': index }"
              >
                <span class="step-number">{{ index + 1 }}</span>
                <p>
                  <span v-if="item.label" class="step-stage">{{ item.label }}</span>{{ item.text }}
                </p>
              </li>
            </ol>
          </section>

          <div class="fact-grid">
            <article
              v-for="(fact, index) in factItems"
              :key="fact.label"
              class="fact-card"
              :class="{ 'is-missing': isMissingField(fact.value) }"
              :style="{ '--fact-index': index }"
            >
              <span class="fact-label">
                <span class="fact-icon" aria-hidden="true">
                  <svg v-if="fact.icon === 'materials'" viewBox="0 0 20 20">
                    <path
                      d="M6 3.5h5.2L14.5 7v9.5H6V3.5Z"
                      fill="none"
                      stroke="currentColor"
                      stroke-linejoin="round"
                      stroke-width="1.3"
                    />
                    <path
                      d="M11 3.7V7h3.2M8.2 10h4.2M8.2 12.6h4.2"
                      fill="none"
                      stroke="currentColor"
                      stroke-linecap="round"
                      stroke-width="1.2"
                    />
                  </svg>
                  <svg v-else-if="fact.icon === 'location'" viewBox="0 0 20 20">
                    <path
                      d="M10 16.5s4.2-4.2 4.2-7.3a4.2 4.2 0 1 0-8.4 0C5.8 12.3 10 16.5 10 16.5Z"
                      fill="none"
                      stroke="currentColor"
                      stroke-linejoin="round"
                      stroke-width="1.3"
                    />
                    <circle cx="10" cy="9" r="1.4" fill="none" stroke="currentColor" stroke-width="1.2" />
                  </svg>
                  <svg v-else-if="fact.icon === 'deadline'" viewBox="0 0 20 20">
                    <circle cx="10" cy="10" r="6.2" fill="none" stroke="currentColor" stroke-width="1.3" />
                    <path
                      d="M10 6.6V10l2.4 1.4"
                      fill="none"
                      stroke="currentColor"
                      stroke-linecap="round"
                      stroke-width="1.3"
                    />
                  </svg>
                  <svg v-else viewBox="0 0 20 20">
                    <path
                      d="M4.2 5.4c1.9-.9 3.9-.9 5.8 0 1.9-.9 3.9-.9 5.8 0v9.2c-1.9-.9-3.9-.9-5.8 0-1.9-.9-3.9-.9-5.8 0V5.4Z"
                      fill="none"
                      stroke="currentColor"
                      stroke-linejoin="round"
                      stroke-width="1.3"
                    />
                    <path d="M10 5.4v9.2" stroke="currentColor" stroke-width="1.1" opacity="0.7" />
                  </svg>
                </span>
                {{ fact.label }}
              </span>
              <strong>{{ fact.value }}</strong>
            </article>
          </div>

          <footer class="detail-foot">
            <div class="source-list">
              <RouterLink
                v-for="doc in activeProcess.source_docs"
                :key="`doc-${doc.id}`"
                class="source-chip"
                :to="{ path: '/versions', query: { doc: doc.id } }"
                :title="doc.title"
              >
                {{ doc.title }}
              </RouterLink>
              <RouterLink
                v-for="notice in activeProcess.source_notices"
                :key="`notice-${notice.id}`"
                class="source-chip is-notice"
                :to="{ path: '/notices', query: { id: String(notice.id) } }"
                :title="notice.title"
              >
                {{ notice.title }}
              </RouterLink>
              <span v-for="docId in missingDocSourceIds" :key="`doc-id-${docId}`">
                政策 #{{ docId }}
              </span>
              <span
                v-for="noticeId in missingNoticeSourceIds"
                :key="`notice-id-${noticeId}`"
              >
                通知 #{{ noticeId }}
              </span>
              <span
                v-if="
                  !activeProcess.source_docs.length &&
                  !activeProcess.source_notices.length &&
                  !activeProcess.source_doc_ids.length &&
                  !activeProcess.source_notice_ids.length
                "
              >
                暂无公开来源
              </span>
            </div>
          </footer>
        </div>
      </section>
    </div>

    <AssistanceDrawer
      v-model="drawerVisible"
      :rule-key="activeRuleKey"
      :update-task-id="assistanceUpdateTaskId"
      @saved="handleAssistanceSaved"
      @task-created="handleAssistanceTaskCreated"
      @navigate-source="handleAssistanceNavigateSource"
    />

    <ProcessFormDialog
      v-model="processDialogVisible"
      :process-item="editingProcess"
      @saved="handleProcessSaved"
    />
  </section>
</template>

<style scoped>
.process-page {
  padding-top: 18px;
}

.filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 14px;
}

.filter-count {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.filter-actions {
  display: inline-flex;
  gap: 10px;
  align-items: center;
}

.loading-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 28px;
}

.error-panel {
  padding: 24px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 13px;
}

.process-layout {
  display: grid;
  grid-template-columns: minmax(250px, 0.68fr) minmax(0, 1.32fr);
  gap: 14px;
  align-items: start;
}

.process-list,
.process-detail {
  overflow: hidden;
}

.process-detail {
  scroll-margin-top: 72px;
  animation: process-detail-enter 180ms var(--ease) both;
}

.list-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 13px 18px;
  color: var(--ink-faint);
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.9), rgba(250, 248, 242, 0.72));
  border-bottom: 1px solid var(--line);
  font-size: 12px;
}

.list-head span:first-child {
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
}

.list-head span:last-child {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.list-body {
  display: flex;
  flex-direction: column;
  padding: 6px;
}

.process-item {
  display: flex;
  gap: 10px;
  align-items: center;
  width: 100%;
  padding: 11px 12px;
  text-align: left;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 12px;
  cursor: pointer;
  transition:
    background-color var(--dur) var(--ease),
    border-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.process-item:hover {
  background: var(--surface-hover);
  border-color: rgba(16, 24, 40, 0.04);
}

.process-item.active {
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.16);
  border-color: color-mix(in srgb, var(--category-color, var(--indigo)) 26%, white);
}

.item-mark {
  display: grid;
  flex: 0 0 auto;
  width: 28px;
  height: 28px;
  color: var(--category-color, var(--indigo));
  background: var(--surface-muted);
  background: color-mix(in srgb, var(--category-color, var(--indigo)) 8%, white);
  border: 1px solid rgba(16, 24, 40, 0.04);
  border-radius: 8px;
  place-items: center;
}

.item-mark svg {
  width: 15px;
  height: 15px;
}

.item-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.item-main strong {
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.45;
}

.process-item.active .item-main strong {
  color: var(--ink);
}

.item-main small {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.detail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 24px 24px 17px;
  background: linear-gradient(180deg, #fff, #fdfcf9);
  background: linear-gradient(
    180deg,
    color-mix(in srgb, var(--category-color, var(--indigo)) 4%, white),
    #fff 78%
  );
  border-bottom: 1px solid var(--line);
}

.detail-category {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  margin-bottom: 5px;
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 12px;
  letter-spacing: 0.02em;
}

.detail-category::before {
  width: 5px;
  height: 5px;
  content: '';
  background: var(--category-color, var(--indigo));
  border-radius: 50%;
  box-shadow: 0 0 0 3px rgba(30, 58, 95, 0.06);
}

.detail-head h2 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 24px;
  font-weight: 600;
  line-height: 1.45;
  letter-spacing: 0.005em;
}

.detail-head-actions {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: flex-end;
}

.ask-button {
  height: 31px;
  padding: 0 12px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.12);
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.ask-button:hover {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
}

.ask-button:disabled {
  opacity: 0.6;
  cursor: default;
}

/* 有核对规则时，通用清单导入作为次要入口弱化显示 */
.ask-button.is-secondary {
  color: var(--ink-faint);
  background: transparent;
  border-color: var(--line);
}

.ask-button.is-secondary:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.18);
}

/* 无核对规则时，导入事项作为唯一主入口 */
.ask-button.is-primary {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
  font-weight: 600;
}

.ask-button.is-primary:hover {
  color: #fff;
  background: var(--indigo-deep);
  border-color: var(--indigo-deep);
}

.ask-button.is-imported {
  color: var(--moss);
  background: var(--success-faint);
  border-color: rgba(47, 125, 91, 0.18);
}

.ask-button.is-imported:hover {
  color: #fff;
  background: var(--moss);
  border-color: var(--moss);
}

.check-button {
  height: 31px;
  padding: 0 13px;
  color: #fff;
  background: var(--indigo);
  border: 1px solid var(--indigo);
  border-radius: 999px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.check-button:hover {
  background: var(--indigo-deep);
  border-color: var(--indigo-deep);
}

.detail-body {
  padding: 22px 24px 26px;
}

.step-section h3 {
  display: flex;
  gap: 10px;
  align-items: center;
  margin: 0 0 15px;
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0.03em;
}

.step-section h3::after {
  flex: 1;
  height: 1px;
  content: '';
  background: var(--line);
}

.missing-line {
  padding: 14px 16px;
  margin: 0;
  color: var(--ink-muted);
  background: var(--surface-muted);
  border: 1px dashed rgba(16, 24, 40, 0.1);
  border-radius: 12px;
  font-size: 13px;
  line-height: 1.75;
}

.category-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.category-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px;
  background: linear-gradient(180deg, #fff, #fdfcf9);
  border: 1px solid rgba(16, 24, 40, 0.06);
  border-radius: 12px;
  animation: step-enter 280ms var(--ease) backwards;
  animation-delay: calc(var(--step-index, 0) * 35ms + 50ms);
}

.category-label {
  align-self: flex-start;
  padding: 2px 9px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.1);
  border-radius: 999px;
  font-family: var(--font-serif);
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1.5;
}

.category-item p {
  margin: 0;
  color: var(--ink-soft);
  font-size: 15px;
  line-height: 1.8;
}

.step-list {
  padding: 0;
  margin: 0;
  list-style: none;
}

.step-list li {
  position: relative;
  padding: 0 0 20px 42px;
  border-radius: 10px;
  animation: step-enter 280ms var(--ease) backwards;
  animation-delay: calc(var(--step-index, 0) * 35ms + 50ms);
  transition: background-color var(--dur) var(--ease);
}

.step-list li:last-child {
  padding-bottom: 0;
}

.step-list li:hover {
  background: linear-gradient(90deg, rgba(30, 58, 95, 0.04), transparent 78%);
}

.step-list li::before {
  position: absolute;
  top: 32px;
  bottom: 6px;
  left: 13px;
  width: 1px;
  content: '';
  background: linear-gradient(180deg, rgba(30, 58, 95, 0.18), rgba(30, 58, 95, 0.04));
  transform-origin: top;
  animation: step-line-grow 320ms var(--ease) backwards;
  animation-delay: calc(var(--step-index, 0) * 35ms + 90ms);
}

.step-list li:last-child::before {
  display: none;
}

.step-number {
  position: absolute;
  top: 0;
  left: 0;
  display: grid;
  width: 27px;
  height: 27px;
  color: var(--indigo);
  background: var(--surface);
  border: 1px solid rgba(30, 58, 95, 0.16);
  border-radius: 50%;
  box-shadow:
    inset 0 1px 0 #fff,
    0 2px 6px -4px rgba(30, 58, 95, 0.35);
  font-family: var(--font-serif);
  font-size: 12px;
  font-weight: 600;
  place-items: center;
  transition:
    color var(--dur) var(--ease),
    background-color var(--dur) var(--ease),
    border-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.step-list li:hover .step-number {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
  box-shadow: 0 5px 12px -6px rgba(30, 58, 95, 0.5);
  transform: translateY(-1px);
}

.step-list li:hover p {
  color: var(--ink);
}

.step-list p {
  margin: 2px 0 0;
  color: var(--ink-soft);
  font-size: 15px;
  line-height: 1.8;
}

.step-stage {
  display: inline-flex;
  align-items: center;
  padding: 1px 8px;
  margin-right: 8px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.1);
  border-radius: 999px;
  font-family: var(--font-serif);
  font-size: 12px;
  font-weight: 600;
  line-height: 1.6;
  vertical-align: 1px;
  white-space: nowrap;
}

.fact-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-top: 26px;
}

.fact-card {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 14px 15px;
  background: linear-gradient(180deg, #fff, #fdfcf9);
  border: 1px solid rgba(16, 24, 40, 0.06);
  border-radius: 14px;
  box-shadow:
    0 1px 2px rgba(15, 23, 42, 0.03),
    0 6px 16px -18px rgba(30, 58, 95, 0.28);
  animation: fact-enter 300ms var(--ease) backwards;
  animation-delay: calc(var(--fact-index, 0) * 45ms + 100ms);
  transition:
    border-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.fact-card:hover {
  border-color: rgba(30, 58, 95, 0.18);
  box-shadow:
    0 1px 2px rgba(15, 23, 42, 0.03),
    0 12px 24px -18px rgba(30, 58, 95, 0.4);
  transform: translateY(-2px);
}

.fact-card.is-missing:hover {
  border-color: rgba(16, 24, 40, 0.12);
  box-shadow: 0 8px 18px -18px rgba(30, 58, 95, 0.25);
}

.fact-label {
  display: inline-flex;
  gap: 7px;
  align-items: center;
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 500;
}

.fact-icon {
  display: grid;
  width: 24px;
  height: 24px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.05);
  border-radius: 7px;
  place-items: center;
}

.fact-icon svg {
  width: 13px;
  height: 13px;
}

.fact-card strong {
  color: var(--ink-soft);
  font-size: 15px;
  font-weight: 500;
  line-height: 1.75;
}

.fact-card.is-missing {
  background: #fcfbf8;
  border-style: dashed;
  box-shadow: none;
}

.fact-card.is-missing .fact-icon {
  color: var(--ink-muted);
  background: var(--surface-muted);
}

.fact-card.is-missing strong {
  color: var(--ink-muted);
  font-weight: 400;
}

.detail-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
  align-items: center;
  justify-content: space-between;
  padding-top: 16px;
  margin-top: 24px;
  color: var(--ink-muted);
  border-top: 1px solid var(--line);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.source-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.source-list span,
.source-chip {
  max-width: 100%;
  padding: 2px 7px;
  color: var(--ink-faint);
  line-height: 1.4;
  white-space: normal;
  word-break: break-word;
  background: var(--surface-muted);
  border: 1px solid rgba(16, 24, 40, 0.04);
  border-radius: 5px;
  font-size: 12px;
  text-decoration: none;
}

.source-chip {
  display: inline-flex;
  gap: 3px;
  align-items: center;
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.08);
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

.source-chip::after {
  flex: 0 0 auto;
  content: '↗';
  font-size: 10px;
  opacity: 0.62;
  transition: transform var(--dur-fast) var(--ease);
}

.source-chip.is-notice {
  color: var(--moss);
  background: var(--success-faint);
  border-color: rgba(47, 125, 91, 0.1);
}

.source-chip:hover {
  color: #fff;
  background: var(--indigo);
  box-shadow: 0 4px 10px -7px rgba(30, 58, 95, 0.5);
  transform: translateY(-1px);
}

.source-chip:hover::after {
  transform: translate(1px, -1px);
}

.source-chip.is-notice:hover {
  background: var(--moss);
  box-shadow: 0 4px 10px -7px rgba(47, 125, 91, 0.5);
}

@keyframes process-detail-enter {
  from {
    opacity: 0;
    transform: translateY(4px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes step-enter {
  from {
    opacity: 0;
    transform: translateY(5px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes step-line-grow {
  from {
    transform: scaleY(0);
  }
  to {
    transform: scaleY(1);
  }
}

@keyframes fact-enter {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@media (max-width: 860px) {
  .process-layout {
    grid-template-columns: 1fr;
  }

  .process-detail {
    margin-top: 2px;
  }
}

@media (max-width: 620px) {
  .filter-bar {
    align-items: flex-start;
    flex-direction: column;
    gap: 8px;
  }

  .filter-bar > :deep(.pill-tabs) {
    width: 100%;
    max-width: 100%;
  }

  .filter-actions {
    align-self: flex-end;
  }

  .detail-head {
    flex-direction: column;
    gap: 10px;
    padding: 20px 16px 14px;
  }

  .detail-head-actions {
    justify-content: flex-start;
  }

  .detail-head h2 {
    font-size: 20px;
  }

  .detail-body {
    padding: 18px 16px 22px;
  }

  .step-list li {
    padding-left: 38px;
  }

  .step-list li::before {
    left: 12px;
  }

  .step-number {
    width: 25px;
    height: 25px;
    font-size: 12px;
  }

  .fact-grid {
    grid-template-columns: 1fr;
  }
}

@media (prefers-reduced-motion: reduce) {
  .process-detail,
  .category-item,
  .step-list li,
  .step-list li::before,
  .fact-card {
    animation: none;
  }

  .fact-card:hover,
  .source-chip:hover {
    transform: none;
  }
}
</style>
