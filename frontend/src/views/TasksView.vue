<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  computed,
  nextTick,
  onActivated,
  onBeforeUnmount,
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
import type {
  CustomTaskItemInput,
  PersonalTask,
  PersonalTaskItem,
  TaskItemType,
  TaskStatus,
} from '@/api/tasks'
import AssistanceDrawer from '@/components/assistance/AssistanceDrawer.vue'
import CitationEvidence from '@/components/assistance/CitationEvidence.vue'
import ConditionResultList from '@/components/assistance/ConditionResultList.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import { useBeforeUnloadGuard } from '@/composables/useBeforeUnloadGuard'
import { useSlidingIndicator } from '@/composables/useSlidingIndicator'
import { useAssistanceStore } from '@/stores/assistance'
import { useAuthStore } from '@/stores/auth'
import { useFreshnessStore } from '@/stores/freshness'
import { errorMessage, formatDate, formatDateTime } from '@/utils/display'

defineOptions({ name: 'TasksView' })

type EntryFilter = 'all' | 'tasks' | 'evaluations'
type TaskDetailMode = 'checklist' | 'report'

interface UnifiedEntry {
  key: string
  kind: 'task' | 'evaluation'
  id: number
  title: string
  updatedAt: string
  task: PersonalTask | null
  evaluation: EvaluationSummaryItem | null
}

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

const tasks = ref<PersonalTask[]>([])
const tasksLoading = ref(true)
const tasksError = ref('')
const evaluations = ref<EvaluationSummaryItem[]>([])
const evaluationsLoading = ref(true)
const evaluationsError = ref('')
const scenarios = ref<ScenarioCatalogItem[]>([])

const entryFilter = ref<EntryFilter>('all')
const activeEntryKey = ref<string | null>(null)
const taskDetailMode = ref<TaskDetailMode>('checklist')
const updatingTaskStatus = ref(false)
const updatingTaskDue = ref(false)
const togglingItemIds = ref<Set<number>>(new Set())

const taskListRef = ref<HTMLElement | null>(null)
const taskDetailRef = ref<HTMLElement | null>(null)
const entryFilterRef = ref<HTMLElement | null>(null)
const detailModeToggleRef = ref<HTMLElement | null>(null)
const poppingItemIds = ref<Set<number>>(new Set())
const popTimers = new Map<number, number>()

interface CreateDraftItem {
  tempId: number
  label: string
  itemType: TaskItemType
  required: boolean
}

interface CreateTaskTemplate {
  key: string
  mark: string
  label: string
  hint: string
  title: string
  items: Array<{
    label: string
    itemType: TaskItemType
    required: boolean
  }>
}

const MAX_CREATE_ITEMS = 20

const CREATE_TASK_TEMPLATES: CreateTaskTemplate[] = [
  {
    key: 'materials',
    mark: '材',
    label: '准备材料提交',
    hint: '材料清单 + 提交与跟进',
    title: '准备材料并提交申请',
    items: [
      {
        label: '核对所需证明材料，确认原件与复印件要求',
        itemType: 'material',
        required: true,
      },
      {
        label: '准备并填写申请表及相关证明材料',
        itemType: 'material',
        required: true,
      },
      { label: '向学院（部门）提交申请材料', itemType: 'step', required: true },
      { label: '确认受理进度与后续通知', itemType: 'verify', required: false },
    ],
  },
  {
    key: 'exam',
    mark: '考',
    label: '课程/考试手续',
    hint: '教务系统申请 + 学院确认',
    title: '办理课程/考试相关手续',
    items: [
      {
        label: '确认课程/考试手续的办理条件与时间节点',
        itemType: 'verify',
        required: true,
      },
      {
        label: '准备缓考、补考或免修等所需证明材料',
        itemType: 'material',
        required: true,
      },
      { label: '登录教务系统提交申请', itemType: 'step', required: true },
      {
        label: '联系任课教师或学院教学办确认安排',
        itemType: 'step',
        required: true,
      },
      { label: '查看审核结果与考试安排', itemType: 'verify', required: false },
    ],
  },
  {
    key: 'certificate',
    mark: '章',
    label: '证明/盖章办理',
    hint: '材料准备 + 打印盖章',
    title: '办理证明或盖章手续',
    items: [
      { label: '确认需要的证明类型与盖章单位', itemType: 'verify', required: true },
      {
        label: '准备成绩单、在读证明等材料',
        itemType: 'material',
        required: true,
      },
      {
        label: '前往自助打印机或办理窗口提交',
        itemType: 'step',
        required: true,
      },
      {
        label: '核对盖章信息并确认领取方式',
        itemType: 'verify',
        required: false,
      },
    ],
  },
  {
    key: 'award',
    mark: '奖',
    label: '奖助/评优申请',
    hint: '申请表 + 佐证 + 公示节点',
    title: '准备奖助或评优申请',
    items: [
      {
        label: '阅读当年评审通知，核对申请条件',
        itemType: 'verify',
        required: true,
      },
      {
        label: '填写申请表并准备成绩、获奖等佐证材料',
        itemType: 'material',
        required: true,
      },
      { label: '在规定时间内向学院提交申请', itemType: 'step', required: true },
      {
        label: '关注学院及学校公示，按时反馈异议',
        itemType: 'verify',
        required: false,
      },
    ],
  },
]

const taskItemTypeOptions = (
  Object.keys(TASK_ITEM_TYPE_LABELS) as TaskItemType[]
).map((value) => ({ value, label: TASK_ITEM_TYPE_LABELS[value] }))

const createDialogVisible = ref(false)
const creatingCustomTask = ref(false)
const createFormError = ref('')
const createForm = reactive<{
  title: string
  dueDate: string
  note: string
  items: CreateDraftItem[]
}>({
  title: '',
  dueDate: '',
  note: '',
  items: [],
})
const quickDueOptions = ref<Array<{ value: string; label: string }>>([])
let nextDraftItemId = 1
const subitemInputRefs = new Map<number, HTMLInputElement>()

const evalDetail = ref<EvaluationDetailResponse | null>(null)
const evalDetailLoading = ref(false)
const evalDetailError = ref('')
const creatingTaskFromEval = ref(false)

const recheckDrawerVisible = ref(false)
const recheckRuleKey = ref<string | null>(null)
const recheckQaRecordId = ref<number | null>(null)
const recheckInitialInputs = ref<Record<string, unknown> | null>(null)
const recheckTaskId = ref<number | null>(null)
const openingTaskRecheckId = ref<number | null>(null)

let workspaceSeq = 0
let evalDetailSeq = 0
let recheckFlowSeq = 0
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

const linkedEvalIds = computed(() => {
  const ids = new Set<number>()
  for (const task of tasks.value) {
    if (task.source_evaluation_id !== null) {
      ids.add(task.source_evaluation_id)
    }
  }
  return ids
})

// 未被任何办理事项关联的核对报告，才作为独立「仅核对」条目出现。
const standaloneEvaluations = computed(() =>
  evaluations.value.filter((item) => !linkedEvalIds.value.has(item.id)),
)

const unifiedEntries = computed<UnifiedEntry[]>(() => {
  const entries: UnifiedEntry[] = [
    ...tasks.value.map<UnifiedEntry>((task) => ({
      key: `task-${task.id}`,
      kind: 'task',
      id: task.id,
      title: task.process_name,
      updatedAt: task.updated_at,
      task,
      evaluation: null,
    })),
    ...standaloneEvaluations.value.map<UnifiedEntry>((evaluation) => ({
      key: `eval-${evaluation.id}`,
      kind: 'evaluation',
      id: evaluation.id,
      title: evaluation.title,
      updatedAt: evaluation.created_at,
      task: null,
      evaluation,
    })),
  ]
  return entries.sort((a, b) => {
    const aMs = new Date(a.updatedAt).getTime()
    const bMs = new Date(b.updatedAt).getTime()
    const safeA = Number.isNaN(aMs) ? 0 : aMs
    const safeB = Number.isNaN(bMs) ? 0 : bMs
    if (safeA !== safeB) {
      return safeB - safeA
    }
    return b.id - a.id
  })
})

const hasBothEntryTypes = computed(
  () => tasks.value.length > 0 && standaloneEvaluations.value.length > 0,
)

const filterOptions = computed(() => [
  { value: 'all' as const, label: '全部', count: unifiedEntries.value.length },
  { value: 'tasks' as const, label: '办理清单', count: tasks.value.length },
  {
    value: 'evaluations' as const,
    label: '待完善核对',
    count: standaloneEvaluations.value.length,
  },
])

const filteredEntries = computed(() => {
  if (entryFilter.value === 'tasks') {
    return unifiedEntries.value.filter((entry) => entry.kind === 'task')
  }
  if (entryFilter.value === 'evaluations') {
    return unifiedEntries.value.filter((entry) => entry.kind === 'evaluation')
  }
  return unifiedEntries.value
})

const activeEntry = computed(
  () =>
    unifiedEntries.value.find((entry) => entry.key === activeEntryKey.value) ??
    null,
)

const activeTask = computed<PersonalTask | null>(() => activeEntry.value?.task ?? null)
const activeTaskId = computed(() => activeTask.value?.id ?? null)

const { indicatorStyle: entryFilterIndicatorStyle } = useSlidingIndicator(
  entryFilterRef,
  () => [
    entryFilter.value,
    hasBothEntryTypes.value,
    filterOptions.value.map((option) => `${option.value}:${option.count}`).join('|'),
  ],
  { scrollIntoView: true },
)

const { indicatorStyle: detailModeIndicatorStyle } = useSlidingIndicator(
  detailModeToggleRef,
  () => [
    taskDetailMode.value,
    activeTask.value?.id ?? null,
    activeTask.value?.source_evaluation_id ?? null,
  ],
  { scrollIntoView: false },
)

const currentEvalId = computed<number | null>(() => {
  const entry = activeEntry.value
  if (!entry) {
    return null
  }
  if (entry.kind === 'evaluation') {
    return entry.id
  }
  if (taskDetailMode.value === 'report') {
    return entry.task?.source_evaluation_id ?? null
  }
  return null
})

const workspaceError = computed(() =>
  [tasksError.value, evaluationsError.value].filter(Boolean).join('；'),
)

const showInitialLoading = computed(
  () =>
    (tasksLoading.value || evaluationsLoading.value) &&
    unifiedEntries.value.length === 0,
)

const isEvalIncomplete = computed(() => Boolean(evalDetail.value?.is_draft))

const linkedTaskForEval = computed(() => {
  const evaluationId = evalDetail.value?.id
  if (!evaluationId) {
    return null
  }
  return (
    tasks.value.find((task) => task.source_evaluation_id === evaluationId) ?? null
  )
})

const isEvalSourceBlocked = computed(
  () => Boolean(evalDetail.value?.source_changed) && !linkedTaskForEval.value,
)

const isEvalUnsatisfied = computed(
  () => evalDetail.value?.overall_status === 'unsatisfied',
)

const evalTaskButtonLabel = computed(() =>
  isEvalUnsatisfied.value ? '转为核查清单' : '转为办理清单',
)

const evalTaskActionDisabled = computed(
  () => isEvalIncomplete.value || isEvalSourceBlocked.value,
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

function evaluationSourceLabel(ev: EvaluationSummaryItem): string {
  if (ev.is_draft) {
    return '仅核对 · 待补填'
  }
  if (ev.source_changed) {
    return '仅核对 · 依据已变更'
  }
  return ev.overall_status === 'unsatisfied'
    ? '仅核对 · 可转为核查清单'
    : '仅核对 · 可转为办理清单'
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

const progressPercent = computed(() => {
  const progress = activeTask.value?.progress
  if (!progress || !progress.total) {
    return 0
  }
  return Math.round((progress.done / progress.total) * 100)
})

const progressSummary = computed(() => {
  const progress = activeTask.value?.progress
  if (!progress) {
    return ''
  }
  if (progress.required_total < progress.total) {
    return `已完成 ${progress.done}/${progress.total}（其中必办 ${progress.required_done}/${progress.required_total}）`
  }
  return `已完成 ${progress.done}/${progress.total}`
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

function routeSection(): 'tasks' | 'evaluations' | null {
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

function findEntryByTaskId(taskId: number): UnifiedEntry | null {
  return (
    unifiedEntries.value.find(
      (entry) => entry.kind === 'task' && entry.id === taskId,
    ) ?? null
  )
}

function findEntryByEvalId(
  evalId: number,
): { entry: UnifiedEntry; mode: TaskDetailMode } | null {
  const direct = unifiedEntries.value.find(
    (entry) => entry.kind === 'evaluation' && entry.id === evalId,
  )
  if (direct) {
    return { entry: direct, mode: 'report' }
  }
  const linked = unifiedEntries.value.find(
    (entry) =>
      entry.kind === 'task' && entry.task?.source_evaluation_id === evalId,
  )
  if (linked) {
    return { entry: linked, mode: 'report' }
  }
  return null
}

function reconcileSelection(preferredKey?: string | null): void {
  const visibleKeys = new Set(filteredEntries.value.map((entry) => entry.key))
  const previousKey = activeEntryKey.value
  let targetKey: string | null = null
  let targetMode: TaskDetailMode | null = null

  if (preferredKey && visibleKeys.has(preferredKey)) {
    targetKey = preferredKey
  } else if (previousKey && visibleKeys.has(previousKey)) {
    targetKey = previousKey
  } else {
    const targetTaskId = routeTaskId()
    if (targetTaskId !== null) {
      const taskEntry = findEntryByTaskId(targetTaskId)
      if (taskEntry && visibleKeys.has(taskEntry.key)) {
        targetKey = taskEntry.key
      }
    }
    if (targetKey === null) {
      const targetEvalId = routeEvalId()
      if (targetEvalId !== null) {
        const match = findEntryByEvalId(targetEvalId)
        if (match && visibleKeys.has(match.entry.key)) {
          targetKey = match.entry.key
          targetMode = match.mode
        }
      }
    }
    if (targetKey === null && routeSection() === 'evaluations') {
      const firstEval = filteredEntries.value.find(
        (entry) => entry.kind === 'evaluation',
      )
      if (firstEval) {
        targetKey = firstEval.key
      }
    }
    if (targetKey === null) {
      targetKey = filteredEntries.value[0]?.key ?? null
    }
  }

  activeEntryKey.value = targetKey
  const entry = targetKey
    ? unifiedEntries.value.find((item) => item.key === targetKey) ?? null
    : null
  if (!entry) {
    taskDetailMode.value = 'checklist'
    return
  }
  if (entry.kind === 'evaluation') {
    taskDetailMode.value = 'report'
    return
  }
  if (!entry.task?.source_evaluation_id) {
    taskDetailMode.value = 'checklist'
    return
  }
  if (targetMode === 'report') {
    taskDetailMode.value = 'report'
    return
  }
  if (targetKey !== previousKey) {
    taskDetailMode.value = 'checklist'
  }
}

function syncRouteQuery(): void {
  if (route.name !== 'tasks') {
    return
  }
  const entry = activeEntry.value
  const nextTask = entry?.kind === 'task' ? String(entry.id) : undefined
  const nextEval = entry?.kind === 'evaluation' ? String(entry.id) : undefined
  const currentTab = readRouteString(route.query.tab) || undefined
  const currentTask = readRouteString(route.query.task) || undefined
  const currentEval = readRouteString(route.query.eval) || undefined
  if (
    currentTab === undefined &&
    currentTask === nextTask &&
    currentEval === nextEval
  ) {
    return
  }

  const nextQuery = { ...route.query }
  delete nextQuery.tab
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

async function applyRouteTaskSelection(taskId: number): Promise<void> {
  let entry = findEntryByTaskId(taskId)
  if (!entry) {
    await loadWorkspace(true)
    entry = findEntryByTaskId(taskId)
  }
  if (entry) {
    if (!filteredEntries.value.some((item) => item.key === entry.key)) {
      entryFilter.value = 'all'
    }
    activeEntryKey.value = entry.key
    taskDetailMode.value = 'checklist'
    reconcileSelection(entry.key)
  }
  syncRouteQuery()
}

async function applyRouteEvalSelection(evalId: number): Promise<void> {
  let match = findEntryByEvalId(evalId)
  if (!match) {
    await loadWorkspace(true)
    match = findEntryByEvalId(evalId)
  }
  if (match) {
    if (!filteredEntries.value.some((item) => item.key === match.entry.key)) {
      entryFilter.value = 'all'
    }
    activeEntryKey.value = match.entry.key
    taskDetailMode.value = match.mode
    reconcileSelection(match.entry.key)
  }
  syncRouteQuery()
}

function applyRouteQuerySelection(): void {
  if (tasksLoading.value || evaluationsLoading.value) {
    return
  }
  const targetTaskId = routeTaskId()
  if (targetTaskId !== null) {
    void applyRouteTaskSelection(targetTaskId)
    return
  }
  const targetEvalId = routeEvalId()
  if (targetEvalId !== null) {
    void applyRouteEvalSelection(targetEvalId)
    return
  }
  if (routeSection() !== null || Object.keys(route.query).length === 0) {
    reconcileSelection()
    syncRouteQuery()
  }
}

onMounted(() => {
  if (!auth.isAuthenticated || auth.loggingOut) {
    tasksLoading.value = false
    evaluationsLoading.value = false
    return
  }
  void loadScenarios()
  void loadWorkspace(false)
})

onDeactivated(() => {
  viewActive = false
})

onBeforeUnmount(() => {
  for (const timer of popTimers.values()) {
    window.clearTimeout(timer)
  }
  popTimers.clear()
})

onActivated(() => {
  if (!auth.isAuthenticated || auth.loggingOut) {
    viewActive = true
    return
  }
  if (route.name === 'tasks') {
    const pending = assistance.consumePendingRestore('tasks')
    if (pending) {
      recheckTaskId.value = pending.updateTaskId ?? null
      recheckRuleKey.value = pending.ruleKey
      recheckQaRecordId.value = pending.qaRecordId
      recheckInitialInputs.value = pending.initialInputs
      recheckDrawerVisible.value = true
    } else {
      applyRouteQuerySelection()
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
    void loadWorkspace(true)
  }
  viewActive = true
})

watch(
  () => [route.query.tab, route.query.task, route.query.eval],
  () => {
    if (!viewActive || route.name !== 'tasks') {
      return
    }
    const targetTaskId = routeTaskId()
    if (targetTaskId !== null) {
      if (
        activeEntry.value?.kind === 'task' &&
        activeEntry.value.id === targetTaskId
      ) {
        return
      }
      void applyRouteTaskSelection(targetTaskId)
      return
    }
    const targetEvalId = routeEvalId()
    if (targetEvalId !== null) {
      const directEvalActive =
        activeEntry.value?.kind === 'evaluation' &&
        activeEntry.value.id === targetEvalId
      const linkedTaskActive =
        activeEntry.value?.kind === 'task' &&
        activeEntry.value.task?.source_evaluation_id === targetEvalId
      if (directEvalActive || linkedTaskActive) {
        return
      }
      void applyRouteEvalSelection(targetEvalId)
      return
    }
    if (routeSection() !== null || Object.keys(route.query).length === 0) {
      reconcileSelection()
      syncRouteQuery()
    }
  },
)

watch(currentEvalId, (id) => {
  if (id === null) {
    evalDetailSeq += 1
    evalDetail.value = null
    evalDetailLoading.value = false
    evalDetailError.value = ''
    return
  }
  void loadEvaluationDetail(id)
}, { immediate: true })

watch(hasBothEntryTypes, (both) => {
  if (!both && entryFilter.value !== 'all') {
    entryFilter.value = 'all'
    reconcileSelection()
    syncRouteQuery()
  }
})

watch(activeEntry, (entry) => {
  if (!entry) {
    taskDetailMode.value = 'checklist'
    return
  }
  if (entry.kind === 'evaluation') {
    taskDetailMode.value = 'report'
    return
  }
  if (!entry.task?.source_evaluation_id) {
    taskDetailMode.value = 'checklist'
  }
})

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

async function loadWorkspace(silent = false): Promise<void> {
  const seq = ++workspaceSeq
  if (!silent) {
    tasksLoading.value = true
    evaluationsLoading.value = true
    tasksError.value = ''
    evaluationsError.value = ''
  }
  const [tasksResult, evaluationsResult] = await Promise.allSettled([
    listTasks(),
    listEvaluations(),
  ])
  if (seq !== workspaceSeq) {
    return
  }
  if (tasksResult.status === 'fulfilled') {
    tasks.value = tasksResult.value
    tasksError.value = ''
  } else if (!silent) {
    tasksError.value = errorMessage(tasksResult.reason, '个人办理清单加载失败')
  }
  if (evaluationsResult.status === 'fulfilled') {
    evaluations.value = evaluationsResult.value
    evaluationsError.value = ''
  } else if (!silent) {
    evaluationsError.value = errorMessage(
      evaluationsResult.reason,
      '历史核对记录加载失败',
    )
  }
  tasksLoading.value = false
  evaluationsLoading.value = false
  reconcileSelection()
  syncRouteQuery()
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

function changeEntryFilter(value: EntryFilter): void {
  entryFilter.value = value
  reconcileSelection()
  syncRouteQuery()
}

function selectEntry(entry: UnifiedEntry): void {
  const sameEntry = activeEntryKey.value === entry.key
  activeEntryKey.value = entry.key
  if (!sameEntry) {
    taskDetailMode.value = entry.kind === 'evaluation' ? 'report' : 'checklist'
  }
  syncRouteQuery()
  if (window.matchMedia('(max-width: 860px)').matches) {
    void nextTick(() => {
      taskDetailRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
  }
}

function setTaskDetailMode(mode: TaskDetailMode): void {
  if (mode === 'report' && !activeTask.value?.source_evaluation_id) {
    return
  }
  taskDetailMode.value = mode
}

function scrollBackToList(): void {
  taskListRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

function nextTaskRequestSeq(taskId: number): number {
  const next = (taskRequestSeqs.get(taskId) ?? 0) + 1
  taskRequestSeqs.set(taskId, next)
  return next
}

function isLatestTaskResponse(taskId: number, seq: number): boolean {
  return taskRequestSeqs.get(taskId) === seq
}

function replaceTaskInList(updated: PersonalTask): void {
  const idx = tasks.value.findIndex((t) => t.id === updated.id)
  if (idx >= 0) {
    tasks.value[idx] = updated
  } else {
    tasks.value.unshift(updated)
  }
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

function triggerCheckPop(itemId: number): void {
  const existingTimer = popTimers.get(itemId)
  if (existingTimer !== undefined) {
    window.clearTimeout(existingTimer)
  }
  poppingItemIds.value = new Set(poppingItemIds.value).add(itemId)
  const timer = window.setTimeout(() => {
    popTimers.delete(itemId)
    const next = new Set(poppingItemIds.value)
    next.delete(itemId)
    poppingItemIds.value = next
  }, 360)
  popTimers.set(itemId, timer)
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
      triggerCheckPop(item.id)
    }
  } catch (error) {
    ElMessage.error(errorMessage(error, '保存清单进度失败'))
  } finally {
    const next = new Set(togglingItemIds.value)
    next.delete(item.id)
    togglingItemIds.value = next
  }
}

async function handleDeleteTask(): Promise<void> {
  const task = activeTask.value
  if (!task) {
    return
  }
  const linkedEvaluationId = task.source_evaluation_id
  const confirmMessage = linkedEvaluationId
    ? `确认删除办理事项「${task.process_name}」？关联的核对报告也会一并删除，且不可恢复。`
    : `确认删除办理事项「${task.process_name}」？删除后不可恢复。`
  try {
    await ElMessageBox.confirm(confirmMessage, '删除个人事项', {
      confirmButtonText: '删除',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return
  }
  try {
    await deleteTask(task.id, {
      deleteEvaluation: linkedEvaluationId !== null,
    })
    tasks.value = tasks.value.filter((item) => item.id !== task.id)
    if (linkedEvaluationId !== null) {
      evaluations.value = evaluations.value.filter(
        (item) => item.id !== linkedEvaluationId,
      )
    }
    freshness.bumpTasks()
    reconcileSelection()
    syncRouteQuery()
    ElMessage.success('已删除个人办理事项')
  } catch (error) {
    ElMessage.error(errorMessage(error, '删除办理事项失败'))
  }
}

async function handleCreateTaskFromEval(): Promise<void> {
  const detail = evalDetail.value
  if (!detail || creatingTaskFromEval.value) {
    return
  }
  const isUnsatisfied = detail.overall_status === 'unsatisfied'
  creatingTaskFromEval.value = true
  try {
    const task = await createTask({ source_evaluation_id: detail.id })
    freshness.bumpTasks()
    replaceTaskInList(task)
    const nextKey = `task-${task.id}`
    if (!filteredEntries.value.some((entry) => entry.key === nextKey)) {
      entryFilter.value = 'all'
    }
    activeEntryKey.value = nextKey
    taskDetailMode.value = 'checklist'
    reconcileSelection(nextKey)
    syncRouteQuery()
    ElMessage.success(
      isUnsatisfied
        ? '已转为核查清单并定位到我的事项'
        : '已转为办理清单并定位到我的事项',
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
    reconcileSelection()
    syncRouteQuery()
    ElMessage.success('已删除核对报告')
  } catch (error) {
    ElMessage.error(errorMessage(error, '删除核对报告失败'))
  }
}

function openRecheck(
  detail: EvaluationDetailResponse,
  taskId: number | null = null,
): void {
  assistance.clearPendingRestore()
  recheckTaskId.value = taskId
  recheckRuleKey.value = detail.rule_key
  recheckInitialInputs.value = { ...detail.input_json }
  recheckQaRecordId.value = detail.qa_record_id ?? null
  recheckDrawerVisible.value = true
}

async function openTaskRecheck(task: PersonalTask): Promise<void> {
  const evaluationId = task.source_evaluation_id
  if (!evaluationId || openingTaskRecheckId.value !== null) {
    return
  }
  openingTaskRecheckId.value = task.id
  try {
    const detail =
      evalDetail.value?.id === evaluationId
        ? evalDetail.value
        : await getEvaluation(evaluationId)
    openRecheck(detail, task.id)
  } catch (error) {
    ElMessage.error(errorMessage(error, '加载上次核对信息失败'))
  } finally {
    openingTaskRecheckId.value = null
  }
}

function openTaskAssistance(ruleKey: string): void {
  assistance.clearPendingRestore()
  recheckTaskId.value = activeTask.value?.id ?? null
  recheckRuleKey.value = ruleKey
  recheckInitialInputs.value = null
  recheckQaRecordId.value = null
  recheckDrawerVisible.value = true
}

async function handleRecheckSaved(detail: EvaluationDetailResponse): Promise<void> {
  const flowSeq = ++recheckFlowSeq
  const targetTaskId = recheckTaskId.value
  evalDetail.value = detail
  await loadWorkspace(true)
  if (flowSeq !== recheckFlowSeq) {
    return
  }
  if (targetTaskId !== null) {
    const entry = findEntryByTaskId(targetTaskId)
    if (entry) {
      if (!filteredEntries.value.some((item) => item.key === entry.key)) {
        entryFilter.value = 'all'
      }
      activeEntryKey.value = entry.key
      taskDetailMode.value = detail.is_draft ? 'checklist' : 'report'
      reconcileSelection(entry.key)
    }
  } else {
    const match = findEntryByEvalId(detail.id)
    if (match) {
      if (!filteredEntries.value.some((item) => item.key === match.entry.key)) {
        entryFilter.value = 'all'
      }
      activeEntryKey.value = match.entry.key
      taskDetailMode.value = match.mode
      reconcileSelection(match.entry.key)
    }
  }
  syncRouteQuery()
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
    updateTaskId: recheckTaskId.value,
  })
}

function handleRecheckTaskCreated(task: PersonalTask): void {
  recheckFlowSeq += 1
  freshness.bumpTasks()
  const previousTask = tasks.value.find((item) => item.id === task.id) ?? null
  const replacedEvaluationId =
    previousTask &&
    previousTask.source_evaluation_id !== null &&
    previousTask.source_evaluation_id !== task.source_evaluation_id
      ? previousTask.source_evaluation_id
      : null
  replaceTaskInList(task)
  // 后端已删除被替代的旧核对报告，先本地移除避免其作为独立「仅核对」条目闪现
  if (replacedEvaluationId !== null) {
    evaluations.value = evaluations.value.filter(
      (item) => item.id !== replacedEvaluationId,
    )
  }
  const nextKey = `task-${task.id}`
  if (!filteredEntries.value.some((entry) => entry.key === nextKey)) {
    entryFilter.value = 'all'
  }
  activeEntryKey.value = nextKey
  taskDetailMode.value = 'checklist'
  recheckDrawerVisible.value = false
  reconcileSelection(nextKey)
  syncRouteQuery()
  void loadWorkspace(true).then(() => {
    const entry = findEntryByTaskId(task.id)
    if (entry) {
      if (!filteredEntries.value.some((item) => item.key === entry.key)) {
        entryFilter.value = 'all'
      }
      activeEntryKey.value = entry.key
      reconcileSelection(entry.key)
      syncRouteQuery()
    }
  })
}

function handleReportRecheck(): void {
  if (activeEntry.value?.kind === 'task' && activeTask.value) {
    void openTaskRecheck(activeTask.value)
    return
  }
  if (evalDetail.value) {
    openRecheck(evalDetail.value)
  }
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

function makeDraftItem(
  init: Partial<{ label: string; itemType: TaskItemType; required: boolean }> = {},
): CreateDraftItem {
  return {
    tempId: nextDraftItemId++,
    label: init.label ?? '',
    itemType: init.itemType ?? 'step',
    required: init.required ?? true,
  }
}

function toDateInputString(date: Date): string {
  const year = date.getFullYear()
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

function buildQuickDueOptions(): Array<{ value: string; label: string }> {
  const today = new Date()
  const threeDays = new Date(
    today.getFullYear(),
    today.getMonth(),
    today.getDate() + 3,
  )
  const friday = new Date(today.getFullYear(), today.getMonth(), today.getDate())
  const weekday = friday.getDay()
  friday.setDate(friday.getDate() + ((5 - weekday + 7) % 7))
  const oneWeek = new Date(
    today.getFullYear(),
    today.getMonth(),
    today.getDate() + 7,
  )
  return [
    { label: '3天后', value: toDateInputString(threeDays) },
    { label: '本周五', value: toDateInputString(friday) },
    { label: '1周后', value: toDateInputString(oneWeek) },
  ]
}

function openCreateDialog(): void {
  createForm.title = ''
  createForm.dueDate = ''
  createForm.note = ''
  createForm.items = [makeDraftItem()]
  quickDueOptions.value = buildQuickDueOptions()
  createFormError.value = ''
  subitemInputRefs.clear()
  createDialogVisible.value = true
}

function applyCreateTemplate(template: CreateTaskTemplate): void {
  createForm.title = template.title
  createForm.items = template.items.map((item) => makeDraftItem(item))
  createFormError.value = ''
}

function clearCreateContent(): void {
  createForm.title = ''
  createForm.items = [makeDraftItem()]
  createFormError.value = ''
}

function applyDuePreset(value: string): void {
  createForm.dueDate = value
}

function setSubitemInputRef(tempId: number, el: unknown): void {
  if (el instanceof HTMLInputElement) {
    subitemInputRefs.set(tempId, el)
  } else {
    subitemInputRefs.delete(tempId)
  }
}

function appendSubitem(): void {
  if (createForm.items.length >= MAX_CREATE_ITEMS) {
    ElMessage.warning(`最多添加 ${MAX_CREATE_ITEMS} 个子项`)
    return
  }
  const newItem = makeDraftItem()
  createForm.items.push(newItem)
  void nextTick(() => {
    subitemInputRefs.get(newItem.tempId)?.focus()
  })
}

function addSubitemAfter(index: number): void {
  if (createForm.items.length >= MAX_CREATE_ITEMS) {
    ElMessage.warning(`最多添加 ${MAX_CREATE_ITEMS} 个子项`)
    return
  }
  const newItem = makeDraftItem()
  createForm.items.splice(index + 1, 0, newItem)
  void nextTick(() => {
    subitemInputRefs.get(newItem.tempId)?.focus()
  })
}

function removeSubitem(index: number): void {
  createForm.items.splice(index, 1)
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
  const items: CustomTaskItemInput[] = []
  for (const item of createForm.items) {
    const label = item.label.trim()
    if (!label) {
      continue
    }
    if (label.length > 200) {
      createFormError.value = '单个子项内容不能超过 200 字'
      return
    }
    items.push({
      label,
      item_type: item.itemType,
      required: item.required,
    })
  }
  if (items.length > MAX_CREATE_ITEMS) {
    createFormError.value = `最多添加 ${MAX_CREATE_ITEMS} 个子项`
    return
  }
  createFormError.value = ''
  creatingCustomTask.value = true
  try {
    const created = await createTask({
      process_name: title,
      due_at: toDueAtIso(createForm.dueDate),
      note: createForm.note.trim() || null,
      ...(items.length ? { items } : {}),
    })
    freshness.bumpTasks()
    replaceTaskInList(created)
    const nextKey = `task-${created.id}`
    if (!filteredEntries.value.some((entry) => entry.key === nextKey)) {
      entryFilter.value = 'all'
    }
    activeEntryKey.value = nextKey
    taskDetailMode.value = 'checklist'
    reconcileSelection(nextKey)
    syncRouteQuery()
    createDialogVisible.value = false
    ElMessage.success('已新建个人事项')
  } catch (error) {
    createFormError.value = errorMessage(error, '新建个人事项失败')
  } finally {
    creatingCustomTask.value = false
  }
}
</script>

<template>
  <section class="page-shell tasks-page">
    <header class="tasks-topbar">
      <div class="topbar-copy">
        <h2>我的事项</h2>
        <span class="topbar-count">共 {{ unifiedEntries.length }} 项</span>
      </div>
      <div class="topbar-actions">
        <div
          v-if="hasBothEntryTypes"
          ref="entryFilterRef"
          class="entry-filter"
          role="tablist"
          aria-label="筛选事项类型"
        >
          <span
            class="sliding-indicator entry-filter-indicator"
            :style="entryFilterIndicatorStyle"
            aria-hidden="true"
          ></span>
          <button
            v-for="option in filterOptions"
            :key="option.value"
            type="button"
            role="tab"
            :aria-selected="entryFilter === option.value"
            :class="{ active: entryFilter === option.value }"
            @click="changeEntryFilter(option.value)"
          >
            {{ option.label }}
            <span>{{ option.count }}</span>
          </button>
        </div>
        <el-button type="primary" size="small" @click="openCreateDialog">
          新建事项
        </el-button>
      </div>
    </header>

    <div v-if="showInitialLoading" class="loading-panel surface">
      <span v-for="idx in 4" :key="idx" class="skeleton-line"></span>
    </div>

    <ErrorBanner
      v-else-if="workspaceError && !unifiedEntries.length"
      class="surface"
      :message="workspaceError"
    />

    <div v-else-if="!unifiedEntries.length" class="empty-box surface">
      <strong>暂无个人事项</strong>
      <p>可从办事流程核对后生成办理清单，或手动新建待办事项；保存的核对报告也会汇总在这里。</p>
      <div class="empty-actions">
        <el-button @click="goProcesses">去办事流程核对</el-button>
        <el-button type="primary" @click="openCreateDialog">新建事项</el-button>
      </div>
    </div>

    <template v-else>
      <ErrorBanner
        v-if="workspaceError"
        class="surface workspace-banner"
        :message="workspaceError"
      />

      <div class="split-layout">
        <aside ref="taskListRef" class="list-pane surface">
          <div class="pane-head">
            <span>事项</span>
            <span>{{ filteredEntries.length }}</span>
          </div>
          <TransitionGroup name="task-list" tag="div" class="pane-body">
            <button
              v-for="entry in filteredEntries"
              :key="entry.key"
              type="button"
              class="list-item"
              :class="{ active: entry.key === activeEntryKey }"
              @click="selectEntry(entry)"
            >
              <div class="item-top">
                <strong>{{ entry.title }}</strong>
                <span
                  v-if="entry.kind === 'task' && entry.task"
                  class="mini-status"
                  :class="`is-${entry.task.status}`"
                >
                  {{ TASK_STATUS_LABELS[entry.task.status] }}
                </span>
                <span
                  v-else-if="entry.kind === 'evaluation' && entry.evaluation"
                  class="mini-status"
                  :class="`is-${entry.evaluation.overall_status}`"
                >
                  {{ OVERALL_BADGE_LABELS[entry.evaluation.overall_status] }}
                </span>
              </div>
              <div class="item-source">
                <template v-if="entry.kind === 'task' && entry.task">
                  {{ taskSourceLabel(entry.task) }}
                </template>
                <template v-else-if="entry.evaluation">
                  {{ evaluationSourceLabel(entry.evaluation) }}
                </template>
              </div>
              <div class="item-meta">
                <template v-if="entry.kind === 'task' && entry.task">
                  <span>
                    必办 {{ entry.task.progress.required_done }}/{{ entry.task.progress.required_total }}
                  </span>
                  <span
                    v-if="entry.task.due_at"
                    class="due-badge"
                    :class="{ 'is-overdue': isTaskOverdue(entry.task) }"
                  >
                    截止 {{ formatDate(entry.task.due_at) }}
                  </span>
                  <span>{{ formatDateTime(entry.task.updated_at) }}</span>
                </template>
                <template v-else-if="entry.evaluation">
                  <span v-if="entry.evaluation.is_draft" class="draft-tag">待补填</span>
                  <span v-if="entry.evaluation.source_changed" class="changed-tag">依据已变更</span>
                  <span>{{ formatDateTime(entry.evaluation.created_at) }}</span>
                </template>
              </div>
            </button>
          </TransitionGroup>
        </aside>

        <section
          v-if="activeEntry"
          ref="taskDetailRef"
          class="detail-pane surface"
        >
          <header
            v-if="activeEntry.kind === 'task' && activeTask"
            class="detail-head"
          >
            <div>
              <div class="detail-kicker-row">
                <button
                  type="button"
                  class="mobile-back-btn"
                  @click="scrollBackToList"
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
                  :to="{ path: '/notices', query: { id: String(notice.id) } }"
                  :title="notice.title"
                >
                  通知 · {{ notice.title }}
                </RouterLink>
              </div>
              <div
                v-if="activeTask.source_evaluation_id"
                ref="detailModeToggleRef"
                class="detail-mode-toggle"
                role="tablist"
                aria-label="事项详情视图"
              >
                <span
                  class="sliding-indicator detail-mode-indicator"
                  :style="detailModeIndicatorStyle"
                  aria-hidden="true"
                ></span>
                <button
                  type="button"
                  role="tab"
                  :aria-selected="taskDetailMode === 'checklist'"
                  :class="{ active: taskDetailMode === 'checklist' }"
                  @click="setTaskDetailMode('checklist')"
                >
                  办理清单
                </button>
                <button
                  type="button"
                  role="tab"
                  :aria-selected="taskDetailMode === 'report'"
                  :class="{ active: taskDetailMode === 'report' }"
                  @click="setTaskDetailMode('report')"
                >
                  核对报告
                </button>
              </div>
            </div>

            <div class="detail-actions">
              <el-button
                v-if="activeTask.source_evaluation_id"
                size="small"
                plain
                :loading="openingTaskRecheckId === activeTask.id"
                @click="openTaskRecheck(activeTask)"
              >
                重新核对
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

          <header
            v-else-if="activeEntry.kind === 'evaluation'"
            class="detail-head"
          >
            <div>
              <div class="detail-kicker-row">
                <button
                  type="button"
                  class="mobile-back-btn"
                  @click="scrollBackToList"
                >
                  ↑ 返回列表
                </button>
                <span class="entry-kind-badge">仅核对</span>
                <span class="source-note">
                  核对于 {{ formatDateTime(activeEntry.evaluation?.created_at) }}
                </span>
              </div>
              <h3>{{ activeEntry.title }}</h3>
            </div>

            <div v-if="evalDetail" class="detail-actions">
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
                    ? '请先补全必填条件后再转为办理清单'
                    : '依据已变更，请重新核对后再转为办理清单'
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
                当前存在未满足条件，转为清单将作为核查与后续确认清单
              </span>
            </div>
          </header>

          <div class="detail-body">
            <template
              v-if="
                activeEntry.kind === 'task' &&
                activeTask &&
                taskDetailMode === 'checklist'
              "
            >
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
                <span
                  v-if="activeTask.due_at"
                  class="due-text"
                  :class="{ 'is-overdue': isTaskOverdue(activeTask) }"
                >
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
                  <span>完成进度</span>
                  <strong>{{ progressSummary }}</strong>
                </div>
                <div class="progress-track">
                  <span class="progress-fill" :style="{ width: `${progressPercent}%` }"></span>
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
                  :class="{
                    'is-done': item.status === 'done',
                    'is-popping': poppingItemIds.has(item.id),
                  }"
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
            </template>

            <template v-else>
              <div
                v-if="activeEntry.kind === 'task'"
                class="report-context-note"
              >
                当前显示与本事项关联的核对报告；点击「重新核对」并保存后，本事项会原地更新。
              </div>

              <div v-if="evalDetailLoading" class="loading-panel detail-loading">
                <span v-for="idx in 4" :key="idx" class="skeleton-line"></span>
              </div>
              <ErrorBanner
                v-else-if="evalDetailError"
                class="detail-error-banner"
                :message="evalDetailError"
              />
              <template v-else-if="evalDetail">
                <div v-if="isEvalIncomplete" class="incomplete-banner">
                  <span v-if="activeEntry.kind === 'evaluation'">
                    当前核对进度尚未填完，请点击「继续补填」补全必填条件后再转为办理清单。
                  </span>
                  <span v-else>
                    关联核对报告尚未补全，请点击「重新核对」补全条件并同步事项。
                  </span>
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
                    @click="handleReportRecheck"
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
              </template>
              <div v-else class="detail-empty">
                暂无可展示的核对报告
              </div>
            </template>
          </div>
        </section>

        <section v-else class="detail-pane surface detail-empty-box">
          <strong>请选择左侧条目</strong>
          <p>办理清单与仅核对记录会在这里展示详情。</p>
        </section>
      </div>
    </template>

    <el-dialog
      v-model="createDialogVisible"
      title="新建个人事项"
      width="min(640px, 94vw)"
      top="6vh"
      class="create-task-dialog"
      :close-on-click-modal="true"
    >
      <form class="create-task-form" @submit.prevent="submitCreateTask">
        <ErrorBanner v-if="createFormError" :message="createFormError" compact />

        <section class="template-section">
          <div class="form-section-head">
            <div>
              <h4>快捷模板</h4>
              <p>点击套用高频校园事务，可继续修改或清空。</p>
            </div>
            <button
              type="button"
              class="clear-content-btn"
              @click="clearCreateContent"
            >
              清空已填内容
            </button>
          </div>
          <div class="template-grid">
            <button
              v-for="template in CREATE_TASK_TEMPLATES"
              :key="template.key"
              type="button"
              class="template-card"
              @click="applyCreateTemplate(template)"
            >
              <span class="template-mark">{{ template.mark }}</span>
              <span class="template-copy">
                <strong>{{ template.label }}</strong>
                <small>{{ template.hint }}</small>
              </span>
            </button>
          </div>
        </section>

        <section class="create-section">
          <div class="form-section-head">
            <div>
              <h4>基础信息</h4>
            </div>
          </div>
          <label class="create-field">
            <span>事项标题 <em>*</em></span>
            <el-input
              v-model="createForm.title"
              maxlength="200"
              placeholder="例如：准备期末缓考证明材料"
            />
          </label>

          <div class="create-field">
            <span>截止时间（可选）</span>
            <div class="due-row">
              <input
                v-model="createForm.dueDate"
                type="date"
                class="due-input is-full"
                aria-label="截止时间"
              />
              <div class="quick-due-group" role="group" aria-label="快捷截止时间">
                <button
                  v-for="option in quickDueOptions"
                  :key="option.label"
                  type="button"
                  class="quick-due-btn"
                  :class="{ active: createForm.dueDate === option.value }"
                  @click="applyDuePreset(option.value)"
                >
                  {{ option.label }}
                </button>
              </div>
            </div>
          </div>

          <label class="create-field">
            <span>备注（可选）</span>
            <el-input
              v-model="createForm.note"
              type="textarea"
              :rows="2"
              maxlength="1000"
              placeholder="补充办理地点、材料清单或提醒"
            />
          </label>
        </section>

        <section class="create-section">
          <div class="form-section-head">
            <div>
              <h4>待办清单子项</h4>
              <p>回车可快速新增下一条；留空子项不会提交。</p>
            </div>
            <span class="subitem-count">{{ createForm.items.length }}/{{ MAX_CREATE_ITEMS }}</span>
          </div>

          <div v-if="createForm.items.length" class="subitem-editor">
            <div
              v-for="(item, index) in createForm.items"
              :key="item.tempId"
              class="subitem-row"
            >
              <div class="subitem-line">
                <span class="subitem-index">{{ index + 1 }}</span>
                <input
                  :ref="(el) => setSubitemInputRef(item.tempId, el)"
                  v-model="item.label"
                  type="text"
                  class="subitem-input"
                  maxlength="200"
                  placeholder="例如：打印成绩单并加盖学院公章"
                  @keydown.enter.prevent="addSubitemAfter(index)"
                />
                <button
                  type="button"
                  class="subitem-remove"
                  aria-label="删除该子项"
                  @click="removeSubitem(index)"
                >
                  移除
                </button>
              </div>
              <div class="subitem-meta">
                <div class="type-segment" role="group" aria-label="子项类型">
                  <button
                    v-for="typeOption in taskItemTypeOptions"
                    :key="typeOption.value"
                    type="button"
                    class="type-segment-btn"
                    :class="{ active: item.itemType === typeOption.value }"
                    @click="item.itemType = typeOption.value"
                  >
                    {{ typeOption.label }}
                  </button>
                </div>
                <label class="req-toggle" :class="{ active: item.required }">
                  <input v-model="item.required" type="checkbox" />
                  <span>必办</span>
                </label>
              </div>
            </div>
          </div>
          <p v-else class="subitem-empty">
            暂无子项，未添加时将自动生成一条默认办理步骤。
          </p>

          <button
            type="button"
            class="add-subitem-btn"
            :disabled="createForm.items.length >= MAX_CREATE_ITEMS"
            @click="appendSubitem"
          >
            ＋ 添加子项
          </button>
        </section>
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
      :update-task-id="recheckTaskId"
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
  align-items: baseline;
}

.topbar-copy h2 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 22px;
  font-weight: 600;
}

.topbar-count {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
}

.topbar-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  max-width: 100%;
}

.entry-filter {
  position: relative;
  display: inline-flex;
  flex: 0 1 auto;
  gap: 2px;
  min-width: 0;
  max-width: 100%;
  padding: 3px;
  overflow-x: auto;
  background: rgba(16, 24, 40, 0.045);
  border-radius: 999px;
  box-shadow: inset 0 1px 2px rgba(16, 24, 40, 0.05);
  scrollbar-width: none;
}

.entry-filter::-webkit-scrollbar {
  display: none;
}

.entry-filter button {
  position: relative;
  z-index: 1;
  display: inline-flex;
  flex: 0 0 auto;
  gap: 5px;
  align-items: center;
  padding: 4px 10px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 12.5px;
  white-space: nowrap;
  cursor: pointer;
  transition: color var(--dur-fast) var(--ease);
}

.entry-filter button:hover {
  color: var(--ink-soft);
}

.entry-filter button.active {
  color: var(--ink);
  background: transparent;
  box-shadow: none;
  font-weight: 600;
}

.entry-filter button span {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
}

.loading-panel {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 24px;
}

.workspace-banner {
  margin-bottom: 14px;
}

.empty-box {
  padding: 36px 24px;
  text-align: center;
  animation: empty-box-enter 320ms var(--ease) both;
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

.empty-actions :deep(.el-button) {
  min-width: 126px;
  height: 36px;
  border-radius: 999px;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

.empty-actions :deep(.el-button:not(.el-button--primary)) {
  color: var(--ink-soft);
  background: transparent;
  border-color: var(--line-strong);
}

.empty-actions :deep(.el-button:not(.el-button--primary):hover) {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.18);
}

.empty-actions :deep(.el-button--primary) {
  padding-inline: 22px;
}

.empty-actions :deep(.el-button:hover) {
  box-shadow: 0 6px 14px -10px rgba(30, 58, 95, 0.42);
  transform: translateY(-1px);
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
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 6px;
}

.task-list-enter-active,
.task-list-leave-active {
  transition:
    opacity 180ms var(--ease),
    transform 180ms var(--ease);
}

.task-list-enter-from {
  opacity: 0;
  transform: translateY(6px);
}

.task-list-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

.task-list-leave-active {
  position: absolute;
  right: 6px;
  left: 6px;
  width: auto;
}

.task-list-move {
  transition: transform 220ms var(--ease);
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

.mini-status.is-satisfied,
.mini-status.is-completed {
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

.mini-status.is-cancelled {
  color: var(--ink-muted);
  background: var(--surface-muted);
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

.draft-tag {
  color: var(--amber);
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

.entry-kind-badge {
  padding: 2px 9px;
  color: var(--amber);
  background: var(--amber-faint);
  border: 1px solid rgba(180, 83, 9, 0.18);
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
}

.detail-head h3 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 20px;
  font-weight: 600;
}

.detail-mode-toggle {
  position: relative;
  display: inline-flex;
  gap: 2px;
  max-width: 100%;
  padding: 3px;
  margin-top: 10px;
  overflow-x: auto;
  background: rgba(16, 24, 40, 0.05);
  border-radius: 999px;
  box-shadow: inset 0 1px 2px rgba(16, 24, 40, 0.05);
  scrollbar-width: none;
}

.detail-mode-toggle::-webkit-scrollbar {
  display: none;
}

.detail-mode-toggle button {
  position: relative;
  z-index: 1;
  flex: 0 0 auto;
  padding: 4px 12px;
  color: var(--ink-faint);
  white-space: nowrap;
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 12.5px;
  cursor: pointer;
  transition: color var(--dur-fast) var(--ease);
}

.detail-mode-toggle button:hover {
  color: var(--ink-soft);
}

.detail-mode-toggle button.active {
  color: var(--ink);
  background: transparent;
  box-shadow: none;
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
  background: linear-gradient(90deg, var(--indigo), var(--indigo-bright));
  border-radius: 999px;
  box-shadow: 0 0 10px -4px rgba(30, 58, 95, 0.45);
  transition: width 340ms var(--ease);
}

.task-summary {
  margin: 0;
  color: var(--ink-soft);
  font-size: 13.5px;
  line-height: 1.65;
}

.report-context-note {
  padding: 9px 12px;
  color: var(--ink-soft);
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 10px;
  font-size: 12.5px;
  line-height: 1.6;
}

.detail-loading {
  padding: 8px 0;
}

.detail-empty,
.detail-empty-box {
  padding: 26px 18px;
  color: var(--ink-faint);
  text-align: center;
  font-size: 13px;
}

.detail-empty-box strong {
  display: block;
  margin-bottom: 5px;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 16px;
}

.detail-empty-box p {
  margin: 0;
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
  transition:
    background-color var(--dur) var(--ease),
    border-color var(--dur) var(--ease);
}

.check-row.is-done {
  background: var(--paper);
  border-color: rgba(30, 58, 95, 0.1);
}

.check-label {
  display: flex;
  gap: 9px;
  align-items: flex-start;
  cursor: pointer;
}

.check-label input {
  display: grid;
  flex: 0 0 auto;
  width: 17px;
  height: 17px;
  padding: 0;
  margin-top: 2px;
  cursor: pointer;
  appearance: none;
  background: var(--surface);
  border: 1.5px solid rgba(30, 58, 95, 0.28);
  border-radius: 5px;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.7);
  place-items: center;
  transition:
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

.check-label input::before {
  width: 8px;
  height: 4.5px;
  content: '';
  border-bottom: 2px solid #fff;
  border-left: 2px solid #fff;
  opacity: 0;
  transform: translateY(-1px) rotate(-45deg) scale(0.4);
  transition:
    opacity var(--dur-fast) var(--ease),
    transform 160ms var(--ease);
}

.check-label input:checked {
  background: var(--indigo);
  border-color: var(--indigo);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.16),
    0 3px 8px -5px rgba(30, 58, 95, 0.5);
}

.check-label input:checked::before {
  opacity: 1;
  transform: translateY(-1px) rotate(-45deg) scale(1);
}

.check-label input:focus-visible {
  outline: 2px solid rgba(30, 58, 95, 0.42);
  outline-offset: 2px;
}

.check-label input:disabled {
  cursor: wait;
  opacity: 0.62;
}

.check-row.is-popping .check-label input {
  animation: check-pop 320ms cubic-bezier(0.34, 1.56, 0.64, 1);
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
  margin: 0;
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
  gap: 16px;
  max-height: min(68vh, 720px);
  padding-right: 2px;
  overflow-y: auto;
}

.template-section,
.create-section {
  display: flex;
  flex-direction: column;
  gap: 11px;
}

.template-section {
  padding: 13px 14px 14px;
  background: linear-gradient(180deg, #fbf9f4, #f7f5ef);
  border: 1px solid var(--line);
  border-radius: 14px;
}

.create-section + .create-section {
  padding-top: 15px;
  border-top: 1px solid var(--line);
}

.form-section-head {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 12px;
  align-items: flex-start;
  justify-content: space-between;
}

.form-section-head h4 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 14.5px;
  font-weight: 600;
}

.form-section-head p {
  margin: 3px 0 0;
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.45;
}

.clear-content-btn {
  flex: 0 0 auto;
  padding: 2px 8px;
  color: var(--cinnabar);
  background: transparent;
  border: 1px solid rgba(178, 58, 43, 0.2);
  border-radius: 999px;
  font-size: 11.5px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.clear-content-btn:hover {
  background: var(--cinnabar-faint);
}

.template-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.template-card {
  display: flex;
  gap: 9px;
  align-items: center;
  padding: 9px 10px;
  text-align: left;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 11px;
  cursor: pointer;
  transition:
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

.template-card:hover {
  background: #fff;
  border-color: rgba(30, 58, 95, 0.28);
  box-shadow: 0 6px 16px -12px rgba(30, 58, 95, 0.35);
  transform: translateY(-1px);
}

.template-card:focus-visible {
  outline: 2px solid var(--indigo);
  outline-offset: 2px;
}

.template-mark {
  display: grid;
  flex: 0 0 auto;
  width: 28px;
  height: 28px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.12);
  border-radius: 9px;
  font-family: var(--font-serif);
  font-size: 14px;
  font-weight: 600;
  place-items: center;
}

.template-copy {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.template-copy strong {
  color: var(--ink);
  font-size: 13px;
  font-weight: 600;
  line-height: 1.4;
}

.template-copy small {
  color: var(--ink-muted);
  font-size: 11px;
  line-height: 1.4;
}

.create-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.due-row {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  align-items: center;
}

.due-row .due-input {
  flex: 1 1 160px;
  min-width: 0;
  width: auto;
}

.quick-due-group {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 5px;
}

.quick-due-btn {
  padding: 4px 9px;
  color: var(--ink-soft);
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 12px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.quick-due-btn:hover {
  color: var(--indigo);
  border-color: rgba(30, 58, 95, 0.28);
}

.quick-due-btn.active {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
  font-weight: 600;
}

.subitem-count {
  flex: 0 0 auto;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 11.5px;
}

.subitem-editor {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.subitem-row {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 9px 10px;
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 11px;
  transition:
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.subitem-row:focus-within {
  background: #fff;
  border-color: rgba(30, 58, 95, 0.24);
  box-shadow: 0 6px 16px -14px rgba(30, 58, 95, 0.4);
}

.subitem-line {
  display: flex;
  gap: 7px;
  align-items: center;
}

.subitem-index {
  display: grid;
  flex: 0 0 auto;
  width: 20px;
  height: 20px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border-radius: 50%;
  font-family: var(--font-mono);
  font-size: 10.5px;
  place-items: center;
}

.subitem-input {
  flex: 1;
  min-width: 0;
  height: 30px;
  padding: 0 6px;
  color: var(--ink);
  background: transparent;
  border: 0;
  border-bottom: 1px solid transparent;
  outline: none;
  font-size: 13px;
}

.subitem-input:focus {
  border-bottom-color: rgba(30, 58, 95, 0.3);
}

.subitem-input::placeholder {
  color: var(--ink-muted);
}

.subitem-remove {
  flex: 0 0 auto;
  padding: 2px 6px;
  color: var(--ink-muted);
  background: transparent;
  border: 0;
  border-radius: 6px;
  font-size: 11.5px;
  cursor: pointer;
}

.subitem-remove:hover {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
}

.subitem-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  padding-left: 27px;
}

.type-segment {
  display: inline-flex;
  gap: 2px;
  padding: 2px;
  background: rgba(16, 24, 40, 0.045);
  border-radius: 999px;
}

.type-segment-btn {
  padding: 2px 8px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 11.5px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.type-segment-btn:hover {
  color: var(--ink-soft);
}

.type-segment-btn.active {
  color: var(--ink);
  background: var(--surface);
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.06);
  font-weight: 600;
}

.req-toggle {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  padding: 3px 8px;
  color: var(--ink-faint);
  background: transparent;
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 11.5px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.req-toggle input {
  width: 13px;
  height: 13px;
  margin: 0;
  accent-color: var(--cinnabar);
  cursor: pointer;
}

.req-toggle.active {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-color: rgba(178, 58, 43, 0.2);
  font-weight: 600;
}

.add-subitem-btn {
  align-self: flex-start;
  padding: 5px 10px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px dashed rgba(30, 58, 95, 0.22);
  border-radius: 9px;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.add-subitem-btn:hover:not(:disabled) {
  color: #fff;
  background: var(--indigo);
  border-style: solid;
  border-color: var(--indigo);
}

.add-subitem-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.subitem-empty {
  padding: 10px 12px;
  margin: 0;
  color: var(--ink-muted);
  background: var(--surface-muted);
  border: 1px dashed var(--line-strong);
  border-radius: 10px;
  font-size: 12.5px;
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

@keyframes empty-box-enter {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes check-pop {
  0% {
    transform: scale(0.86);
  }
  55% {
    transform: scale(1.14);
  }
  100% {
    transform: scale(1);
  }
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

@media (max-width: 560px) {
  .template-grid {
    grid-template-columns: 1fr;
  }

  .subitem-meta {
    padding-left: 0;
  }
}

@media (prefers-reduced-motion: reduce) {
  .empty-box,
  .check-row.is-popping .check-label input {
    animation: none;
  }

  .task-list-move,
  .task-list-enter-active,
  .task-list-leave-active,
  .progress-fill {
    transition: none !important;
  }

  .empty-actions :deep(.el-button:hover) {
    transform: none;
  }
}
</style>
