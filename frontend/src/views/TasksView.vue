<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  computed,
  nextTick,
  onActivated,
  onDeactivated,
  onMounted,
  reactive,
  ref,
  watch,
} from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import {
  deleteEvaluation,
  getEvaluation,
  listAssistanceScenarios,
  listEvaluations,
} from '@/api/assistance'
import type {
  EvaluationDetailResponse,
  EvaluationSummaryItem,
  OverallStatus,
  ScenarioCatalogItem,
} from '@/api/assistance'
import {
  createTask,
  deleteTask,
  listTasks,
  TASK_ITEM_TYPE_LABELS,
  TASK_STATUS_LABELS,
  updateTask,
  updateTaskItem,
} from '@/api/tasks'
import type { PersonalTask, PersonalTaskItem, TaskStatus } from '@/api/tasks'
import AssistanceDrawer from '@/components/assistance/AssistanceDrawer.vue'
import CitationEvidence from '@/components/assistance/CitationEvidence.vue'
import ConditionResultList from '@/components/assistance/ConditionResultList.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import PillTabs from '@/components/common/PillTabs.vue'
import { useBeforeUnloadGuard } from '@/composables/useBeforeUnloadGuard'
import { useAssistanceStore } from '@/stores/assistance'
import { useAuthStore } from '@/stores/auth'
import { useFreshnessStore } from '@/stores/freshness'
import { errorMessage, formatDate, formatDateTime } from '@/utils/display'

defineOptions({ name: 'TasksView' })

type ActiveSection = 'tasks' | 'evaluations'

const OVERALL_BADGE_LABELS: Record<OverallStatus, string> = {
  satisfied: '条件已满足',
  unsatisfied: '未满足',
  incomplete: '待补充',
  needs_review: '需核实',
}

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const assistance = useAssistanceStore()
const freshness = useFreshnessStore()
const seenTasksVersion = ref(freshness.tasksVersion)
const seenRulesVersion = ref(freshness.assistanceRulesVersion)

const activeSection = ref<ActiveSection>('tasks')

const tasks = ref<PersonalTask[]>([])
const tasksLoading = ref(true)
const tasksError = ref('')
const activeTaskId = ref<number | null>(null)
const updatingTaskStatus = ref(false)
const updatingTaskDue = ref(false)
const togglingItemIds = ref<Set<number>>(new Set())

const taskListRef = ref<HTMLElement | null>(null)
const taskDetailRef = ref<HTMLElement | null>(null)
const evalListRef = ref<HTMLElement | null>(null)
const evalDetailRef = ref<HTMLElement | null>(null)

const createDialogVisible = ref(false)
const creatingCustomTask = ref(false)
const createFormError = ref('')
const createForm = reactive({
  title: '',
  dueDate: '',
  note: '',
})

const evaluations = ref<EvaluationSummaryItem[]>([])
const evaluationsLoading = ref(true)
const evaluationsError = ref('')
const activeEvalId = ref<number | null>(null)
const evalDetail = ref<EvaluationDetailResponse | null>(null)
const evalDetailLoading = ref(false)
const evalDetailError = ref('')
const creatingTaskFromEval = ref(false)
const scenarios = ref<ScenarioCatalogItem[]>([])

const recheckDrawerVisible = ref(false)
const recheckRuleKey = ref<string | null>(null)
const recheckQaRecordId = ref<number | null>(null)
const recheckInitialInputs = ref<Record<string, unknown> | null>(null)

let evalDetailSeq = 0
interface DueSaveJob {
  taskId: number
  dateValue: string
  input?: HTMLInputElement
}

const taskRequestSeqs = new Map<number, number>()
let dueSaveRunning = false
const dueSaveQueue: DueSaveJob[] = []
let viewActive = true

useBeforeUnloadGuard(
  () =>
    updatingTaskDue.value ||
    updatingTaskStatus.value ||
    togglingItemIds.value.size > 0 ||
    creatingCustomTask.value,
)

const isEvalIncomplete = computed(() => Boolean(evalDetail.value?.is_draft))

const linkedTaskForEval = computed(() => {
  const evaluationId = evalDetail.value?.id
  if (!evaluationId) {
    return null
  }
  return tasks.value.find((task) => task.source_evaluation_id === evaluationId) ?? null
})

const isEvalSourceBlocked = computed(
  () => Boolean(evalDetail.value?.source_changed) && !linkedTaskForEval.value,
)

const isEvalUnsatisfied = computed(
  () => evalDetail.value?.overall_status === 'unsatisfied',
)

const evalTaskButtonLabel = computed(() => {
  const linked = Boolean(linkedTaskForEval.value)
  if (isEvalUnsatisfied.value) {
    return linked ? '查看核查清单' : '生成核查清单'
  }
  return linked ? '查看办理清单' : '生成办理清单'
})

const evalTaskActionDisabled = computed(
  () => isEvalIncomplete.value || isEvalSourceBlocked.value,
)

const tabOptions = computed(() => [
  { value: 'tasks', label: '我的办理清单', count: tasks.value.length },
  { value: 'evaluations', label: '历史核对记录', count: evaluations.value.length },
])

const activeTask = computed(
  () => tasks.value.find((item) => item.id === activeTaskId.value) ?? null,
)

function isProcessImportedTask(task: PersonalTask): boolean {
  return (
    task.source_evaluation_id === null &&
    (task.source_process_id !== null || Boolean(task.snapshot.process_name))
  )
}

function taskSourceLabel(task: PersonalTask): string {
  if (task.source_evaluation_id !== null) {
    if (task.snapshot.rule_title) {
      return `核对报告 · ${task.snapshot.rule_title}`
    }
    const status = task.snapshot.overall_status as OverallStatus | undefined
    if (status && status in OVERALL_BADGE_LABELS) {
      return `核对报告 · ${OVERALL_BADGE_LABELS[status]}`
    }
    return '核对报告导入'
  }
  if (isProcessImportedTask(task)) {
    return '办事清单导入'
  }
  if (task.snapshot.custom) {
    return '手动新建'
  }
  return '个人事项'
}

const taskMatchedScenario = computed<ScenarioCatalogItem | null>(() => {
  const task = activeTask.value
  if (
    !task ||
    !isProcessImportedTask(task) ||
    task.source_process_id === null ||
    !scenarios.value.length
  ) {
    return null
  }
  return (
    scenarios.value.find((item) => item.process_id === task.source_process_id) ??
    null
  )
})

const taskStatusOptions = (Object.keys(TASK_STATUS_LABELS) as TaskStatus[]).map(
  (value) => ({ value, label: TASK_STATUS_LABELS[value] }),
)

const requiredPercent = computed(() => {
  const progress = activeTask.value?.progress
  if (!progress || !progress.required_total) {
    return progress && progress.total
      ? Math.round((progress.done / progress.total) * 100)
      : 0
  }
  return Math.round((progress.required_done / progress.required_total) * 100)
})

function readRouteString(raw: unknown): string {
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' ? value.trim() : ''
}

function readPositiveQueryId(raw: unknown): number | null {
  const text = readRouteString(raw)
  if (!text) {
    return null
  }
  const parsed = Number(text)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
}

function routeSection(): ActiveSection | null {
  const raw = readRouteString(route.query.tab)
  if (raw === 'tasks' || raw === 'evaluations') {
    return raw
  }
  return null
}

function routeTaskId(): number | null {
  return readPositiveQueryId(route.query.task)
}

function routeEvalId(): number | null {
  return readPositiveQueryId(route.query.eval)
}

function syncRouteQuery(): void {
  if (route.name !== 'tasks') {
    return
  }
  const nextTab = activeSection.value === 'evaluations' ? 'evaluations' : undefined
  const nextTask =
    activeSection.value === 'tasks' && activeTaskId.value
      ? String(activeTaskId.value)
      : undefined
  const nextEval =
    activeSection.value === 'evaluations' && activeEvalId.value
      ? String(activeEvalId.value)
      : undefined

  const currentTab = readRouteString(route.query.tab) || undefined
  const currentTask = readRouteString(route.query.task) || undefined
  const currentEval = readRouteString(route.query.eval) || undefined
  if (currentTab === nextTab && currentTask === nextTask && currentEval === nextEval) {
    return
  }

  const nextQuery = { ...route.query }
  if (nextTab) {
    nextQuery.tab = nextTab
  } else {
    delete nextQuery.tab
  }
  if (nextTask) {
    nextQuery.task = nextTask
  } else {
    delete nextQuery.task
  }
  if (nextEval) {
    nextQuery.eval = nextEval
  } else {
    delete nextQuery.eval
  }
  void router.replace({ path: route.path, query: nextQuery })
}

onMounted(() => {
  const initialSection = routeSection()
  if (initialSection) {
    activeSection.value = initialSection
  } else if (routeEvalId() !== null && routeTaskId() === null) {
    activeSection.value = 'evaluations'
  }
  if (!auth.isAuthenticated || auth.loggingOut) {
    return
  }
  void loadScenarios()
  void loadAllData()
})

onDeactivated(() => {
  viewActive = false
})

onActivated(() => {
  if (!auth.isAuthenticated || auth.loggingOut) {
    viewActive = true
    return
  }
  if (route.name === 'tasks') {
    const pending = assistance.consumePendingRestore('tasks')
    if (pending) {
      activeSection.value = 'evaluations'
      recheckRuleKey.value = pending.ruleKey
      recheckQaRecordId.value = pending.qaRecordId
      recheckInitialInputs.value = null
      recheckDrawerVisible.value = true
      syncRouteQuery()
    } else {
      const targetSection = routeSection()
      const targetTaskId = routeTaskId()
      const targetEvalId = routeEvalId()
      if (targetTaskId !== null && targetSection !== 'evaluations') {
        void applyRouteTaskSelection(targetTaskId)
      } else if (
        targetEvalId !== null &&
        (targetSection === 'evaluations' || targetTaskId === null)
      ) {
        void applyRouteEvalSelection(targetEvalId)
      } else if (targetSection && targetSection !== activeSection.value) {
        activeSection.value = targetSection
      } else if (Object.keys(route.query).length === 0) {
        syncRouteQuery()
      }
    }
  }
  const rulesChanged = seenRulesVersion.value !== freshness.assistanceRulesVersion
  const tasksChanged = seenTasksVersion.value !== freshness.tasksVersion
  if (rulesChanged) {
    seenRulesVersion.value = freshness.assistanceRulesVersion
    void loadScenarios()
  }
  if (rulesChanged || tasksChanged) {
    seenTasksVersion.value = freshness.tasksVersion
    void loadAllData(true)
  }
  viewActive = true
})

watch(
  () => [route.query.tab, route.query.task, route.query.eval],
  () => {
    if (!viewActive || route.name !== 'tasks') {
      return
    }
    const targetSection = routeSection()
    const targetTaskId = routeTaskId()
    const targetEvalId = routeEvalId()
    if (targetSection === 'evaluations' || (targetEvalId !== null && targetTaskId === null)) {
      activeSection.value = 'evaluations'
      if (targetEvalId !== null && targetEvalId !== activeEvalId.value) {
        void applyRouteEvalSelection(targetEvalId)
      }
      return
    }
    if (targetSection === 'tasks' || targetTaskId !== null) {
      activeSection.value = 'tasks'
      if (targetTaskId !== null && targetTaskId !== activeTaskId.value) {
        void applyRouteTaskSelection(targetTaskId)
      }
    }
  },
)

watch(activeEvalId, (id) => {
  if (id !== null) {
    void loadEvaluationDetail(id)
  } else {
    evalDetail.value = null
  }
})

async function applyRouteTaskSelection(taskId: number): Promise<void> {
  activeSection.value = 'tasks'
  if (tasks.value.some((item) => item.id === taskId)) {
    activeTaskId.value = taskId
    syncRouteQuery()
    return
  }
  await loadTasks(true)
  if (tasks.value.some((item) => item.id === taskId)) {
    activeTaskId.value = taskId
  }
  syncRouteQuery()
}

async function applyRouteEvalSelection(evalId: number): Promise<void> {
  activeSection.value = 'evaluations'
  if (evaluations.value.some((item) => item.id === evalId)) {
    activeEvalId.value = evalId
    syncRouteQuery()
    return
  }
  await loadEvaluations(true)
  if (evaluations.value.some((item) => item.id === evalId)) {
    activeEvalId.value = evalId
  }
  syncRouteQuery()
}

function toDateInputValue(iso?: string | null): string {
  if (!iso) {
    return ''
  }
  const parsed = new Date(iso)
  if (Number.isNaN(parsed.getTime())) {
    return ''
  }
  const year = parsed.getFullYear()
  const month = String(parsed.getMonth() + 1).padStart(2, '0')
  const day = String(parsed.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

function toDueAtIso(dateValue: string): string | null {
  const trimmed = dateValue.trim()
  if (!trimmed) {
    return null
  }
  const match = trimmed.match(/^(\d{4})-(\d{2})-(\d{2})$/)
  if (!match) {
    return null
  }
  const localDate = new Date(
    Number(match[1]),
    Number(match[2]) - 1,
    Number(match[3]),
    23,
    59,
    0,
  )
  return localDate.toISOString()
}

function isTaskOverdue(task: PersonalTask): boolean {
  if (!task.due_at || task.status === 'completed' || task.status === 'cancelled') {
    return false
  }
  const dueMs = new Date(task.due_at).getTime()
  return !Number.isNaN(dueMs) && dueMs < Date.now()
}

async function loadScenarios(): Promise<void> {
  try {
    scenarios.value = await listAssistanceScenarios()
  } catch {
    // 场景目录加载失败时静默降级，不影响我的事项列表。
  }
}

async function loadAllData(silent = false): Promise<void> {
  await Promise.all([loadTasks(silent), loadEvaluations(silent)])
}

async function loadTasks(silent = false): Promise<void> {
  const prevId = activeTaskId.value
  const targetId = routeTaskId()
  if (!silent) {
    tasksLoading.value = true
    tasksError.value = ''
  }
  try {
    const items = await listTasks()
    tasks.value = items
    if (targetId && items.some((item) => item.id === targetId)) {
      if (routeSection() !== 'evaluations') {
        activeSection.value = 'tasks'
      }
      activeTaskId.value = targetId
    } else if (prevId && items.some((item) => item.id === prevId)) {
      activeTaskId.value = prevId
    } else {
      activeTaskId.value = items[0]?.id ?? null
    }
    syncRouteQuery()
  } catch (error) {
    if (!silent) {
      tasksError.value = errorMessage(error, '个人办理清单加载失败')
    }
  } finally {
    tasksLoading.value = false
  }
}

async function loadEvaluations(silent = false): Promise<void> {
  const prevId = activeEvalId.value
  const targetId = routeEvalId()
  if (!silent) {
    evaluationsLoading.value = true
    evaluationsError.value = ''
  }
  try {
    const items = await listEvaluations()
    evaluations.value = items
    if (targetId && items.some((item) => item.id === targetId)) {
      if (activeEvalId.value === targetId) {
        void loadEvaluationDetail(targetId)
      } else {
        activeEvalId.value = targetId
      }
    } else if (prevId && items.some((item) => item.id === prevId)) {
      if (activeEvalId.value === prevId) {
        void loadEvaluationDetail(prevId)
      } else {
        activeEvalId.value = prevId
      }
    } else {
      activeEvalId.value = items[0]?.id ?? null
    }
    syncRouteQuery()
  } catch (error) {
    if (!silent) {
      evaluationsError.value = errorMessage(error, '历史核对记录加载失败')
    }
  } finally {
    evaluationsLoading.value = false
  }
}

async function loadEvaluationDetail(id: number): Promise<void> {
  const seq = ++evalDetailSeq
  evalDetailLoading.value = true
  evalDetailError.value = ''
  try {
    const data = await getEvaluation(id)
    if (seq !== evalDetailSeq) {
      return
    }
    evalDetail.value = data
  } catch (error) {
    if (seq !== evalDetailSeq) {
      return
    }
    evalDetailError.value = errorMessage(error, '核对报告详情加载失败')
  } finally {
    if (seq === evalDetailSeq) {
      evalDetailLoading.value = false
    }
  }
}

function changeSection(value: string): void {
  activeSection.value = value as ActiveSection
  syncRouteQuery()
}

function nextTaskRequestSeq(taskId: number): number {
  const next = (taskRequestSeqs.get(taskId) ?? 0) + 1
  taskRequestSeqs.set(taskId, next)
  return next
}

function isLatestTaskResponse(taskId: number, seq: number): boolean {
  return taskRequestSeqs.get(taskId) === seq
}

async function handleStatusChange(nextStatus: TaskStatus): Promise<void> {
  const task = activeTask.value
  if (!task || updatingTaskStatus.value) {
    return
  }
  const taskId = task.id
  const seq = nextTaskRequestSeq(taskId)
  updatingTaskStatus.value = true
  try {
    const updated = await updateTask(taskId, { status: nextStatus })
    if (isLatestTaskResponse(taskId, seq)) {
      replaceTaskInList(updated)
    }
    ElMessage.success('事项状态已更新')
  } catch (error) {
    ElMessage.error(errorMessage(error, '更新事项状态失败'))
  } finally {
    updatingTaskStatus.value = false
  }
}

async function handleToggleItem(item: PersonalTaskItem): Promise<void> {
  const task = activeTask.value
  if (!task || togglingItemIds.value.has(item.id)) {
    return
  }
  const taskId = task.id
  const nextStatus = item.status === 'done' ? 'pending' : 'done'
  const seq = nextTaskRequestSeq(taskId)
  togglingItemIds.value = new Set(togglingItemIds.value).add(item.id)
  try {
    const updated = await updateTaskItem(taskId, item.id, nextStatus)
    if (isLatestTaskResponse(taskId, seq)) {
      replaceTaskInList(updated)
    }
  } catch (error) {
    ElMessage.error(errorMessage(error, '保存清单进度失败'))
  } finally {
    const next = new Set(togglingItemIds.value)
    next.delete(item.id)
    togglingItemIds.value = next
  }
}

function replaceTaskInList(updated: PersonalTask): void {
  const idx = tasks.value.findIndex((t) => t.id === updated.id)
  if (idx >= 0) {
    tasks.value[idx] = updated
  } else {
    tasks.value.unshift(updated)
  }
}

async function handleDeleteTask(): Promise<void> {
  const task = activeTask.value
  if (!task) {
    return
  }
  try {
    await ElMessageBox.confirm(
      `确认删除办理事项「${task.process_name}」？删除后不可恢复。`,
      '删除个人事项',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  try {
    await deleteTask(task.id)
    tasks.value = tasks.value.filter((item) => item.id !== task.id)
    activeTaskId.value = tasks.value[0]?.id ?? null
    freshness.bumpTasks()
    syncRouteQuery()
    ElMessage.success('已删除个人办理事项')
  } catch (error) {
    ElMessage.error(errorMessage(error, '删除办理事项失败'))
  }
}

async function handleCreateTaskFromEval(): Promise<void> {
  if (!evalDetail.value || creatingTaskFromEval.value) {
    return
  }
  const isUnsatisfied = evalDetail.value.overall_status === 'unsatisfied'
  creatingTaskFromEval.value = true
  try {
    const task = await createTask({ source_evaluation_id: evalDetail.value.id })
    freshness.bumpTasks()
    replaceTaskInList(task)
    activeTaskId.value = task.id
    activeSection.value = 'tasks'
    syncRouteQuery()
    ElMessage.success(
      isUnsatisfied ? '已生成核查清单并定位到我的事项' : '已生成办理清单并定位到我的事项',
    )
  } catch (error) {
    ElMessage.error(errorMessage(error, '生成个人办理事项失败'))
  } finally {
    creatingTaskFromEval.value = false
  }
}

async function handleDeleteEvaluation(): Promise<void> {
  const detail = evalDetail.value
  if (!detail) {
    return
  }
  try {
    await ElMessageBox.confirm(
      `确认删除核对报告「${detail.title}」？`,
      '删除核对记录',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  try {
    await deleteEvaluation(detail.id)
    evaluations.value = evaluations.value.filter((item) => item.id !== detail.id)
    activeEvalId.value = evaluations.value[0]?.id ?? null
    syncRouteQuery()
    ElMessage.success('已删除核对报告')
  } catch (error) {
    ElMessage.error(errorMessage(error, '删除核对报告失败'))
  }
}

function openRecheck(detail: EvaluationDetailResponse): void {
  assistance.clearPendingRestore()
  recheckRuleKey.value = detail.rule_key
  recheckInitialInputs.value = { ...detail.input_json }
  recheckQaRecordId.value = detail.qa_record_id ?? null
  recheckDrawerVisible.value = true
}

function openTaskAssistance(ruleKey: string): void {
  assistance.clearPendingRestore()
  recheckRuleKey.value = ruleKey
  recheckInitialInputs.value = null
  recheckQaRecordId.value = null
  recheckDrawerVisible.value = true
}

async function handleRecheckSaved(detail: EvaluationDetailResponse): Promise<void> {
  activeEvalId.value = detail.id
  evalDetail.value = detail
  syncRouteQuery()
  await loadEvaluations(true)
}

function handleRecheckNavigateSource(): void {
  if (!recheckRuleKey.value) {
    return
  }
  assistance.markPendingRestore({
    fromRoute: 'tasks',
    ruleKey: recheckRuleKey.value,
    qaRecordId: recheckQaRecordId.value,
    initialInputs: null,
  })
}

async function openLinkedEvaluation(evalId: number): Promise<void> {
  activeSection.value = 'evaluations'
  if (!evaluations.value.some((item) => item.id === evalId)) {
    await loadEvaluations(true)
  }
  if (activeEvalId.value === evalId) {
    await loadEvaluationDetail(evalId)
  } else {
    activeEvalId.value = evalId
  }
  syncRouteQuery()
  if (window.matchMedia('(max-width: 860px)').matches) {
    await nextTick()
    evalDetailRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
}

function selectTask(taskId: number): void {
  activeTaskId.value = taskId
  syncRouteQuery()
  if (window.matchMedia('(max-width: 860px)').matches) {
    void nextTick(() => {
      taskDetailRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
  }
}

function selectEvaluation(evalId: number): void {
  activeEvalId.value = evalId
  syncRouteQuery()
  if (window.matchMedia('(max-width: 860px)').matches) {
    void nextTick(() => {
      evalDetailRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
  }
}

function scrollBackToList(target: 'tasks' | 'evaluations'): void {
  const element = target === 'tasks' ? taskListRef.value : evalListRef.value
  element?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

async function handleDueAtChange(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  await saveTaskDueAt(input.value, input)
}

function enqueueDueSave(job: DueSaveJob): void {
  const pendingIndex = dueSaveQueue.findIndex((item) => item.taskId === job.taskId)
  if (pendingIndex >= 0) {
    dueSaveQueue[pendingIndex] = job
  } else {
    dueSaveQueue.push(job)
  }
}

async function saveTaskDueAt(dateValue: string, input?: HTMLInputElement): Promise<void> {
  const task = activeTask.value
  if (!task) {
    return
  }
  const job: DueSaveJob = { taskId: task.id, dateValue, input }
  if (dueSaveRunning) {
    // 保存进行中再次修改时排队保留最新值，避免静默丢弃。
    enqueueDueSave(job)
    return
  }
  dueSaveRunning = true
  updatingTaskDue.value = true
  let current: DueSaveJob | undefined = job
  try {
    while (current) {
      const activeJob = current
      const nextDueAt = toDueAtIso(activeJob.dateValue)
      const seq = nextTaskRequestSeq(activeJob.taskId)
      try {
        const updated = await updateTask(activeJob.taskId, { due_at: nextDueAt })
        if (isLatestTaskResponse(activeJob.taskId, seq)) {
          replaceTaskInList(updated)
        }
        ElMessage.success(nextDueAt ? '截止时间已更新' : '已清除截止时间')
      } catch (error) {
        const savedTask = tasks.value.find((item) => item.id === activeJob.taskId)
        // 原生 input 的 DOM value 不会随绑定值重渲染，需手动复位为已保存的截止日期；
        // 切换事项后旧输入框已脱离当前视图，不再复位。
        if (activeJob.input && activeTaskId.value === activeJob.taskId) {
          activeJob.input.value = toDateInputValue(savedTask?.due_at)
        }
        ElMessage.error(errorMessage(error, '更新截止时间失败'))
      }
      current = dueSaveQueue.shift()
    }
  } finally {
    dueSaveRunning = false
    updatingTaskDue.value = false
  }
}

function openCreateDialog(): void {
  createForm.title = ''
  createForm.dueDate = ''
  createForm.note = ''
  createFormError.value = ''
  createDialogVisible.value = true
}

function goProcesses(): void {
  void router.push('/processes')
}

async function submitCreateTask(): Promise<void> {
  if (creatingCustomTask.value) {
    return
  }
  const title = createForm.title.trim()
  if (!title) {
    createFormError.value = '请输入事项标题'
    return
  }
  createFormError.value = ''
  creatingCustomTask.value = true
  try {
    const created = await createTask({
      process_name: title,
      due_at: toDueAtIso(createForm.dueDate),
      note: createForm.note.trim() || null,
    })
    freshness.bumpTasks()
    tasks.value = [created, ...tasks.value.filter((item) => item.id !== created.id)]
    activeSection.value = 'tasks'
    activeTaskId.value = created.id
    syncRouteQuery()
    createDialogVisible.value = false
    ElMessage.success('已新建个人事项')
  } catch (error) {
    createFormError.value = errorMessage(error, '新建个人事项失败')
  } finally {
    creatingCustomTask.value = false
  }
}

function handleRecheckTaskCreated(task: PersonalTask): void {
  replaceTaskInList(task)
  activeTaskId.value = task.id
  activeSection.value = 'tasks'
  syncRouteQuery()
  void loadEvaluations(true)
}
</script>

<template>
  <section class="page-shell tasks-page">
    <header class="tasks-topbar">
      <div class="topbar-copy">
        <h2>我的事项</h2>
      </div>
      <div class="topbar-actions">
        <PillTabs
          :model-value="activeSection"
          :options="tabOptions"
          aria-label="个人事项分类"
          @change="changeSection"
        />
        <el-button type="primary" size="small" @click="openCreateDialog">
          新建事项
        </el-button>
      </div>
    </header>

    <template v-if="activeSection === 'tasks'">
      <div v-if="tasksLoading" class="loading-panel surface">
        <span v-for="idx in 4" :key="idx" class="skeleton-line"></span>
      </div>

      <ErrorBanner v-else-if="tasksError" class="surface" :message="tasksError" />

      <div v-else-if="!tasks.length" class="empty-box surface">
        <strong>暂无个人办理事项</strong>
        <p>可从办事流程核对后自动生成，或手动新建待办事项。</p>
        <div class="empty-actions">
          <el-button @click="goProcesses">去办事流程核对</el-button>
          <el-button type="primary" @click="openCreateDialog">新建事项</el-button>
        </div>
      </div>

      <div v-else class="split-layout">
        <aside ref="taskListRef" class="list-pane surface">
          <div class="pane-head">
            <span>办理清单</span>
            <span>{{ tasks.length }}</span>
          </div>
          <div class="pane-body">
            <button
              v-for="task in tasks"
              :key="task.id"
              type="button"
              class="list-item"
              :class="{ active: task.id === activeTaskId }"
              @click="selectTask(task.id)"
            >
              <div class="item-top">
                <strong>{{ task.process_name }}</strong>
                <span class="mini-status">{{ TASK_STATUS_LABELS[task.status] }}</span>
              </div>
              <div class="item-source">{{ taskSourceLabel(task) }}</div>
              <div class="item-meta">
                <span>
                  必办 {{ task.progress.required_done }}/{{ task.progress.required_total }}
                </span>
                <span
                  v-if="task.due_at"
                  class="due-badge"
                  :class="{ 'is-overdue': isTaskOverdue(task) }"
                >
                  截止 {{ formatDate(task.due_at) }}
                </span>
                <span>{{ formatDateTime(task.updated_at) }}</span>
              </div>
            </button>
          </div>
        </aside>

        <section v-if="activeTask" ref="taskDetailRef" class="detail-pane surface">
          <header class="detail-head">
            <div>
              <div class="detail-kicker-row">
                <button
                  type="button"
                  class="mobile-back-btn"
                  @click="scrollBackToList('tasks')"
                >
                  ↑ 返回列表
                </button>
                <span
                  v-if="activeTask.source_evaluation_id && activeTask.snapshot.rule_title"
                  class="source-note"
                >
                  依据：{{ activeTask.snapshot.rule_title }}
                </span>
                <span
                  v-else-if="isProcessImportedTask(activeTask)"
                  class="source-note"
                >
                  依据：办事清单「{{
                    activeTask.snapshot.process_name || activeTask.process_name
                  }}」
                </span>
              </div>
              <h3>{{ activeTask.process_name }}</h3>
              <div
                v-if="
                  isProcessImportedTask(activeTask) &&
                  ((activeTask.snapshot.source_docs?.length ?? 0) ||
                    (activeTask.snapshot.source_notices?.length ?? 0))
                "
                class="task-source-list"
              >
                <RouterLink
                  v-for="doc in activeTask.snapshot.source_docs || []"
                  :key="`task-doc-${doc.id}`"
                  class="task-source-chip"
                  :to="{ path: '/versions', query: { doc: doc.id } }"
                  :title="doc.title"
                >
                  政策 · {{ doc.title }}
                </RouterLink>
                <RouterLink
                  v-for="notice in activeTask.snapshot.source_notices || []"
                  :key="`task-notice-${notice.id}`"
                  class="task-source-chip is-notice"
                  :to="{ path: '/notices', query: { keyword: notice.title } }"
                  :title="notice.title"
                >
                  通知 · {{ notice.title }}
                </RouterLink>
              </div>
            </div>

            <div class="detail-actions">
              <el-button
                v-if="activeTask.source_evaluation_id"
                size="small"
                plain
                @click="openLinkedEvaluation(activeTask.source_evaluation_id)"
              >
                查看/重新核对
              </el-button>
              <el-button
                v-if="taskMatchedScenario"
                size="small"
                plain
                @click="openTaskAssistance(taskMatchedScenario.rule_key)"
              >
                按我的情况核对
              </el-button>
              <el-select
                :model-value="activeTask.status"
                size="small"
                style="width: 126px"
                :disabled="updatingTaskStatus"
                @update:model-value="handleStatusChange"
              >
                <el-option
                  v-for="opt in taskStatusOptions"
                  :key="opt.value"
                  :label="opt.label"
                  :value="opt.value"
                />
              </el-select>
              <button type="button" class="danger-link" @click="handleDeleteTask">
                删除
              </button>
            </div>
          </header>

          <div class="detail-body">
            <div class="due-bar">
              <label class="due-editor">
                <span>截止时间</span>
                <input
                  :key="activeTask.id"
                  type="date"
                  class="due-input"
                  :value="toDateInputValue(activeTask.due_at)"
                  aria-label="截止时间"
                  @change="handleDueAtChange"
                />
              </label>
              <span v-if="activeTask.due_at" class="due-text" :class="{ 'is-overdue': isTaskOverdue(activeTask) }">
                {{ formatDate(activeTask.due_at) }}{{ isTaskOverdue(activeTask) ? '（已逾期）' : '' }}
              </span>
              <span v-else class="due-text is-unset">未设置</span>
              <button
                v-if="activeTask.due_at"
                type="button"
                class="due-clear-btn"
                @click="saveTaskDueAt('')"
              >
                清除
              </button>
            </div>

            <div v-if="activeTask.snapshot.note" class="custom-note-box">
              <strong>备注</strong>
              <p>{{ activeTask.snapshot.note }}</p>
            </div>
            <div class="progress-box">
              <div class="progress-label">
                <span>必办完成进度</span>
                <strong>
                  {{ activeTask.progress.required_done }} / {{ activeTask.progress.required_total }}
                  （总计 {{ activeTask.progress.done }}/{{ activeTask.progress.total }}）
                </strong>
              </div>
              <div class="progress-track">
                <span class="progress-fill" :style="{ width: `${requiredPercent}%` }"></span>
              </div>
            </div>

            <p v-if="activeTask.snapshot.result_summary" class="task-summary">
              {{ activeTask.snapshot.result_summary }}
            </p>

            <ul class="checklist">
              <li
                v-for="item in activeTask.items"
                :key="item.id"
                class="check-row"
                :class="{ 'is-done': item.status === 'done' }"
              >
                <label class="check-label">
                  <input
                    type="checkbox"
                    :checked="item.status === 'done'"
                    :disabled="togglingItemIds.has(item.id)"
                    @change="handleToggleItem(item)"
                  />
                  <span class="check-type">{{ TASK_ITEM_TYPE_LABELS[item.item_type] }}</span>
                  <span class="check-text">
                    {{ item.label }}
                    <em v-if="item.required" class="req-mark">必办</em>
                  </span>
                </label>
                <CitationEvidence
                  v-if="item.source_keys.length && activeTask.snapshot.sources?.length"
                  :sources="activeTask.snapshot.sources"
                  :source-keys="item.source_keys"
                  compact
                />
              </li>
            </ul>

            <div
              v-if="activeTask.snapshot.advisory_notes?.length"
              class="snapshot-notes"
            >
              <h4>提示信息</h4>
              <article
                v-for="note in activeTask.snapshot.advisory_notes"
                :key="note.note_key"
                class="snapshot-note"
              >
                <strong>{{ note.title }}</strong>
                <p>{{ note.content }}</p>
              </article>
            </div>
          </div>
        </section>
      </div>
    </template>

    <template v-else>
      <div v-if="evaluationsLoading" class="loading-panel surface">
        <span v-for="idx in 4" :key="idx" class="skeleton-line"></span>
      </div>

      <ErrorBanner v-else-if="evaluationsError" class="surface" :message="evaluationsError" />

      <div v-else-if="!evaluations.length" class="empty-box surface">
        <strong>暂无历史核对记录</strong>
        <p>完成辅助核对并点击「保存核对报告」后，记录与政策快照会保留在这里。</p>
      </div>

      <div v-else class="split-layout">
        <aside ref="evalListRef" class="list-pane surface">
          <div class="pane-head">
            <span>核对报告</span>
            <span>{{ evaluations.length }}</span>
          </div>
          <div class="pane-body">
            <button
              v-for="ev in evaluations"
              :key="ev.id"
              type="button"
              class="list-item"
              :class="{ active: ev.id === activeEvalId }"
              @click="selectEvaluation(ev.id)"
            >
              <div class="item-top">
                <strong>{{ ev.title }}</strong>
                <span class="mini-status" :class="`is-${ev.overall_status}`">
                  {{ OVERALL_BADGE_LABELS[ev.overall_status] }}
                </span>
              </div>
              <div class="item-meta">
                <span>v{{ ev.revision }}</span>
                <span v-if="ev.source_changed" class="changed-tag">依据已变更</span>
                <span>{{ formatDateTime(ev.created_at) }}</span>
              </div>
            </button>
          </div>
        </aside>

        <section ref="evalDetailRef" class="detail-pane surface">
          <div v-if="evalDetailLoading" class="loading-panel">
            <span v-for="idx in 4" :key="idx" class="skeleton-line"></span>
          </div>
          <ErrorBanner v-else-if="evalDetailError" class="detail-error-banner" :message="evalDetailError" />
          <template v-else-if="evalDetail">
            <header class="detail-head">
              <div>
                <div class="detail-kicker-row">
                  <button
                    type="button"
                    class="mobile-back-btn"
                    @click="scrollBackToList('evaluations')"
                  >
                    ↑ 返回列表
                  </button>
                  <span class="self-badge">历史核对快照 v{{ evalDetail.revision }}</span>
                  <span class="source-note">{{ formatDateTime(evalDetail.created_at) }}</span>
                </div>
                <h3>{{ evalDetail.title }}</h3>
              </div>

              <div class="detail-actions">
                <el-button
                  size="small"
                  :type="isEvalIncomplete ? 'primary' : 'default'"
                  @click="openRecheck(evalDetail)"
                >
                  {{ isEvalIncomplete ? '继续补填' : '重新核对' }}
                </el-button>
                <el-tooltip
                  :content="
                    isEvalIncomplete
                      ? '请先补全必填条件后再生成办理清单'
                      : '依据已变更，请重新核对后再生成办理清单'
                  "
                  placement="top"
                  :disabled="!evalTaskActionDisabled"
                >
                  <span class="action-btn-wrap">
                    <el-button
                      size="small"
                      :type="evalTaskActionDisabled ? 'default' : 'primary'"
                      :loading="creatingTaskFromEval"
                      :disabled="evalTaskActionDisabled"
                      @click="handleCreateTaskFromEval"
                    >
                      {{ evalTaskButtonLabel }}
                    </el-button>
                  </span>
                </el-tooltip>
                <button type="button" class="danger-link" @click="handleDeleteEvaluation">
                  删除
                </button>
                <span
                  v-if="isEvalUnsatisfied && !isEvalIncomplete"
                  class="unsatisfied-action-hint"
                >
                  当前存在未满足条件，生成清单将作为核查与后续确认清单
                </span>
              </div>
            </header>

            <div class="detail-body">
              <div v-if="isEvalIncomplete" class="incomplete-banner">
                <span>当前核对进度尚未填完，请点击「继续补填」补全必填条件后再生成办理清单。</span>
              </div>

              <div v-if="evalDetail.source_changed" class="drift-banner">
                <div class="drift-copy">
                  <strong>{{ evalDetail.source_change_notice || '依据已变更，请重新核对' }}</strong>
                  <p v-if="evalDetail.source_change_reasons.length">
                    {{ evalDetail.source_change_reasons.join('；') }}
                  </p>
                </div>
                <el-button
                  size="small"
                  type="warning"
                  @click="openRecheck(evalDetail)"
                >
                  重新核对
                </el-button>
              </div>

              <ConditionResultList
                :overall-status="evalDetail.overall_status"
                :result-summary="evalDetail.result_summary"
                :items="evalDetail.items"
                :sources="evalDetail.sources"
                :conflicts="evalDetail.conflicts"
                :advisory-notes="evalDetail.advisory_notes"
                :missing-fields="evalDetail.missing_fields"
                :disclaimer="evalDetail.disclaimer"
              />
            </div>
          </template>
        </section>
      </div>
    </template>

    <el-dialog
      v-model="createDialogVisible"
      title="新建个人事项"
      width="min(440px, 92vw)"
      :close-on-click-modal="true"
    >
      <form class="create-task-form" @submit.prevent="submitCreateTask">
        <ErrorBanner v-if="createFormError" :message="createFormError" compact />

        <label class="create-field">
          <span>事项标题 <em>*</em></span>
          <el-input
            v-model="createForm.title"
            maxlength="200"
            placeholder="例如：准备期末缓考证明材料"
          />
        </label>

        <label class="create-field">
          <span>截止时间（可选）</span>
          <input
            v-model="createForm.dueDate"
            type="date"
            class="due-input is-full"
          />
        </label>

        <label class="create-field">
          <span>备注（可选）</span>
          <el-input
            v-model="createForm.note"
            type="textarea"
            :rows="3"
            maxlength="1000"
            placeholder="补充办理地点、材料清单或提醒"
          />
        </label>
      </form>

      <template #footer>
        <div class="dialog-foot">
          <el-button @click="createDialogVisible = false">取消</el-button>
          <el-button
            type="primary"
            :loading="creatingCustomTask"
            @click="submitCreateTask"
          >
            创建事项
          </el-button>
        </div>
      </template>
    </el-dialog>

    <AssistanceDrawer
      v-model="recheckDrawerVisible"
      :rule-key="recheckRuleKey"
      :qa-record-id="recheckQaRecordId"
      :initial-inputs="recheckInitialInputs"
      @saved="handleRecheckSaved"
      @task-created="handleRecheckTaskCreated"
      @navigate-source="handleRecheckNavigateSource"
    />
  </section>
</template>

<style scoped>
.tasks-page {
  padding-top: 18px;
}

.tasks-topbar {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 14px;
}

.topbar-copy {
  display: flex;
  gap: 10px;
  align-items: center;
}

.topbar-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  max-width: 100%;
}

.topbar-copy h2 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 22px;
  font-weight: 600;
}

.self-badge {
  padding: 2px 9px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.12);
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
}

.loading-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 24px;
}

.error-panel {
  padding: 22px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 13.5px;
}

.empty-box {
  padding: 36px 24px;
  text-align: center;
}

.empty-box strong {
  display: block;
  margin-bottom: 6px;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 17px;
}

.empty-box p {
  margin: 0;
  color: var(--ink-faint);
  font-size: 13.5px;
}

.empty-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  justify-content: center;
  margin-top: 18px;
}

.split-layout {
  display: grid;
  grid-template-columns: minmax(250px, 0.72fr) minmax(0, 1.28fr);
  gap: 14px;
  align-items: start;
}

.list-pane,
.detail-pane {
  overflow: hidden;
  scroll-margin-top: calc(var(--nav-height) + 12px);
}

.pane-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 13px 16px;
  background: linear-gradient(180deg, #fff, #faf8f2);
  border-bottom: 1px solid var(--line);
  font-size: 13px;
}

.pane-head span:first-child {
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-weight: 600;
}

.pane-head span:last-child {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
}

.pane-body {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 6px;
}

.list-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  width: 100%;
  padding: 11px 12px;
  text-align: left;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 11px;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.list-item:hover {
  background: var(--surface-hover);
}

.list-item.active {
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.18);
}

.item-top {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  justify-content: space-between;
}

.item-top strong {
  color: var(--ink);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.45;
}

.item-source {
  color: var(--ink-faint);
  font-size: 11.5px;
  line-height: 1.4;
}

.mini-status {
  flex: 0 0 auto;
  padding: 1px 8px;
  color: var(--indigo);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 11.5px;
}

.mini-status.is-satisfied {
  color: var(--moss);
  background: var(--success-faint);
}

.mini-status.is-unsatisfied {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
}

.mini-status.is-needs_review {
  color: var(--amber);
  background: var(--amber-faint);
}

.item-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 10px;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 11.5px;
}

.changed-tag {
  color: var(--cinnabar);
  font-family: var(--font-sans);
  font-weight: 600;
}

.detail-head {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: flex-start;
  justify-content: space-between;
  padding: 20px 22px 16px;
  border-bottom: 1px solid var(--line);
}

.detail-kicker-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 6px;
}

.source-note {
  color: var(--ink-faint);
  font-size: 12px;
}

.detail-head h3 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 20px;
  font-weight: 600;
}

.task-source-list {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 8px;
}

.task-source-chip {
  max-width: 100%;
  padding: 2px 7px;
  color: var(--indigo);
  line-height: 1.4;
  white-space: normal;
  word-break: break-word;
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.08);
  border-radius: 5px;
  font-size: 12px;
  text-decoration: none;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.task-source-chip.is-notice {
  color: var(--moss);
  background: var(--success-faint);
  border-color: rgba(47, 125, 91, 0.1);
}

.task-source-chip:hover {
  color: #fff;
  background: var(--indigo);
}

.task-source-chip.is-notice:hover {
  background: var(--moss);
}

.detail-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
}

.action-btn-wrap {
  display: inline-flex;
}

.unsatisfied-action-hint {
  flex: 1 0 100%;
  color: var(--amber);
  font-size: 12px;
  line-height: 1.5;
  text-align: right;
}

.incomplete-banner {
  padding: 10px 14px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.16);
  border-radius: 10px;
  font-size: 13px;
  line-height: 1.55;
}

.danger-link {
  padding: 4px 8px;
  color: var(--cinnabar);
  background: transparent;
  border: 0;
  border-radius: 6px;
  font-size: 13px;
  cursor: pointer;
}

.danger-link:hover {
  background: var(--cinnabar-faint);
}

.detail-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 18px 22px 24px;
}

.progress-box {
  padding: 12px 14px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 12px;
}

.progress-label {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
  font-size: 13px;
}

.progress-label span {
  color: var(--ink-soft);
}

.progress-label strong {
  color: var(--indigo);
  font-family: var(--font-mono);
  font-size: 12.5px;
}

.progress-track {
  height: 7px;
  overflow: hidden;
  background: rgba(16, 24, 40, 0.08);
  border-radius: 999px;
}

.progress-fill {
  display: block;
  height: 100%;
  background: var(--indigo);
  border-radius: 999px;
  transition: width var(--dur) var(--ease);
}

.task-summary {
  margin: 0;
  color: var(--ink-soft);
  font-size: 13.5px;
  line-height: 1.65;
}

.checklist {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 0;
  margin: 0;
  list-style: none;
}

.check-row {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 11px 13px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.check-row.is-done {
  background: var(--paper);
}

.check-label {
  display: flex;
  gap: 9px;
  align-items: flex-start;
  cursor: pointer;
}

.check-label input {
  flex: 0 0 auto;
  width: 16px;
  height: 16px;
  margin-top: 3px;
  accent-color: var(--indigo);
  cursor: pointer;
}

.check-type {
  flex: 0 0 auto;
  padding: 1px 7px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
}

.check-text {
  color: var(--ink);
  font-size: 13.5px;
  line-height: 1.55;
}

.check-row.is-done .check-text {
  color: var(--ink-faint);
  text-decoration: line-through;
}

.req-mark {
  margin-left: 6px;
  color: var(--cinnabar);
  font-size: 11.5px;
  font-style: normal;
  font-weight: 600;
}

.snapshot-notes {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 4px;
}

.snapshot-notes h4 {
  margin: 0;
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 14px;
  font-weight: 600;
}

.snapshot-note {
  padding: 10px 12px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.snapshot-note strong {
  display: block;
  margin-bottom: 3px;
  color: var(--ink);
  font-size: 13px;
}

.snapshot-note p {
  margin: 0;
  color: var(--ink-soft);
  font-size: 12.5px;
  line-height: 1.6;
}

.drift-banner {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
  padding: 12px 14px;
  background: var(--cinnabar-faint);
  border: 1px solid rgba(178, 58, 43, 0.28);
  border-radius: 12px;
}

.drift-copy strong {
  display: block;
  color: var(--cinnabar);
  font-size: 13.5px;
}

.drift-copy p {
  margin: 4px 0 0;
  color: var(--ink-soft);
  font-size: 12.5px;
  line-height: 1.55;
}

.due-badge {
  color: var(--indigo);
  font-weight: 500;
}

.due-badge.is-overdue {
  color: var(--cinnabar);
}

.detail-error-banner {
  margin: 18px;
}

.mobile-back-btn {
  display: none;
  padding: 2px 9px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.14);
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.due-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 12px;
  align-items: center;
  padding: 9px 12px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.due-editor {
  display: inline-flex;
  gap: 8px;
  align-items: center;
  color: var(--ink-soft);
  font-size: 13px;
  font-weight: 500;
}

.due-input {
  height: 30px;
  padding: 0 9px;
  color: var(--ink);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  font-family: var(--font-mono);
  font-size: 12.5px;
}

.due-input.is-full {
  width: 100%;
  height: 36px;
}

.due-text {
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 12.5px;
}

.due-text.is-overdue {
  color: var(--cinnabar);
  font-weight: 600;
}

.due-text.is-unset {
  color: var(--ink-muted);
  font-family: var(--font-sans);
}

.due-clear-btn {
  padding: 2px 8px;
  color: var(--ink-faint);
  background: transparent;
  border: 1px solid var(--line);
  border-radius: 6px;
  font-size: 12px;
  cursor: pointer;
}

.due-clear-btn:hover:not(:disabled) {
  color: var(--cinnabar);
  border-color: rgba(178, 58, 43, 0.25);
}

.custom-note-box {
  padding: 10px 13px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.custom-note-box strong {
  display: block;
  margin-bottom: 3px;
  color: var(--ink-soft);
  font-size: 12.5px;
}

.custom-note-box p {
  margin: 0;
  color: var(--ink);
  font-size: 13.5px;
  line-height: 1.65;
  white-space: pre-wrap;
}

.create-task-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.create-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.create-field > span {
  color: var(--ink-soft);
  font-size: 13px;
  font-weight: 500;
}

.create-field em {
  color: var(--cinnabar);
  font-style: normal;
}

.dialog-foot {
  display: flex;
  gap: 8px;
  justify-content: flex-end;
}

@media (max-width: 860px) {
  .split-layout {
    grid-template-columns: 1fr;
  }

  .mobile-back-btn {
    display: inline-flex;
    align-items: center;
  }

  .detail-head,
  .detail-body {
    padding-left: 16px;
    padding-right: 16px;
  }

  .unsatisfied-action-hint {
    text-align: left;
  }
}
</style>
