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

import { listAssistanceScenarios } from '@/api/assistance'
import type { ScenarioCatalogItem } from '@/api/assistance'
import { listNotices } from '@/api/notices'
import { listPolicies } from '@/api/policies'
import { listProcesses } from '@/api/processes'
import type { Citation, QaSessionSummary, RequestQaMode } from '@/api/qa'
import AgentTracePanel from '@/components/AgentTracePanel.vue'
import AssistanceDrawer from '@/components/assistance/AssistanceDrawer.vue'
import ChatComposer from '@/components/ChatComposer.vue'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import FeedbackDialog from '@/components/FeedbackDialog.vue'
import RichAnswer from '@/components/RichAnswer.vue'
import SessionSidebar from '@/components/SessionSidebar.vue'
import SourcePanel from '@/components/SourcePanel.vue'
import { useAssistanceStore } from '@/stores/assistance'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import type { ChatMessage } from '@/stores/chat'
import { useFreshnessStore } from '@/stores/freshness'
import {
  RATING_LABELS,
  errorMessage,
  formatLatency,
  formatTokenCount,
} from '@/utils/display'
import { runCountUp } from '@/utils/motion'

defineOptions({ name: 'ChatView' })

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const assistance = useAssistanceStore()
const chat = useChatStore()
const freshness = useFreshnessStore()

// 记录最近一次刷新概览时的数据版本，页面重新激活后按版本差异静默刷新。
const seenOverviewVersions = reactive({
  policies: freshness.policiesVersion,
  notices: freshness.noticesVersion,
  processes: freshness.processesVersion,
  assistance: freshness.assistanceRulesVersion,
})

const gradeOptions = computed(() => {
  const currentYear = new Date().getFullYear()
  const values = new Set<string>()
  // 覆盖近 5 年与次年，避免跨年后年级选项过期。
  for (let year = currentYear - 4; year <= currentYear + 1; year += 1) {
    values.add(String(year))
  }
  if (auth.user?.grade) {
    values.add(auth.user.grade)
  }
  return Array.from(values).sort()
})

const BASE_STUDENT_TYPES = ['本科生', '硕士研究生', '博士研究生']

const studentTypes = computed(() => {
  const current = chat.studentType.trim()
  // 兼容历史账号资料或追问补充中残留的非预设类别（如“研究生”），避免下拉框空白或失配；
  // 用户改选预设类别后，历史值会自动从候选中移除。
  if (current && !BASE_STUDENT_TYPES.includes(current)) {
    return [current, ...BASE_STUDENT_TYPES]
  }
  return BASE_STUDENT_TYPES
})

const clarificationSlotLabels: Record<string, string> = {
  grade: '年级',
  student_type: '学生类别',
  topic: '事项',
}

const draft = ref('')
const composerRef = ref<InstanceType<typeof ChatComposer> | null>(null)
const threadRef = ref<HTMLElement | null>(null)
const sessionDrawer = ref(false)
const sourcePanelOpen = ref(false)
const sourcePanelDismissed = ref(false)
const selectedAssistantId = ref<string | null>(null)
const activeCitationIndex = ref<number | null>(null)
// 记录用户点击引用对应的证据身份，done 重编号后据此重映射高亮项。
const activeCitationIdentity = ref<string | null>(null)
const citationPulse = ref(0)
const feedbackVisible = ref(false)
const feedbackTarget = ref<ChatMessage | null>(null)
const scenarios = ref<ScenarioCatalogItem[]>([])
const assistDrawerVisible = ref(false)
const assistRuleKey = ref<string | null>(null)
const assistQaRecordId = ref<number | null>(null)
const helpfulSubmittingId = ref<string | null>(null)
const clarifyInputs = reactive<Record<string, string>>({})
const stickToBottom = ref(true)
const copiedId = ref<string | null>(null)
const routeDraftHandling = ref(false)
const overview = reactive({
  policies: 0,
  processes: 0,
  notices: 0,
})
const overviewReady = reactive({
  policies: false,
  processes: false,
  notices: false,
})
const overviewDisplay = reactive({
  policies: 0,
  processes: 0,
  notices: 0,
})
let overviewCountCancel: (() => void) | undefined
let overviewDisposed = false
let copyTimer: number | undefined
let viewActive = true

const lastAssistantId = computed(() => {
  const assistants = chat.messages.filter((message) => message.role === 'assistant')
  return assistants.length ? assistants[assistants.length - 1].localId : null
})

const selectedAssistant = computed(
  () =>
    chat.messages.find(
      (message) =>
        message.role === 'assistant' && message.localId === selectedAssistantId.value,
    ) ?? null,
)

const sourceCitations = computed(() =>
  [...(selectedAssistant.value?.citations ?? [])].sort(
    (left, right) => left.index - right.index,
  ),
)

const assistantMessages = computed(() =>
  chat.messages.filter((message) => message.role === 'assistant'),
)

const selectedAssistantRound = computed(() => {
  const index = assistantMessages.value.findIndex(
    (message) => message.localId === selectedAssistantId.value,
  )
  return index >= 0 ? index + 1 : null
})

const activeSessionTitle = computed(() => {
  if (!chat.currentSessionId) {
    return '新对话'
  }
  return (
    chat.sessions.find((session) => session.id === chat.currentSessionId)?.title ??
    '历史会话'
  )
})

function citationIdentity(citation: Citation): string | null {
  if (citation.chunk_id !== null && citation.chunk_id !== undefined) {
    return `chunk:${citation.chunk_id}`
  }
  if (citation.notice_chunk_id !== null && citation.notice_chunk_id !== undefined) {
    return `notice_chunk:${citation.notice_chunk_id}`
  }
  if (citation.doc_id !== null && citation.doc_id !== undefined) {
    return `doc:${citation.doc_id}:${citation.clause_number ?? ''}`
  }
  if (citation.notice_id !== null && citation.notice_id !== undefined) {
    return `notice:${citation.notice_id}:${citation.clause_number ?? ''}`
  }
  return null
}

function clearActiveCitation(): void {
  activeCitationIndex.value = null
  activeCitationIdentity.value = null
}

function activateCitation(citations: Citation[], index: number): void {
  activeCitationIndex.value = index
  const target = citations.find((item) => item.index === index)
  activeCitationIdentity.value = target ? citationIdentity(target) : null
}

watch(
  () => lastAssistantId.value,
  (id) => {
    selectedAssistantId.value = id
    clearActiveCitation()
  },
  { immediate: true },
)

watch(
  () => sourceCitations.value.length,
  (count) => {
    if (!count) {
      sourcePanelOpen.value = false
      clearActiveCitation()
      return
    }
    // 用户手动收起后，切换同会话内的消息不再强制弹开面板。
    if (sourcePanelDismissed.value) {
      return
    }
    // 窄屏不自动覆盖阅读区，用户点击 [n] 或“原文依据”时再展开。
    if (window.matchMedia('(min-width: 1101px)').matches) {
      sourcePanelOpen.value = true
    }
  },
)

watch(
  () =>
    sourceCitations.value
      .map((item) => `${item.index}:${citationIdentity(item) ?? ''}`)
      .join('|'),
  () => {
    if (activeCitationIndex.value === null) {
      return
    }
    const identity = activeCitationIdentity.value
    const current = sourceCitations.value.find(
      (item) => item.index === activeCitationIndex.value,
    )
    if (identity) {
      if (current && citationIdentity(current) === identity) {
        return
      }
      const mapped = sourceCitations.value.find(
        (item) => citationIdentity(item) === identity,
      )
      activeCitationIndex.value = mapped ? mapped.index : null
      if (!mapped) {
        activeCitationIdentity.value = null
      }
      return
    }
    if (!current) {
      activeCitationIndex.value = null
    }
  },
)

watch(
  () => {
    const last = chat.messages[chat.messages.length - 1]
    return [
      last?.localId,
      last?.content.length ?? 0,
      last?.traceSteps.length ?? 0,
      last?.status,
    ]
  },
  () => {
    const last = chat.messages[chat.messages.length - 1]
    if (last?.status === 'streaming') {
      scrollToBottom(false)
    }
  },
)

function routeSessionId(): number | null {
  const raw = route.query.session
  const value = Array.isArray(raw) ? raw[0] : raw
  if (typeof value !== 'string' || !value.trim()) {
    return null
  }
  const parsed = Number(value)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
}

function syncSessionQuery(sessionId: number | null): void {
  if (route.name !== 'chat') {
    return
  }
  const target = sessionId && sessionId > 0 ? String(sessionId) : undefined
  const raw = route.query.session
  const current = Array.isArray(raw) ? raw[0] : raw
  if (current === target || (!current && !target)) {
    return
  }
  const nextQuery = { ...route.query }
  if (target) {
    nextQuery.session = target
  } else {
    delete nextQuery.session
  }
  void router.replace({ path: route.path, query: nextQuery })
}

function clearSessionQuery(): void {
  syncSessionQuery(null)
}

watch(
  () => chat.currentSessionId,
  (nextId, prevId) => {
    if (!viewActive || route.name !== 'chat') {
      return
    }
    if (nextId !== null) {
      // 新对话在等待首帧期间若用户输入了新草稿，将其迁移到新会话桶下。
      if (prevId === null && draft.value) {
        chat.saveDraft(nextId, draft.value)
        chat.clearDraft(null)
      }
      syncSessionQuery(nextId)
    }
  },
)

watch(
  () => auth.user,
  (user) => {
    if (!user) {
      return
    }
    chat.initializeSlots(
      user.grade ?? null,
      user.student_type ?? '本科生',
      user.id ?? '',
    )
  },
)

onMounted(() => {
  chat.initializeSlots(
    auth.user?.grade ?? null,
    auth.user?.student_type ?? '本科生',
    auth.user?.id ?? '',
  )
  void chat.loadSessions()
  void loadOverview()
  void loadScenarios()
  const hasDraftQuery = Boolean(route.query.draft ?? route.query.q)
  if (hasDraftQuery) {
    void consumeRouteDraft()
    return
  }
  const targetSessionId = routeSessionId()
  if (targetSessionId !== null && auth.isAuthenticated) {
    void openSessionFromRoute(targetSessionId)
    return
  }
  draft.value = chat.getDraft(chat.currentSessionId)
})

onBeforeUnmount(() => {
  overviewDisposed = true
  overviewCountCancel?.()
  overviewCountCancel = undefined
  if (copyTimer !== undefined) {
    window.clearTimeout(copyTimer)
  }
})

onDeactivated(() => {
  viewActive = false
})

onActivated(() => {
  // 缓存页重新激活时补处理带 draft/q 进入的场景，恢复当前会话 URL，并在从政策库返回时自动恢复核对抽屉。
  if (route.name === 'chat') {
    const hasDraftQuery = Boolean(route.query.draft ?? route.query.q)
    if (hasDraftQuery) {
      assistance.clearPendingRestore()
      void consumeRouteDraft()
    } else {
      const targetSessionId = routeSessionId()
      if (targetSessionId === null && chat.currentSessionId !== null) {
        syncSessionQuery(chat.currentSessionId)
      } else if (
        targetSessionId !== null &&
        targetSessionId !== chat.currentSessionId &&
        auth.isAuthenticated
      ) {
        void openSessionFromRoute(targetSessionId)
      }
      const pending = assistance.consumePendingRestore('chat')
      if (pending && auth.isAuthenticated) {
        assistRuleKey.value = pending.ruleKey
        assistQaRecordId.value = pending.qaRecordId
        assistDrawerVisible.value = true
      }
    }
  }
  if (
    seenOverviewVersions.policies !== freshness.policiesVersion ||
    seenOverviewVersions.notices !== freshness.noticesVersion ||
    seenOverviewVersions.processes !== freshness.processesVersion ||
    seenOverviewVersions.assistance !== freshness.assistanceRulesVersion
  ) {
    seenOverviewVersions.policies = freshness.policiesVersion
    seenOverviewVersions.notices = freshness.noticesVersion
    seenOverviewVersions.processes = freshness.processesVersion
    seenOverviewVersions.assistance = freshness.assistanceRulesVersion
    void loadOverview()
    void loadScenarios()
  }
  viewActive = true
})

watch(
  () => [route.query.draft, route.query.q],
  () => {
    // 缓存期间 watch 仍会触发，非当前页时忽略其他路由的 query 变化。
    if (!viewActive || route.name !== 'chat') {
      return
    }
    void consumeRouteDraft()
  },
)

watch(
  () => route.query.session,
  () => {
    if (!viewActive || route.name !== 'chat' || routeDraftHandling.value) {
      return
    }
    const targetId = routeSessionId()
    if (targetId === null || targetId === chat.currentSessionId) {
      return
    }
    if (auth.isAuthenticated) {
      void openSessionFromRoute(targetId)
    }
  },
)

function startOverviewCountUp(): void {
  if (overviewDisposed) {
    return
  }
  overviewCountCancel?.()
  overviewCountCancel = undefined
  const keys = ['policies', 'processes', 'notices'] as const
  overviewCountCancel = runCountUp({
    from: keys.map((key) => overviewDisplay[key]),
    to: keys.map((key) => overview[key]),
    duration: 700,
    onUpdate: (values) => {
      keys.forEach((key, index) => {
        overviewDisplay[key] = values[index] ?? 0
      })
    },
  })
}

async function loadOverview(): Promise<void> {
  const [policies, processes, notices] = await Promise.allSettled([
    listPolicies({ page: 1, page_size: 1, status: 'effective' }),
    listProcesses(),
    listNotices({ page: 1, page_size: 1, only_active: true }),
  ])
  if (overviewDisposed) {
    return
  }
  if (policies.status === 'fulfilled') {
    overview.policies = policies.value.total
    overviewReady.policies = true
  }
  if (processes.status === 'fulfilled') {
    overview.processes = processes.value.length
    overviewReady.processes = true
  }
  if (notices.status === 'fulfilled') {
    overview.notices = notices.value.total
    overviewReady.notices = true
  }
  startOverviewCountUp()
}

async function loadScenarios(): Promise<void> {
  try {
    scenarios.value = await listAssistanceScenarios()
  } catch {
    // 辅助核对入口加载失败不影响主问答流程。
  }
}

function matchedScenarioForMessage(message: ChatMessage): ScenarioCatalogItem | null {
  if (
    message.status !== 'complete' ||
    !message.recordId ||
    message.isAbstained ||
    !scenarios.value.length
  ) {
    return null
  }
  const index = chat.messages.findIndex((item) => item.localId === message.localId)
  let userQuestion = ''
  for (let i = index - 1; i >= 0; i -= 1) {
    if (chat.messages[i].role === 'user') {
      userQuestion = chat.messages[i].content
      break
    }
  }
  const citationCorpus = message.citations
    .map((c) => `${c.doc_title ?? ''} ${c.doc_number ?? ''} ${c.clause_number ?? ''}`)
    .join(' ')
  const corpus = `${userQuestion} ${citationCorpus}`
  return (
    scenarios.value.find(
      (item) =>
        item.keywords.some((kw) => corpus.includes(kw)) ||
        (item.process_name && corpus.includes(item.process_name)),
    ) ?? null
  )
}

async function openMessageAssistance(message: ChatMessage): Promise<void> {
  const scenario = matchedScenarioForMessage(message)
  if (!scenario || !message.recordId) {
    return
  }
  if (!(await requireLogin('登录后可按个人情况核对政策条件并保存核对报告。'))) {
    return
  }
  assistance.clearPendingRestore()
  assistRuleKey.value = scenario.rule_key
  assistQaRecordId.value = message.recordId
  assistDrawerVisible.value = true
}

function handleAssistanceNavigateSource(): void {
  if (!assistRuleKey.value) {
    return
  }
  assistance.markPendingRestore({
    fromRoute: 'chat',
    ruleKey: assistRuleKey.value,
    qaRecordId: assistQaRecordId.value,
    initialInputs: null,
  })
}

async function consumeRouteDraft(): Promise<void> {
  const raw = route.query.draft ?? route.query.q
  const value = Array.isArray(raw) ? raw[0] : raw
  const draftText = typeof value === 'string' ? value.trim() : ''
  if (!draftText || routeDraftHandling.value) {
    return
  }
  routeDraftHandling.value = true
  try {
    chat.newSession()
    selectedAssistantId.value = null
    clearActiveCitation()
    sourcePanelOpen.value = false
    sourcePanelDismissed.value = false
    stickToBottom.value = true
    draft.value = draftText
    chat.saveDraft(null, draftText)
    const nextQuery = { ...route.query }
    delete nextQuery.draft
    delete nextQuery.q
    delete nextQuery.session
    await router.replace({ path: route.path, query: nextQuery })
    await nextTick()
    composerRef.value?.focus()
  } finally {
    routeDraftHandling.value = false
  }
}

async function openSessionFromRoute(sessionId: number): Promise<void> {
  const outcome = await chat.openSession(sessionId)
  if (!outcome.ok) {
    if (outcome.status === 404 || outcome.status === 403) {
      ElMessage.warning('目标会话不存在或无权访问，已回到新对话')
      chat.newSession()
      clearSessionQuery()
      draft.value = chat.getDraft(null)
    }
    return
  }
  draft.value = chat.getDraft(sessionId)
  stickToBottom.value = true
  scrollToLatestAnswer('auto')
}

function scrollToBottom(force = false): void {
  if (!force && !stickToBottom.value) {
    return
  }
  void nextTick(() => {
    const element = threadRef.value
    if (element) {
      element.scrollTop = element.scrollHeight
    }
  })
}

function scrollToLatestAnswer(behavior: ScrollBehavior = 'smooth'): void {
  void nextTick(() => {
    const rows = threadRef.value?.querySelectorAll<HTMLElement>('.assistant-row')
    const last = rows?.[rows.length - 1]
    last?.scrollIntoView({ behavior, block: 'start' })
  })
}

function handleThreadScroll(): void {
  const element = threadRef.value
  if (!element) {
    return
  }
  stickToBottom.value =
    element.scrollHeight - element.scrollTop - element.clientHeight < 140
}

function updateDraft(value: string): void {
  draft.value = value
  chat.saveDraft(chat.currentSessionId, value)
}

function updateGrade(value: string): void {
  chat.grade = value
}

function updateStudentType(value: string): void {
  chat.setStudentType(value, true)
}

function updateMode(value: RequestQaMode): void {
  chat.setMode(value)
}

async function sendQuestion(): Promise<void> {
  if (chat.streaming || chat.sessionLoading) {
    return
  }
  const question = draft.value.trim()
  if (!question) {
    return
  }
  chat.clearDraft(chat.currentSessionId)
  draft.value = ''
  stickToBottom.value = true
  await chat.send(question)
}

function selectMessage(message: ChatMessage): void {
  if (selectedAssistantId.value !== message.localId) {
    selectedAssistantId.value = message.localId
    clearActiveCitation()
  }
}

function handleCite(message: ChatMessage, index: number): void {
  selectMessage(message)
  activateCitation(message.citations, index)
  citationPulse.value += 1
  sourcePanelDismissed.value = false
  sourcePanelOpen.value = true
}

function handleCiteHover(
  message: ChatMessage,
  payload: { index: number; pointerType: string },
): void {
  if (payload.pointerType !== 'mouse') {
    return
  }
  if (!message.citations.some((citation) => citation.index === payload.index)) {
    return
  }
  // 原文面板未打开时悬停不主动弹出，避免打断阅读；点击角标仍可主动展开。
  if (!sourcePanelOpen.value) {
    return
  }
  selectMessage(message)
  activateCitation(message.citations, payload.index)
  citationPulse.value += 1
}

function selectCitationFromPanel(index: number): void {
  activateCitation(sourceCitations.value, index)
}

function openSourcePanel(message: ChatMessage): void {
  selectMessage(message)
  if (sourceCitations.value.length) {
    sourcePanelDismissed.value = false
    sourcePanelOpen.value = true
  }
}

function closeSourcePanel(): void {
  sourcePanelOpen.value = false
  sourcePanelDismissed.value = true
}

async function requireLogin(message: string): Promise<boolean> {
  if (auth.isAuthenticated) {
    return true
  }
  try {
    await ElMessageBox.confirm(message, '需要登录', {
      confirmButtonText: '去登录',
      cancelButtonText: '暂不',
      type: 'info',
    })
    await router.push({
      name: 'login',
      query: { redirect: route.fullPath },
    })
  } catch {
    // 用户取消时保持游客状态。
  }
  return false
}

async function openHistory(): Promise<void> {
  if (!(await requireLogin('登录后可查看历史会话并继续此前的问答。'))) {
    return
  }
  sessionDrawer.value = true
}

async function copyAnswer(message: ChatMessage): Promise<void> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(message.content)
    } else if (!fallbackCopy(message.content)) {
      throw new Error('clipboard unavailable')
    }
    copiedId.value = message.localId
    if (copyTimer !== undefined) {
      window.clearTimeout(copyTimer)
    }
    copyTimer = window.setTimeout(() => {
      copiedId.value = null
      copyTimer = undefined
    }, 1800)
  } catch {
    ElMessage.error('复制失败，请手动选择文本')
  }
}

function fallbackCopy(text: string): boolean {
  const textarea = document.createElement('textarea')
  textarea.value = text
  textarea.setAttribute('readonly', '')
  textarea.style.position = 'fixed'
  textarea.style.opacity = '0'
  document.body.appendChild(textarea)
  textarea.select()
  const copied = document.execCommand('copy')
  document.body.removeChild(textarea)
  return copied
}

function regenerate(message: ChatMessage): void {
  if (chat.streaming) {
    return
  }
  stickToBottom.value = true
  void chat.retryAssistant(message)
}

function clarificationResolved(message: ChatMessage): boolean {
  const index = chat.messages.findIndex((item) => item.localId === message.localId)
  if (index < 0) {
    return false
  }
  const tail = chat.messages.slice(index + 1)
  const userIndex = tail.findIndex((item) => item.role === 'user')
  if (userIndex < 0) {
    return false
  }
  const followUp = tail.slice(userIndex + 1).find((item) => item.role === 'assistant')
  // 追问续答失败/中止时保留原澄清选项，允许用户重新选择。
  if (followUp && (followUp.status === 'error' || followUp.status === 'aborted')) {
    return false
  }
  return true
}

function clarificationLabel(message: ChatMessage): string {
  const slot = message.clarification?.missing_slot ?? message.clarificationSlot
  return slot ? clarificationSlotLabels[slot] ?? slot : '信息'
}

async function chooseClarification(message: ChatMessage, option: string): Promise<void> {
  if (chat.streaming) {
    return
  }
  delete clarifyInputs[message.localId]
  stickToBottom.value = true
  await chat.answerClarification(message, option)
}

function submitClarificationInput(message: ChatMessage): void {
  const value = clarifyInputs[message.localId]?.trim()
  if (!value) {
    return
  }
  void chooseClarification(message, value)
}

async function createSession(): Promise<void> {
  chat.newSession()
  clearSessionQuery()
  draft.value = chat.getDraft(null)
  sessionDrawer.value = false
  selectedAssistantId.value = null
  clearActiveCitation()
  sourcePanelOpen.value = false
  sourcePanelDismissed.value = false
  await nextTick()
}

async function openSession(sessionId: number): Promise<void> {
  sessionDrawer.value = false
  const outcome = await chat.openSession(sessionId)
  if (!outcome.ok) {
    if (outcome.status === 404 || outcome.status === 403) {
      if (chat.currentSessionId === sessionId || routeSessionId() === sessionId) {
        clearSessionQuery()
      }
    }
    return
  }
  syncSessionQuery(sessionId)
  draft.value = chat.getDraft(sessionId)
  stickToBottom.value = true
  scrollToLatestAnswer('auto')
}

async function removeSession(session: QaSessionSummary): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除会话「${session.title}」及其全部问答记录？`,
      '删除会话',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  const wasCurrent = chat.currentSessionId === session.id
  try {
    await chat.removeSession(session.id)
    ElMessage.success('会话已删除')
    if (wasCurrent) {
      clearSessionQuery()
      draft.value = chat.getDraft(null)
      selectedAssistantId.value = null
      clearActiveCitation()
    }
  } catch (error) {
    ElMessage.error(errorMessage(error, '会话删除失败'))
  }
}

async function submitHelpful(message: ChatMessage): Promise<void> {
  if (!auth.isAuthenticated) {
    await requireLogin('登录后可提交“有用”反馈，帮助我们持续改进回答。')
    return
  }
  if (!message.recordId || message.feedback || helpfulSubmittingId.value) {
    return
  }
  helpfulSubmittingId.value = message.localId
  try {
    await chat.submitFeedback(message, 'helpful')
    ElMessage.success('已记录为有用')
  } catch (error) {
    ElMessage.error(errorMessage(error, '反馈提交失败'))
  } finally {
    helpfulSubmittingId.value = null
  }
}

async function openFeedback(message: ChatMessage): Promise<void> {
  if (!auth.isAuthenticated) {
    await requireLogin('登录后可提交“无用”反馈，并查看处理进度。')
    return
  }
  if (!message.recordId || message.feedback) {
    return
  }
  feedbackTarget.value = message
  feedbackVisible.value = true
}

function handleFeedbackSubmitted(): void {
  if (feedbackTarget.value) {
    feedbackTarget.value.feedback = 'unhelpful'
  }
}

function tokenTitle(message: ChatMessage): string {
  return `Token ↑ ${formatTokenCount(message.promptTokens)} · ↓ ${formatTokenCount(message.completionTokens)}`
}
</script>

<template>
  <section class="chat-page">
    <div class="chat-layout">
      <main class="chat-main">
        <div class="chat-float-tools" aria-label="对话操作">
          <button
            class="float-button"
            type="button"
            title="历史会话"
            aria-label="历史会话"
            @click="openHistory"
          >
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <path
                d="M10 5.2V10l3.1 1.9M3.2 10a6.8 6.8 0 1 0 1.6-4.4"
                fill="none"
                stroke="currentColor"
                stroke-linecap="round"
                stroke-width="1.4"
              />
              <path d="M3 3.2v3.3h3.3" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
            </svg>
          </button>
          <button
            class="float-button"
            type="button"
            title="新对话"
            aria-label="新对话"
            @click="createSession"
          >
            <svg viewBox="0 0 20 20" aria-hidden="true">
              <path d="M10 4.5v11M4.5 10h11" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
            </svg>
          </button>
        </div>

        <div
          ref="threadRef"
          class="chat-scroll"
          :class="{ 'is-empty': !chat.messages.length }"
          @scroll="handleThreadScroll"
        >
          <div v-if="!chat.messages.length" class="empty-backdrop" aria-hidden="true"></div>
          <div v-if="!chat.messages.length" class="empty-state">
            <div class="hero-copy">
              <h1>有什么浙财政策想查？</h1>
              <span class="hero-rule" aria-hidden="true"><i></i></span>
            </div>

            <ChatComposer
              ref="composerRef"
              class="empty-composer"
              :model-value="draft"
              :grade="chat.grade"
              :student-type="chat.studentType"
              :mode="chat.effectiveMode"
              :streaming="chat.streaming"
              :grades="gradeOptions"
              :student-types="studentTypes"
              :is-admin="auth.isAdmin"
              large
              @update:model-value="updateDraft"
              @update:grade="updateGrade"
              @update:student-type="updateStudentType"
              @update:mode="updateMode"
              @send="sendQuestion"
              @stop="chat.stop"
            />

            <div class="overview-strip" aria-label="知识库实时概览">
              <span class="overview-label">知识库实时概览</span>
              <div class="overview-pills">
                <RouterLink class="overview-pill" to="/versions">
                  <strong>{{ overviewReady.policies ? overviewDisplay.policies : '—' }}</strong>
                  <span>份现行政策</span>
                </RouterLink>
                <RouterLink class="overview-pill" to="/processes">
                  <strong>{{ overviewReady.processes ? overviewDisplay.processes : '—' }}</strong>
                  <span>项办事清单</span>
                </RouterLink>
                <RouterLink class="overview-pill" to="/notices">
                  <strong>{{ overviewReady.notices ? overviewDisplay.notices : '—' }}</strong>
                  <span>条有效通知</span>
                </RouterLink>
              </div>
            </div>
          </div>

          <div v-else class="conversation">
            <div class="conversation-head">
              <span class="conversation-title">{{ activeSessionTitle }}</span>
              <span v-if="chat.streaming" class="conversation-live">
                <i aria-hidden="true"></i>
                生成中
              </span>
            </div>
            <div
              v-for="message in chat.messages"
              :key="message.localId"
              class="turn"
              :class="`is-${message.role}`"
            >
              <template v-if="message.role === 'user'">
                <div class="user-bubble">
                  <span class="user-kicker">提问</span>
                  <p class="user-text">{{ message.content }}</p>
                </div>
              </template>

              <template v-else>
                <div
                  class="assistant-row"
                  @click="selectMessage(message)"
                >
                  <span class="assistant-mark" aria-hidden="true">浙</span>
                  <div class="assistant-main">
                    <AgentTracePanel
                      v-if="
                        message.traceSteps.length ||
                        message.status === 'streaming' ||
                        message.fallbackReason
                      "
                      :steps="message.traceSteps"
                      :evidence-counts="message.evidenceCounts"
                      :citations="message.citations"
                      :fallback-reason="message.fallbackReason"
                      :live="message.status === 'streaming'"
                    />

                    <RichAnswer
                      v-if="message.content"
                      :content="message.content"
                      :citations="message.citations"
                      @cite="handleCite(message, $event)"
                      @cite-hover="handleCiteHover(message, $event)"
                    />

                    <div
                      v-if="message.status === 'streaming' && !message.content"
                      class="streaming-line"
                    >
                      <i aria-hidden="true"></i>
                      正在检索…
                    </div>
                    <span
                      v-if="message.status === 'streaming' && message.content"
                      class="stream-cursor"
                      aria-hidden="true"
                    ></span>

                    <p v-if="message.status === 'aborted'" class="stream-note">
                      已停止生成。
                    </p>
                    <ErrorBanner
                      v-if="message.status === 'error' && message.error"
                      class="stream-error-banner"
                      :message="message.error"
                      compact
                    />

                    <div
                      v-if="message.clarification && !clarificationResolved(message)"
                      class="clarify-box"
                    >
                      <span class="clarify-label">
                        补充{{ clarificationLabel(message) }}
                      </span>
                      <div
                        v-if="message.clarification.options.length"
                        class="clarify-options"
                      >
                        <button
                          v-for="option in message.clarification.options"
                          :key="option"
                          type="button"
                          :disabled="chat.streaming"
                          @click.stop="chooseClarification(message, option)"
                        >
                          {{ option }}
                        </button>
                      </div>
                      <div v-else class="clarify-input">
                        <el-input
                          v-model="clarifyInputs[message.localId]"
                          size="small"
                          maxlength="60"
                          placeholder="输入补充信息"
                          @keydown.enter.prevent="submitClarificationInput(message)"
                        />
                        <el-button
                          size="small"
                          type="primary"
                          :disabled="!clarifyInputs[message.localId]?.trim()"
                          @click.stop="submitClarificationInput(message)"
                        >
                          继续
                        </el-button>
                      </div>
                    </div>

                    <div
                      v-if="message.warnings.length"
                      class="warning-note"
                      :class="{ 'is-single': message.warnings.length === 1 }"
                      role="note"
                    >
                      <span class="warning-title">提示</span>
                      <p v-if="message.warnings.length === 1" class="warning-single">
                        {{ message.warnings[0] }}
                      </p>
                      <ul v-else class="warning-list">
                        <li v-for="(warning, warningIndex) in message.warnings" :key="warningIndex">
                          {{ warning }}
                        </li>
                      </ul>
                    </div>

                    <footer
                      v-if="
                        message.status === 'complete' ||
                        message.status === 'error' ||
                        message.status === 'aborted'
                      "
                      class="answer-foot"
                    >
                      <div v-if="auth.isAdmin && message.status === 'complete'" class="answer-meta">
                        <span :title="tokenTitle(message)">
                          {{ formatLatency(message.latencyMs) }}
                        </span>
                        <span v-if="message.isAbstained" class="meta-muted">已拒答</span>
                        <span v-if="message.degraded" class="meta-muted">降级</span>
                      </div>

                      <div class="answer-actions">
                        <button
                          v-if="message.status === 'complete' && matchedScenarioForMessage(message)"
                          type="button"
                          class="text-action is-assist"
                          @click.stop="openMessageAssistance(message)"
                        >
                          按我的情况核对
                        </button>
                        <button
                          v-if="
                            (message.status === 'complete' || message.status === 'aborted') &&
                            message.citations.length
                          "
                          type="button"
                          class="text-action"
                          @click.stop="openSourcePanel(message)"
                        >
                          原文依据 {{ message.citations.length }}
                        </button>
                        <button
                          v-if="message.content"
                          type="button"
                          class="text-action"
                          @click.stop="copyAnswer(message)"
                        >
                          {{ copiedId === message.localId ? '已复制' : '复制回答' }}
                        </button>
                        <button
                          v-if="message.localId === lastAssistantId"
                          type="button"
                          class="text-action"
                          :disabled="chat.streaming || chat.sessionLoading"
                          @click.stop="regenerate(message)"
                        >
                          重新生成
                        </button>
                        <span
                          v-if="message.status === 'complete' && message.feedback"
                          class="feedback-done"
                        >
                          {{ RATING_LABELS[message.feedback] ?? message.feedback }}
                        </span>
                        <template
                          v-else-if="
                            message.status === 'complete' &&
                            (message.recordId || !auth.isAuthenticated)
                          "
                        >
                          <button
                            type="button"
                            class="text-action"
                            :disabled="helpfulSubmittingId === message.localId"
                            @click.stop="submitHelpful(message)"
                          >
                            有用
                          </button>
                          <button
                            type="button"
                            class="text-action"
                            @click.stop="openFeedback(message)"
                          >
                            无用
                          </button>
                        </template>
                      </div>
                    </footer>
                  </div>
                </div>
              </template>
            </div>

            <p v-if="chat.sessionLoading" class="thread-status">载入中…</p>
            <ErrorBanner
              v-if="chat.sessionError"
              class="thread-error-banner"
              :message="chat.sessionError"
              compact
            />
            <div class="scroll-tail" aria-hidden="true"></div>
          </div>
        </div>

        <div v-if="chat.messages.length" class="composer-dock">
          <div class="composer-wrap">
            <ChatComposer
              ref="composerRef"
              :model-value="draft"
              :grade="chat.grade"
              :student-type="chat.studentType"
              :mode="chat.effectiveMode"
              :streaming="chat.streaming"
              :grades="gradeOptions"
              :student-types="studentTypes"
              :is-admin="auth.isAdmin"
              @update:model-value="updateDraft"
              @update:grade="updateGrade"
              @update:student-type="updateStudentType"
              @update:mode="updateMode"
              @send="sendQuestion"
              @stop="chat.stop"
            />
          </div>
        </div>
      </main>

      <aside
        v-if="sourcePanelOpen && sourceCitations.length > 0"
        class="source-panel open"
        aria-label="原文依据"
      >
        <div class="source-panel-inner">
          <header class="source-panel-head">
            <div class="source-panel-heading">
              <span class="source-panel-title">原文依据</span>
              <span class="source-panel-count">{{ sourceCitations.length }}</span>
              <span
                v-if="assistantMessages.length > 1 && selectedAssistantRound"
                class="source-panel-round"
              >
                第 {{ selectedAssistantRound }} 轮
              </span>
            </div>
            <button
              type="button"
              class="close-button"
              title="收起"
              aria-label="收起原文依据"
              @click="closeSourcePanel"
            >
              <svg viewBox="0 0 12 12" aria-hidden="true">
                <path d="m3 3 6 6M9 3 3 9" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.2" />
              </svg>
            </button>
          </header>
          <div class="source-panel-body">
            <SourcePanel
              :citations="sourceCitations"
              :active-index="activeCitationIndex"
              :pulse-token="citationPulse"
              @select="selectCitationFromPanel"
            />
          </div>
        </div>
      </aside>
    </div>

    <el-drawer
      v-model="sessionDrawer"
      direction="ltr"
      size="min(320px, 86vw)"
      :with-header="false"
      class="chat-drawer"
    >
      <SessionSidebar
        :sessions="chat.sessions"
        :active-id="chat.currentSessionId"
        :loading="chat.sessionsLoading"
        :error="chat.sessionsError"
        @create="createSession"
        @select="openSession"
        @remove="removeSession"
        @close="sessionDrawer = false"
      />
    </el-drawer>

    <FeedbackDialog
      v-model="feedbackVisible"
      :record-id="feedbackTarget?.recordId ?? null"
      @submitted="handleFeedbackSubmitted"
    />

    <AssistanceDrawer
      v-model="assistDrawerVisible"
      :rule-key="assistRuleKey"
      :qa-record-id="assistQaRecordId"
      @navigate-source="handleAssistanceNavigateSource"
    />
  </section>
</template>

<style scoped>
.chat-page {
  display: flex;
  flex-direction: column;
  height: calc(100vh - var(--nav-height));
  height: calc(100dvh - var(--nav-height));
  overflow: hidden;
  background: var(--surface);
}

.chat-layout {
  display: flex;
  flex: 1;
  min-height: 0;
}

.chat-main {
  position: relative;
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  container-type: inline-size;
}

.chat-float-tools {
  position: absolute;
  top: 10px;
  left: 14px;
  z-index: 20;
  display: flex;
  gap: 3px;
  padding: 3px;
  background: rgba(255, 255, 255, 0.78);
  border: 1px solid rgba(16, 24, 40, 0.07);
  border-radius: 999px;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.9),
    0 8px 22px -18px rgba(30, 58, 95, 0.45);
  backdrop-filter: blur(12px) saturate(1.15);
  transition:
    background-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.chat-float-tools:hover {
  background: rgba(255, 255, 255, 0.92);
  box-shadow:
    inset 0 1px 0 #fff,
    0 10px 24px -16px rgba(30, 58, 95, 0.38);
}

.float-button {
  display: grid;
  width: 31px;
  height: 31px;
  padding: 0;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 50%;
  cursor: pointer;
  place-items: center;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

.float-button:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.float-button:active {
  transform: scale(0.94);
}

.float-button svg {
  width: 16px;
  height: 16px;
}

.chat-scroll {
  position: relative;
  flex: 1;
  padding: 6px clamp(16px, 3vw, 32px) 34px;
  overflow-x: hidden;
  overflow-y: auto;
}

.chat-scroll.is-empty {
  display: flex;
  padding-bottom: 10vh;
  background-color: var(--surface);
  background-image:
    radial-gradient(620px 340px at 50% 34%, rgba(30, 58, 95, 0.075), transparent 70%),
    radial-gradient(420px 280px at 58% 27%, rgba(178, 58, 43, 0.04), transparent 72%),
    radial-gradient(780px 420px at 48% 16%, rgba(214, 178, 122, 0.12), transparent 74%);
}

.empty-backdrop {
  position: absolute;
  inset: 0;
  z-index: 0;
  overflow: hidden;
  pointer-events: none;
}

.empty-backdrop::before {
  position: absolute;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  content: '';
  background-image: radial-gradient(rgba(30, 58, 95, 0.1) 0.65px, transparent 0.8px);
  background-size: 20px 20px;
  opacity: 0.5;
  mask-image: radial-gradient(ellipse 56% 48% at 50% 36%, #000 0%, transparent 74%);
}

.empty-backdrop::after {
  position: absolute;
  inset: -12% -8%;
  z-index: 0;
  pointer-events: none;
  content: '';
  background:
    radial-gradient(420px 300px at 28% 42%, rgba(30, 58, 95, 0.07), transparent 70%),
    radial-gradient(360px 280px at 72% 34%, rgba(214, 178, 122, 0.12), transparent 72%),
    radial-gradient(320px 220px at 54% 62%, rgba(178, 58, 43, 0.035), transparent 74%);
  opacity: 0.85;
  filter: blur(2px);
  animation: chat-ambient-breathe 18s ease-in-out infinite alternate;
  will-change: transform, opacity;
}

.empty-state {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  width: 100%;
  max-width: 780px;
  padding: 0 4px;
  margin: auto;
}

.hero-copy {
  text-align: center;
}

.empty-state h1 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: clamp(30px, 3.2vw, 36px);
  font-weight: 600;
  line-height: 1.35;
  letter-spacing: 0.005em;
  text-wrap: balance;
  animation: hero-title-in 480ms var(--ease) both;
}

.hero-rule {
  display: flex;
  gap: 8px;
  align-items: center;
  width: 108px;
  margin: 16px auto 32px;
}

.hero-rule::before,
.hero-rule::after {
  flex: 1;
  height: 1px;
  content: '';
  background: linear-gradient(90deg, transparent, rgba(30, 58, 95, 0.26));
  animation: hero-rule-in 520ms var(--ease) 120ms both;
}

.hero-rule::before {
  transform-origin: right center;
}

.hero-rule::after {
  background: linear-gradient(90deg, rgba(30, 58, 95, 0.26), transparent);
  transform-origin: left center;
}

.hero-rule i {
  width: 5px;
  height: 5px;
  background: var(--cinnabar);
  opacity: 0.72;
  transform: rotate(45deg);
  animation: hero-diamond-in 520ms cubic-bezier(0.34, 1.56, 0.64, 1) 220ms
    both;
}

.empty-composer {
  width: 100%;
}

.overview-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 14px;
  align-items: center;
  justify-content: center;
  width: 100%;
  padding: 15px 18px;
  margin-top: 22px;
  background: rgba(255, 255, 255, 0.52);
  border: 1px solid rgba(16, 24, 40, 0.07);
  border-radius: 16px;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.72);
  backdrop-filter: blur(8px);
}

.overview-label {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  letter-spacing: 0.05em;
  white-space: nowrap;
}

.overview-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  align-items: center;
}

.overview-pill {
  display: inline-flex;
  gap: 5px;
  align-items: baseline;
  padding: 5px 11px;
  color: var(--ink-faint);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 13px;
  white-space: nowrap;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

.overview-pill strong {
  color: var(--indigo);
  font-family: var(--font-mono);
  font-size: 14px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.overview-pill::after {
  content: '→';
  color: var(--indigo);
  font-size: 12px;
  opacity: 0.42;
  transition:
    opacity var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

.overview-pill:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.18);
  box-shadow: 0 6px 14px -10px rgba(30, 58, 95, 0.35);
  transform: translateY(-1px);
}

.overview-pill:hover::after {
  opacity: 1;
  transform: translateX(2px);
}

.conversation {
  width: 100%;
  max-width: 780px;
  padding: 16px 0 6px;
  margin: 0 auto;
}

.conversation-head {
  display: flex;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
  min-height: 32px;
  padding: 0 8px 12px 0;
}

.conversation-title {
  min-width: 0;
  overflow: hidden;
  color: var(--ink-faint);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conversation-live {
  display: inline-flex;
  flex: 0 0 auto;
  gap: 7px;
  align-items: center;
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.conversation-live i {
  width: 6px;
  height: 6px;
  background: var(--indigo);
  border-radius: 50%;
  animation: live-breathe 1.6s var(--ease) infinite;
}

.turn + .turn {
  margin-top: 30px;
}

.turn.is-user {
  display: flex;
  justify-content: flex-end;
}

.user-bubble {
  max-width: 78%;
  padding: 10px 16px 12px;
  background: linear-gradient(160deg, #f2f6fa 0%, #e9eff6 100%);
  border: 1px solid rgba(30, 58, 95, 0.08);
  border-radius: 18px 18px 5px 18px;
  box-shadow: 0 8px 20px -18px rgba(30, 58, 95, 0.38);
}

.user-kicker {
  display: block;
  margin-bottom: 3px;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  letter-spacing: 0.16em;
  line-height: 1.4;
}

.user-text {
  margin: 0;
  color: var(--ink);
  font-size: 15px;
  line-height: 1.8;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.assistant-row {
  display: flex;
  gap: 12px;
  align-items: flex-start;
}

.assistant-mark {
  display: grid;
  flex: 0 0 auto;
  width: 26px;
  height: 26px;
  margin-top: 2px;
  color: #fff;
  background: linear-gradient(150deg, #33587f, #17304d);
  border-radius: 8px;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.18),
    0 3px 8px -4px rgba(30, 58, 95, 0.4);
  font-family: var(--font-serif);
  font-size: 12px;
  font-weight: 600;
  place-items: center;
}

.assistant-main {
  flex: 1;
  min-width: 0;
}

.streaming-line {
  display: flex;
  gap: 9px;
  align-items: center;
  padding: 6px 0;
  color: var(--ink-faint);
  font-size: 13px;
}

.streaming-line i {
  width: 6px;
  height: 6px;
  background: var(--indigo);
  border-radius: 50%;
  animation: live-breathe 1.6s var(--ease) infinite;
}

.stream-cursor {
  display: inline-block;
  width: 2px;
  height: 15px;
  margin-left: 2px;
  vertical-align: -2px;
  background: var(--indigo);
  border-radius: 1px;
  animation: cursor-blink 0.9s steps(2, start) infinite;
}

.stream-note {
  padding: 9px 12px;
  margin: 12px 0 0;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border: 1px solid rgba(16, 24, 40, 0.04);
  border-radius: 10px;
  font-size: 13px;
}

.stream-note.is-error {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-color: rgba(178, 58, 43, 0.1);
}

.clarify-box {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  padding: 11px 13px;
  margin-top: 14px;
  background: linear-gradient(180deg, #fff, #fbfaf6);
  border: 1px solid rgba(30, 58, 95, 0.09);
  border-radius: 12px;
  box-shadow: 0 4px 14px -14px rgba(30, 58, 95, 0.3);
}

.clarify-label {
  color: var(--ink-faint);
  font-size: 13px;
}

.clarify-options {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.clarify-options button {
  padding: 5px 11px;
  color: var(--ink-soft);
  background: #f4f2ec;
  border: 1px solid transparent;
  border-radius: 999px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.clarify-options button:hover:not(:disabled) {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.1);
}

.clarify-options button:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.clarify-input {
  display: flex;
  flex: 1;
  gap: 6px;
  align-items: center;
  min-width: 220px;
}

.stream-error-banner {
  margin-top: 12px;
}

.thread-error-banner {
  margin: 10px 0;
}

.warning-note {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 13px;
  margin-top: 14px;
  background: linear-gradient(180deg, #fff, #fbfaf6);
  border: 1px solid rgba(30, 58, 95, 0.09);
  border-radius: 12px;
  box-shadow: 0 4px 14px -14px rgba(30, 58, 95, 0.3);
}

.warning-note.is-single {
  flex-direction: row;
  gap: 8px;
  align-items: baseline;
}

.warning-title {
  flex: 0 0 auto;
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 600;
}

.warning-single {
  margin: 0;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.7;
  overflow-wrap: anywhere;
}

.warning-list {
  padding-left: 17px;
  margin: 0;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.7;
}

.answer-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
  padding-top: 10px;
  margin-top: 12px;
  border-top: 1px solid var(--line);
}

.answer-meta,
.answer-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
}

.answer-meta {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.01em;
}

.meta-muted {
  color: var(--ink-muted);
}

.answer-actions {
  gap: 2px;
  margin-left: auto;
}

.text-action {
  padding: 3px 9px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.text-action:hover:not(:disabled) {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.text-action:disabled {
  cursor: wait;
  opacity: 0.5;
}

.text-action.is-assist {
  color: var(--indigo);
  background: var(--indigo-faint);
  font-weight: 500;
}

.text-action.is-assist:hover:not(:disabled) {
  color: #fff;
  background: var(--indigo);
}

.feedback-done {
  padding: 3px 7px;
  color: var(--ink-muted);
  font-size: 13px;
}

.thread-status {
  padding: 10px 0;
  margin: 0;
  color: var(--ink-faint);
  font-size: 13px;
  text-align: center;
}

.thread-status.is-error {
  color: var(--cinnabar);
}

.scroll-tail {
  height: 12px;
}

.composer-dock {
  flex: 0 0 auto;
  padding: 8px clamp(16px, 3vw, 32px) 20px;
  background: linear-gradient(
    180deg,
    rgba(255, 255, 255, 0) 0%,
    rgba(255, 255, 255, 0.94) 34%,
    var(--surface) 100%
  );
}

.composer-wrap {
  max-width: 780px;
  margin: 0 auto;
}

.source-panel {
  display: flex;
  flex: 0 0 0;
  flex-direction: column;
  width: 0;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
  background: linear-gradient(180deg, #fbfaf6 0%, #ffffff 150px);
  border-left: 1px solid transparent;
  opacity: 0;
  transition:
    flex-basis var(--dur-slow) var(--ease),
    width var(--dur-slow) var(--ease),
    opacity var(--dur) var(--ease);
}

.source-panel.open {
  flex-basis: 372px;
  width: 372px;
  border-left-color: var(--line);
  box-shadow: inset 10px 0 24px -26px rgba(30, 58, 95, 0.4);
  opacity: 1;
}

.source-panel-inner {
  display: flex;
  flex: 1;
  flex-direction: column;
  width: 372px;
  min-width: 372px;
  min-height: 0;
}

.source-panel-head {
  display: flex;
  flex: 0 0 auto;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
  padding: 15px 14px 12px 18px;
  background: rgba(255, 255, 255, 0.6);
  border-bottom: 1px solid var(--line);
  backdrop-filter: blur(8px);
}

.source-panel-heading {
  display: flex;
  gap: 8px;
  align-items: baseline;
  min-width: 0;
}

.source-panel-title {
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 0.03em;
}

.source-panel-count {
  padding: 1px 7px;
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border: 1px solid rgba(178, 58, 43, 0.1);
  border-radius: 999px;
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  line-height: 1.7;
}

.source-panel-round {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.close-button {
  display: grid;
  flex: 0 0 auto;
  width: 28px;
  height: 28px;
  padding: 0;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 8px;
  cursor: pointer;
  place-items: center;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.close-button:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.close-button svg {
  width: 10px;
  height: 10px;
}

.source-panel-body {
  flex: 1;
  padding: 14px 14px 20px;
  overflow-y: auto;
}

@keyframes live-breathe {
  0%,
  100% {
    opacity: 0.45;
    box-shadow: 0 0 0 0 rgba(30, 58, 95, 0.18);
  }
  50% {
    opacity: 1;
    box-shadow: 0 0 0 4px rgba(30, 58, 95, 0);
  }
}

@keyframes chat-ambient-breathe {
  from {
    opacity: 0.62;
    transform: translate3d(-1.5%, 0, 0) scale(1);
  }
  to {
    opacity: 1;
    transform: translate3d(1.5%, -1.5%, 0) scale(1.06);
  }
}

@keyframes hero-title-in {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes hero-rule-in {
  from {
    opacity: 0.2;
    transform: scaleX(0);
  }
  to {
    opacity: 1;
    transform: scaleX(1);
  }
}

@keyframes hero-diamond-in {
  from {
    opacity: 0;
    transform: rotate(45deg) scale(0);
  }
  to {
    opacity: 0.72;
    transform: rotate(45deg) scale(1);
  }
}

@keyframes cursor-blink {
  0% {
    opacity: 1;
  }
  100% {
    opacity: 0;
  }
}

@container (max-width: 960px) {
  .conversation-head {
    padding-left: 84px;
  }
}

@media (max-width: 1100px) {
  .source-panel-inner {
    width: 100%;
    min-width: 0;
  }

  .source-panel {
    position: fixed;
    top: var(--nav-height);
    right: 0;
    bottom: 0;
    z-index: 40;
    flex-basis: auto;
    width: min(380px, 94vw);
    border-left: 1px solid var(--line);
    box-shadow: var(--shadow-pop);
    opacity: 0;
    pointer-events: none;
    transform: translateX(100%);
    transition:
      transform var(--dur-slow) var(--ease),
      opacity var(--dur) var(--ease);
  }

  .source-panel.open {
    width: min(380px, 94vw);
    opacity: 1;
    pointer-events: auto;
    transform: translateX(0);
  }
}

@media (max-width: 760px) {
  .chat-float-tools {
    top: 8px;
    left: 8px;
  }

  .float-button {
    width: 29px;
    height: 29px;
  }

  .chat-scroll {
    padding: 4px 14px 28px;
  }

  .empty-state h1 {
    font-size: 30px;
  }

  .overview-strip {
    gap: 8px;
    padding: 13px 14px;
    margin-top: 18px;
  }

  .conversation-head {
    padding: 0 4px 10px 84px;
  }

  .hero-rule {
    width: 92px;
    margin: 14px auto 22px;
  }

  .conversation {
    padding-top: 14px;
  }

  .turn + .turn {
    margin-top: 26px;
  }

  .user-bubble {
    max-width: 90%;
    padding: 9px 13px 10px;
  }

  .user-text {
    font-size: 14.5px;
  }

  .assistant-row {
    gap: 9px;
  }

  .assistant-mark {
    width: 23px;
    height: 23px;
    border-radius: 7px;
    font-size: 12px;
  }

  .composer-dock {
    padding: 6px 12px 12px;
  }

  .source-panel-head {
    padding: 13px 12px 11px 15px;
  }

  .source-panel-body {
    padding: 12px 12px 18px;
  }

  .answer-foot {
    align-items: flex-start;
    flex-direction: column;
  }

  .clarify-input {
    min-width: 100%;
  }
}

@media (prefers-reduced-motion: reduce) {
  .empty-backdrop::after,
  .empty-state h1,
  .hero-rule::before,
  .hero-rule::after,
  .hero-rule i {
    animation: none;
  }

  .overview-pill:hover {
    transform: none;
  }

  .overview-pill:hover::after {
    transform: none;
  }
}
</style>

<style>
.chat-drawer .el-drawer__body {
  padding: 0;
  overflow: hidden;
}
</style>
