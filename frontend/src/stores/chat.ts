import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { useAuthStore } from '@/stores/auth'
import { ApiRequestError } from '@/api/http'
import { createFeedback } from '@/api/feedback'
import type { IssueTag, Rating } from '@/api/feedback'
import {
  cancelRecordStream,
  deleteSession as deleteSessionApi,
  getSession,
  listSessions,
  resumeRecordStream,
  streamAsk,
} from '@/api/qa'
import type {
  Citation,
  Clarification,
  ClarificationSlot,
  EvidenceCounts,
  QaMode,
  QaRecordItem,
  QaSessionSummary,
  RequestQaMode,
  StreamDonePayload,
  StreamHandlers,
  StreamSessionPayload,
  StreamTracePayload,
} from '@/api/qa'
import { errorMessage, sanitizeWarningText } from '@/utils/display'
import {
  evidenceCountsFromCitations,
  extractFallbackReasonFromSteps,
  parseEvidenceCounts,
  traceEvidenceCounts,
  traceFallbackReason,
  traceHasFallback,
  traceStepFromEvent,
  traceStepsFromHistory,
} from '@/utils/trace'
import type { TraceStepView } from '@/utils/trace'

export type ChatMessageStatus = 'complete' | 'streaming' | 'aborted' | 'error'

export interface ChatMessage {
  localId: string
  role: 'user' | 'assistant'
  content: string
  mode?: QaMode
  recordId?: number
  sessionId?: number
  citations: Citation[]
  traceSteps: TraceStepView[]
  evidenceCounts?: EvidenceCounts | null
  clarification?: Clarification | null
  clarificationOrigin?: string
  clarificationSlot?: ClarificationSlot
  // 反问补充时实际发送并落库的问题，重试时优先使用，避免展示文本与请求不一致。
  sentQuestion?: string
  clarificationAsked?: boolean
  hasVersionConflict?: boolean
  isAbstained?: boolean
  degraded?: boolean
  latencyMs?: number | null
  promptTokens?: number | null
  completionTokens?: number | null
  warnings: string[]
  status: ChatMessageStatus
  error?: string
  feedback?: Rating | null
  fallbackReason?: string | null
  createdAt?: string
}

let sequence = 0

const HIDDEN_TRACE_STAGES = new Set(['fallback_suppressed'])
const DRAFTS_STORAGE_KEY = 'zufe_policy_chat_drafts_v1'
const MODE_STORAGE_KEY = 'zufe_policy_chat_mode_v1'
const VALID_REQUEST_MODES = new Set<RequestQaMode>(['AUTO', 'G0', 'G1', 'G2', 'G3'])

function draftBucketKey(sessionId: number | null): string {
  return sessionId && sessionId > 0 ? String(sessionId) : 'new'
}

function readStoredDrafts(): Record<string, string> {
  if (typeof window === 'undefined') {
    return {}
  }
  try {
    const raw = window.sessionStorage.getItem(DRAFTS_STORAGE_KEY)
    if (!raw) {
      return {}
    }
    const parsed: unknown = JSON.parse(raw)
    if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
      return {}
    }
    const result: Record<string, string> = {}
    for (const [key, value] of Object.entries(parsed)) {
      if (typeof value === 'string' && value.length > 0) {
        result[key] = value
      }
    }
    return result
  } catch {
    return {}
  }
}

function persistStoredDrafts(drafts: Record<string, string>): void {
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
    // 忽略无痕模式或配额异常。
  }
}

function readStoredMode(): RequestQaMode {
  if (typeof window === 'undefined') {
    return 'AUTO'
  }
  try {
    const raw = window.sessionStorage.getItem(MODE_STORAGE_KEY)
    if (raw && VALID_REQUEST_MODES.has(raw as RequestQaMode)) {
      return raw as RequestQaMode
    }
  } catch {
    // 忽略存储读取异常。
  }
  return 'AUTO'
}

function persistStoredMode(nextMode: RequestQaMode): void {
  if (typeof window === 'undefined') {
    return
  }
  try {
    if (nextMode === 'AUTO') {
      window.sessionStorage.removeItem(MODE_STORAGE_KEY)
    } else {
      window.sessionStorage.setItem(MODE_STORAGE_KEY, nextMode)
    }
  } catch {
    // 忽略存储写入异常。
  }
}

/** 把反问选项/自由输入中的口语类别归一为后端规范名称，避免污染过滤条件。 */
export function normalizeStudentType(value: string): string {
  const text = value.trim()
  if (!text) {
    return ''
  }
  const exact: Record<string, string> = {
    博士: '博士研究生',
    博士生: '博士研究生',
    博士研究生: '博士研究生',
    学术型博士: '博士研究生',
    专业型博士: '博士研究生',
    硕士: '硕士研究生',
    硕士生: '硕士研究生',
    硕士研究生: '硕士研究生',
    学术型硕士: '硕士研究生',
    专业型硕士: '硕士研究生',
    学术硕士: '硕士研究生',
    专业硕士: '硕士研究生',
    学硕: '硕士研究生',
    专硕: '硕士研究生',
    研究生: '研究生',
    本科: '本科生',
    本科生: '本科生',
  }
  if (exact[text]) {
    return exact[text]
  }
  if (text.includes('继续教育') || text.includes('自考') || text.includes('成教')) {
    return '继续教育本科生'
  }
  if (text.includes('博士')) {
    return '博士研究生'
  }
  if (text.includes('硕士')) {
    return '硕士研究生'
  }
  if (text.includes('研究生')) {
    return '研究生'
  }
  if (text.includes('本科')) {
    return '本科生'
  }
  return text.slice(0, 20)
}

function nextId(prefix: string): string {
  sequence += 1
  return `${prefix}-${Date.now()}-${sequence}`
}

function createUserMessage(content: string): ChatMessage {
  return {
    localId: nextId('user'),
    role: 'user',
    content,
    citations: [],
    traceSteps: [],
    evidenceCounts: null,
    warnings: [],
    status: 'complete',
  }
}

function createAssistantMessage(): ChatMessage {
  return {
    localId: nextId('assistant'),
    role: 'assistant',
    content: '',
    citations: [],
    traceSteps: [],
    evidenceCounts: null,
    warnings: [],
    status: 'streaming',
  }
}

export const useChatStore = defineStore('chat', () => {
  const auth = useAuthStore()
  const sessions = ref<QaSessionSummary[]>([])
  const sessionsLoading = ref(false)
  const sessionsError = ref('')
  const messages = ref<ChatMessage[]>([])
  const currentSessionId = ref<number | null>(null)
  const sessionLoading = ref(false)
  const sessionError = ref('')
  const streaming = ref(false)
  const streamError = ref('')
  const mode = ref<RequestQaMode>(readStoredMode())
  const drafts = ref<Record<string, string>>(readStoredDrafts())
  const grade = ref('')
  const studentType = ref('本科生')
  // 仅提问框主动选择或反问确认时标记为显式，账号资料默认值不覆盖问题中的群体词。
  const studentTypeExplicit = ref(false)
  const slotOwner = ref<string | null>(null)

  let controller: AbortController | null = null
  // 流式代次锁：stop / 新会话 / 切换会话都会让旧回调立刻失效。
  let streamRunId = 0
  // 会话加载代次锁：快速切换会话时只接受最后一次请求的结果。
  let sessionLoadSeq = 0

  const hasMessages = computed(() => messages.value.length > 0)
  const canSend = computed(() => !streaming.value && !sessionLoading.value)
  const effectiveMode = computed<RequestQaMode>(() =>
    auth.isAdmin ? mode.value : 'AUTO',
  )

  function initializeSlots(
    defaultGrade: string | null,
    defaultStudentType: string,
    ownerKey: string | number = '',
  ): void {
    const owner = `${ownerKey}:${defaultGrade ?? ''}:${defaultStudentType || '本科生'}`
    if (slotOwner.value === owner) {
      return
    }
    slotOwner.value = owner
    grade.value = defaultGrade ?? ''
    studentType.value = normalizeStudentType(defaultStudentType || '本科生') || '本科生'
    studentTypeExplicit.value = false
  }

  /**
   * 个人资料变更后同步问答槽位，避免 KeepAlive 缓存的问答页继续使用旧年级/类别。
   */
  function syncProfileSlots(
    nextGrade: string | null,
    nextStudentType: string,
  ): void {
    grade.value = nextGrade ?? ''
    studentType.value = normalizeStudentType(nextStudentType || '本科生') || '本科生'
    studentTypeExplicit.value = false
    slotOwner.value = `${auth.user?.id ?? ''}:${grade.value}:${studentType.value}`
  }

  function setStudentType(value: string, explicit = true): void {
    const normalized = normalizeStudentType(value)
    studentType.value = normalized
    studentTypeExplicit.value = explicit && Boolean(normalized)
  }

  function setMode(nextMode: RequestQaMode): void {
    mode.value = nextMode
    persistStoredMode(nextMode)
  }

  function getDraft(sessionId: number | null): string {
    return drafts.value[draftBucketKey(sessionId)] ?? ''
  }

  function saveDraft(sessionId: number | null, text: string): void {
    const key = draftBucketKey(sessionId)
    if (!text) {
      if (key in drafts.value) {
        delete drafts.value[key]
        persistStoredDrafts(drafts.value)
      }
      return
    }
    drafts.value[key] = text
    persistStoredDrafts(drafts.value)
  }

  function clearDraft(sessionId: number | null): void {
    saveDraft(sessionId, '')
  }

  async function loadSessions(): Promise<void> {
    if (!auth.isAuthenticated) {
      sessions.value = []
      sessionsLoading.value = false
      sessionsError.value = ''
      return
    }
    sessionsLoading.value = true
    sessionsError.value = ''
    try {
      const result = await listSessions()
      sessions.value = result.items
    } catch (error) {
      sessionsError.value = errorMessage(error, '历史会话加载失败')
    } finally {
      sessionsLoading.value = false
    }
  }

  async function refreshSessionsQuietly(): Promise<void> {
    if (!auth.isAuthenticated) {
      return
    }
    try {
      const result = await listSessions()
      sessions.value = result.items
    } catch {
      // 流式结束后刷新失败不打断当前对话。
    }
  }

  function newSession(): void {
    detachStream()
    sessionLoadSeq += 1
    currentSessionId.value = null
    messages.value = []
    sessionLoading.value = false
    sessionError.value = ''
    streamError.value = ''
  }

  async function openSession(
    sessionId: number,
  ): Promise<{ ok: boolean; status?: number }> {
    if (!auth.isAuthenticated) {
      return { ok: false }
    }
    detachStream()
    const loadId = ++sessionLoadSeq
    sessionLoading.value = true
    sessionError.value = ''
    streamError.value = ''
    try {
      const detail = await getSession(sessionId)
      if (loadId !== sessionLoadSeq) {
        return { ok: false }
      }
      currentSessionId.value = detail.session.id
      messages.value = buildHistoryMessages(detail.records, detail.session.id)
      // 若末尾助手消息仍在后端生成中，立即自动续接 SSE。
      const last = messages.value[messages.value.length - 1]
      if (last?.role === 'assistant' && last.status === 'streaming' && last.recordId) {
        const prevUser = [...messages.value.slice(0, -1)]
          .reverse()
          .find((item) => item.role === 'user')
        const originQuestion = prevUser?.sentQuestion ?? prevUser?.content ?? ''
        void resumeStream(last, originQuestion)
      }
      return { ok: true }
    } catch (error) {
      if (loadId !== sessionLoadSeq) {
        return { ok: false }
      }
      sessionError.value = errorMessage(error, '会话详情加载失败')
      return {
        ok: false,
        status: error instanceof ApiRequestError ? error.status : undefined,
      }
    } finally {
      if (loadId === sessionLoadSeq) {
        sessionLoading.value = false
      }
    }
  }

  /**
   * 清理跨账号/跨页残留状态：仅本地解绑流式订阅（不误停后台已提交任务）、清空会话与草稿。
   * 由退出登录、登录/注册成功和 401 全局回调统一调用。
   */
  function reset(): void {
    detachStream()
    sessionLoadSeq += 1
    sessions.value = []
    sessionsLoading.value = false
    sessionsError.value = ''
    messages.value = []
    currentSessionId.value = null
    sessionLoading.value = false
    sessionError.value = ''
    streamError.value = ''
    slotOwner.value = null
    grade.value = ''
    studentType.value = '本科生'
    studentTypeExplicit.value = false
    mode.value = 'AUTO'
    persistStoredMode('AUTO')
    drafts.value = {}
    persistStoredDrafts(drafts.value)
  }

  async function removeSession(sessionId: number): Promise<void> {
    const wasCurrent = currentSessionId.value === sessionId
    if (wasCurrent) {
      // 删除当前会话先本地解绑；后端 DELETE 接口会取消关联的后台生成任务。
      detachStream()
    }
    await deleteSessionApi(sessionId)
    sessions.value = sessions.value.filter((item) => item.id !== sessionId)
    clearDraft(sessionId)
    if (wasCurrent) {
      newSession()
    }
  }

  async function send(question: string): Promise<void> {
    const normalized = question.trim()
    if (!normalized || streaming.value || sessionLoading.value) {
      return
    }
    const userMessage = createUserMessage(normalized)
    userMessage.sentQuestion = normalized
    messages.value.push(userMessage)
    const assistant = appendMessage(createAssistantMessage())
    await runStream(normalized, false, assistant)
  }

  async function retryAssistant(message: ChatMessage): Promise<void> {
    if (streaming.value || sessionLoading.value || message.role !== 'assistant') {
      return
    }
    const index = messages.value.findIndex((item) => item.localId === message.localId)
    if (index < 0) {
      return
    }
    const previousUser = [...messages.value.slice(0, index)]
      .reverse()
      .find((item) => item.role === 'user')
    const question = previousUser?.sentQuestion ?? previousUser?.content
    if (!question) {
      return
    }
    // 原位复用该条助手消息，避免追加重复的用户提问气泡。
    const target = messages.value[index]
    resetAssistantMessage(target)
    await runStream(question, previousUser?.clarificationAsked ?? false, target)
  }

  async function answerClarification(message: ChatMessage, option: string): Promise<void> {
    if (streaming.value || sessionLoading.value || !message.clarification) {
      return
    }
    const origin = message.clarificationOrigin
    if (!origin) {
      return
    }
    const slot = message.clarification.missing_slot
    const selected = option.trim()
    if (!selected) {
      return
    }

    // 展示文本、发送问题与落库问题保持同一份：都包含用户选择的补充值。
    const followUpQuestion = `${selected}：${origin}`
    if (slot === 'grade') {
      const year = selected.match(/\d{4}/)?.[0]
      if (year) {
        grade.value = year
      }
    } else if (slot === 'student_type') {
      setStudentType(selected, true)
    }

    const userMessage = createUserMessage(followUpQuestion)
    userMessage.sentQuestion = followUpQuestion
    userMessage.clarificationAsked = true
    messages.value.push(userMessage)
    const assistant = appendMessage(createAssistantMessage())
    await runStream(followUpQuestion, true, assistant)
  }

  /**
   * 追加消息并返回数组中的响应式代理。
   * 直接保留 push 前的原始对象会导致流式字段更新不触发视图刷新。
   */
  function appendMessage(message: ChatMessage): ChatMessage {
    messages.value.push(message)
    return messages.value[messages.value.length - 1]
  }

  function buildStreamHandlers(
    assistant: ChatMessage,
    question: string,
    isCurrentRun: () => boolean,
    options: { isResume?: boolean; markDone: () => void },
  ): StreamHandlers {
    let traceResetDone = !options.isResume
    let contentResetDone = !options.isResume

    return {
      onSession: (session: StreamSessionPayload) => {
        if (!isCurrentRun()) {
          return
        }
        assistant.recordId = session.record_id
        assistant.sessionId = session.session_id
        currentSessionId.value = session.session_id
        // 占位会话与记录已落库，立刻静默刷新侧边栏以便用户刷新前也能看到标题。
        void refreshSessionsQuietly()
      },
      onTrace: (trace: StreamTracePayload) => {
        if (!isCurrentRun()) {
          return
        }
        if (!traceResetDone) {
          traceResetDone = true
          assistant.traceSteps = []
        }
        if (trace.stage === 'fallback_suppressed') {
          // AUTO 升级后禁止回退时，同步移除此前已发出的“检索回退”步骤并清空回退原因，统一实时与历史展示。
          removeFallbackSteps(assistant.traceSteps)
          assistant.fallbackReason = null
          return
        }
        // 仅过滤纯内部运维/降级抑制节点，保留路由与检索步骤展示。
        if (HIDDEN_TRACE_STAGES.has(trace.stage)) {
          return
        }
        upsertTraceStep(assistant.traceSteps, trace)
        const counts = parseEvidenceCounts(trace.evidence_counts)
        if (counts) {
          assistant.evidenceCounts = counts
        }
        if (trace.stage === 'fallback_to_g2' || trace.phase === 'fallback') {
          const explicitReason =
            typeof trace.fallback_reason === 'string'
              ? trace.fallback_reason.trim()
              : ''
          const reason =
            explicitReason || extractFallbackReasonFromSteps(assistant.traceSteps)
          if (reason) {
            assistant.fallbackReason = reason
          }
        }
      },
      onCitations: (citations: Citation[]) => {
        if (!isCurrentRun()) {
          return
        }
        assistant.citations = citations
        if (citations.length > 0) {
          assistant.evidenceCounts = evidenceCountsFromCitations(citations)
        }
      },
      onClarification: (clarification: Clarification) => {
        if (!isCurrentRun()) {
          return
        }
        assistant.clarification = clarification
        assistant.clarificationOrigin = question
        assistant.clarificationSlot = clarification.missing_slot
        if (!assistant.content) {
          assistant.content = clarification.question
        }
      },
      onToken: (delta: string) => {
        if (!isCurrentRun()) {
          return
        }
        if (!contentResetDone) {
          contentResetDone = true
          assistant.content = ''
        }
        assistant.content += delta
      },
      onDone: (done: StreamDonePayload) => {
        if (!isCurrentRun()) {
          return
        }
        options.markDone()
        applyDonePayload(assistant, done, question)
        if (done.error) {
          streamError.value = done.error.message
        }
      },
      onError: (error: Error) => {
        if (!isCurrentRun()) {
          return
        }
        settleRunningTraceSteps(assistant.traceSteps, 'error')
        assistant.status = 'error'
        assistant.error = error.message
        streamError.value = error.message
      },
    }
  }

  async function runStream(
    question: string,
    clarificationAsked: boolean,
    assistant: ChatMessage,
  ): Promise<void> {
    const runId = ++streamRunId
    // 新一轮问答接管会话加载，避免迟到的 openSession 结果覆盖当前对话。
    sessionLoadSeq += 1
    sessionLoading.value = false
    streaming.value = true
    streamError.value = ''
    sessionError.value = ''
    const runController = new AbortController()
    controller = runController
    let doneReceived = false
    const isCurrentRun = (): boolean => runId === streamRunId

    const payload = {
      question,
      mode: effectiveMode.value,
      session_id: currentSessionId.value,
      grade: grade.value || null,
      student_type: studentType.value || null,
      student_type_explicit: studentTypeExplicit.value,
      clarification_asked: clarificationAsked,
    }

    try {
      await streamAsk(
        payload,
        buildStreamHandlers(assistant, question, isCurrentRun, {
          markDone: () => {
            doneReceived = true
          },
        }),
        runController.signal,
      )

      if (isCurrentRun() && !doneReceived && assistant.status === 'streaming') {
        settleRunningTraceSteps(assistant.traceSteps, 'error')
        assistant.status = 'error'
        assistant.error = '流式响应提前结束，请重试'
        streamError.value = assistant.error
      }
    } catch (error) {
      if (!isCurrentRun()) {
        return
      }
      if (error instanceof DOMException && error.name === 'AbortError') {
        settleRunningTraceSteps(assistant.traceSteps, 'skipped')
        assistant.status = 'aborted'
        assistant.error = '已停止生成'
      } else {
        settleRunningTraceSteps(assistant.traceSteps, 'error')
        const message = errorMessage(error, '回答生成失败，请稍后重试')
        assistant.status = 'error'
        assistant.error = message
        streamError.value = message
      }
    } finally {
      if (isCurrentRun()) {
        streaming.value = false
        controller = null
        // 每次问答只刷新一次会话列表：放在 finally 统一处理成功与失败。
        void refreshSessionsQuietly()
      }
    }
  }

  async function resumeStream(
    assistant: ChatMessage,
    question: string,
  ): Promise<void> {
    const recordId = assistant.recordId
    if (!recordId) {
      return
    }
    const runId = ++streamRunId
    streaming.value = true
    streamError.value = ''
    const runController = new AbortController()
    controller = runController
    let doneReceived = false
    const isCurrentRun = (): boolean => runId === streamRunId

    try {
      await resumeRecordStream(
        recordId,
        buildStreamHandlers(assistant, question, isCurrentRun, {
          isResume: true,
          markDone: () => {
            doneReceived = true
          },
        }),
        runController.signal,
      )
      if (isCurrentRun() && !doneReceived && assistant.status === 'streaming') {
        settleRunningTraceSteps(assistant.traceSteps, 'error')
        assistant.status = 'error'
        assistant.error = '流式响应提前结束，请重试'
        streamError.value = assistant.error
      }
    } catch (error) {
      if (!isCurrentRun()) {
        return
      }
      if (error instanceof DOMException && error.name === 'AbortError') {
        settleRunningTraceSteps(assistant.traceSteps, 'skipped')
        assistant.status = 'aborted'
        assistant.error = '已停止生成'
      } else {
        settleRunningTraceSteps(assistant.traceSteps, 'error')
        const message = errorMessage(error, '回答续接失败，请刷新或重试')
        assistant.status = 'error'
        assistant.error = message
        streamError.value = message
      }
    } finally {
      if (isCurrentRun()) {
        streaming.value = false
        controller = null
        void refreshSessionsQuietly()
      }
    }
  }

  function applyDonePayload(
    assistant: ChatMessage,
    done: StreamDonePayload,
    origin: string,
  ): void {
    const resolvedRecordId = done.qa_record_id ?? done.record_id ?? undefined
    if (resolvedRecordId !== undefined) {
      assistant.recordId = resolvedRecordId
    }
    if (done.session_id !== null) {
      assistant.sessionId = done.session_id
      currentSessionId.value = done.session_id
    }
    if (typeof done.answer === 'string' && done.answer.length > 0) {
      assistant.content = done.answer
    }
    if (Array.isArray(done.citations)) {
      assistant.citations = done.citations
    }
    const doneCounts = parseEvidenceCounts(done.evidence_counts)
    if (doneCounts) {
      assistant.evidenceCounts = doneCounts
    } else if (
      !assistant.evidenceCounts &&
      Array.isArray(done.citations) &&
      done.citations.length > 0
    ) {
      assistant.evidenceCounts = evidenceCountsFromCitations(done.citations)
    }
    assistant.mode =
      done.mode ?? (effectiveMode.value === 'AUTO' ? undefined : effectiveMode.value)
    assistant.latencyMs = done.latency_ms

    if (done.status === 'aborted') {
      settleRunningTraceSteps(assistant.traceSteps, 'skipped')
      assistant.status = 'aborted'
      assistant.error = '已停止生成'
      return
    }
    if (done.error || done.status === 'failed') {
      settleRunningTraceSteps(assistant.traceSteps, 'error')
      assistant.status = 'error'
      assistant.error = done.error?.message || '回答生成失败，请稍后重试'
      return
    }

    settleRunningTraceSteps(assistant.traceSteps, 'ok')
    assistant.status = 'complete'
    assistant.hasVersionConflict = done.has_version_conflict
    assistant.isAbstained = done.is_abstained
    assistant.degraded = done.degraded
    assistant.promptTokens = done.prompt_tokens ?? done.tokens?.prompt_tokens ?? 0
    assistant.completionTokens = done.completion_tokens ?? done.tokens?.completion_tokens ?? 0
    assistant.warnings = (done.warnings ?? [])
      .map(sanitizeWarningText)
      .filter(Boolean)
    assistant.fallbackReason =
      extractFallbackReasonFromSteps(assistant.traceSteps) ??
      assistant.fallbackReason ??
      null
    if (done.clarification) {
      assistant.clarification = done.clarification
      assistant.clarificationOrigin =
        assistant.clarificationOrigin ?? origin
      assistant.clarificationSlot = done.clarification.missing_slot
      if (!assistant.content) {
        assistant.content = done.clarification.question
      }
    }
  }

  /**
   * 仅本地解绑当前 SSE 订阅（切会话、新对话、登出时使用），绝不取消后端正在生成的任务。
   */
  function detachStream(): void {
    streamRunId += 1
    streaming.value = false
    if (controller) {
      const active = controller
      controller = null
      active.abort()
    }
  }

  /**
   * 用户显式点击「停止生成」：本地中止并同步调用后端取消接口将记录标为 aborted。
   */
  function stop(): void {
    let targetRecordId: number | undefined
    for (const message of messages.value) {
      if (message.role === 'assistant' && message.status === 'streaming') {
        targetRecordId = message.recordId
        settleRunningTraceSteps(message.traceSteps, 'skipped')
        message.status = 'aborted'
        message.error = '已停止生成'
      }
    }
    detachStream()
    if (targetRecordId && auth.isAuthenticated) {
      void cancelRecordStream(targetRecordId)
        .catch(() => {
          // 网络波动下忽略取消请求异常，前端已保持停止态。
        })
        .finally(() => {
          void refreshSessionsQuietly()
        })
    }
  }

  async function submitFeedback(
    message: ChatMessage,
    rating: Rating,
    issueTag?: IssueTag | null,
    comment?: string | null,
  ): Promise<void> {
    if (!auth.isAuthenticated || !message.recordId) {
      return
    }
    await createFeedback({
      qa_record_id: message.recordId,
      rating,
      issue_tag: issueTag ?? null,
      comment: comment?.trim() || null,
    })
    message.feedback = rating
  }

  function buildHistoryMessages(
    records: QaRecordItem[],
    sessionId: number,
  ): ChatMessage[] {
    const result: ChatMessage[] = []
    for (const record of records) {
      result.push({
        ...createUserMessage(record.question),
        sentQuestion: record.question,
        clarificationAsked: record.trace.clarification_asked === true,
        createdAt: record.created_at,
      })
      const clarification = parseClarification(readTraceValue(record.trace, 'clarification'))
      const trace = record.trace
      const warnings = parseWarnings(trace.warnings)
      const rawHistorySteps = traceStepsFromHistory(trace)
      const traceSteps = rawHistorySteps.filter(
        (step) => !step.stage || !HIDDEN_TRACE_STAGES.has(step.stage),
      )
      let status: ChatMessageStatus = 'complete'
      let errorText: string | undefined
      if (record.status === 'streaming') {
        status = 'streaming'
      } else if (record.status === 'aborted') {
        status = 'aborted'
        errorText = '已停止生成'
      } else if (record.status === 'failed') {
        status = 'error'
        const traceError =
          typeof trace.error === 'object' && trace.error !== null && !Array.isArray(trace.error)
            ? (trace.error as { message?: unknown }).message
            : undefined
        errorText =
          record.error_message ||
          (typeof traceError === 'string' && traceError ? traceError : undefined) ||
          '回答生成失败，请重试'
      }
      result.push({
        localId: nextId('assistant'),
        role: 'assistant',
        content: stripLegacyWarningSuffix(record.answer, warnings),
        mode: record.mode,
        recordId: record.id,
        sessionId,
        citations: record.citations,
        traceSteps,
        evidenceCounts: traceEvidenceCounts(trace, record.citations),
        clarification,
        clarificationOrigin: clarification ? record.question : undefined,
        clarificationSlot: clarification?.missing_slot,
        hasVersionConflict: record.has_version_conflict,
        isAbstained: record.is_abstained,
        degraded: trace.degraded === true,
        latencyMs: record.latency_ms,
        promptTokens: record.prompt_tokens,
        completionTokens: record.completion_tokens,
        warnings,
        status,
        error: errorText,
        feedback: record.user_feedback ?? null,
        fallbackReason: traceHasFallback(trace)
          ? (traceFallbackReason(trace) ?? extractFallbackReasonFromSteps(traceSteps))
          : null,
        createdAt: record.created_at,
      })
    }
    return result
  }

  return {
    sessions,
    sessionsLoading,
    sessionsError,
    messages,
    currentSessionId,
    sessionLoading,
    sessionError,
    streaming,
    streamError,
    mode,
    grade,
    studentType,
    studentTypeExplicit,
    hasMessages,
    canSend,
    effectiveMode,
    initializeSlots,
    syncProfileSlots,
    setStudentType,
    setMode,
    getDraft,
    saveDraft,
    clearDraft,
    loadSessions,
    newSession,
    reset,
    openSession,
    removeSession,
    send,
    retryAssistant,
    answerClarification,
    stop,
    submitFeedback,
  }
})

function upsertTraceStep(
  steps: TraceStepView[],
  payload: StreamTracePayload,
): void {
  const next = traceStepFromEvent(payload, steps.length)
  if (payload.stage !== 'agent_step' && next.status !== 'running') {
    for (let idx = steps.length - 1; idx >= 0; idx -= 1) {
      if (steps[idx].stage === payload.stage && steps[idx].status === 'running') {
        steps[idx] = { ...next, key: steps[idx].key }
        return
      }
    }
  }
  steps.push(next)
}

function settleRunningTraceSteps(
  steps: TraceStepView[],
  targetStatus: 'ok' | 'skipped' | 'error',
): void {
  for (const step of steps) {
    if (step.status === 'running') {
      step.status = targetStatus
    }
  }
}

function removeFallbackSteps(steps: TraceStepView[]): void {
  for (let index = steps.length - 1; index >= 0; index -= 1) {
    const step = steps[index]
    if (
      step.phase === 'fallback' ||
      (step.stage === 'agent_step' && step.title === '检索回退')
    ) {
      steps.splice(index, 1)
    }
  }
}

function parseClarification(value: unknown): Clarification | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    return null
  }
  const record = value as Record<string, unknown>
  const slot = record.missing_slot
  if (slot !== 'grade' && slot !== 'student_type' && slot !== 'topic') {
    return null
  }
  if (typeof record.question !== 'string') {
    return null
  }
  const options = Array.isArray(record.options)
    ? record.options.filter((item): item is string => typeof item === 'string')
    : []
  return {
    missing_slot: slot,
    question: record.question,
    options,
  }
}

function resetAssistantMessage(message: ChatMessage): void {
  message.content = ''
  message.citations = []
  message.traceSteps = []
  message.evidenceCounts = null
  message.clarification = null
  message.clarificationOrigin = undefined
  message.clarificationSlot = undefined
  message.hasVersionConflict = false
  message.isAbstained = false
  message.degraded = false
  message.latencyMs = null
  message.promptTokens = null
  message.completionTokens = null
  message.warnings = []
  message.status = 'streaming'
  message.error = undefined
  message.feedback = null
  message.fallbackReason = null
  message.recordId = undefined
}

const LEGACY_WARNING_SUFFIX = /\r?\n\r?\n> 引用校验提示：\r?\n- [\s\S]*$/

function stripLegacyWarningSuffix(answer: string, warnings: string[]): string {
  if (!warnings.length) {
    return answer
  }
  // 旧版本把 warnings 拼进正文末尾，历史会话展示前剥离，避免与提示卡片重复。
  return answer.replace(LEGACY_WARNING_SUFFIX, '')
}

function parseWarnings(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return []
  }
  return value
    .filter((item): item is string => typeof item === 'string' && Boolean(item))
    .map(sanitizeWarningText)
    .filter(Boolean)
}

function readTraceValue(trace: Record<string, unknown>, key: string): unknown {
  return trace[key]
}
