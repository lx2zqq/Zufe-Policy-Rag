import { computed, ref } from 'vue'
import { defineStore } from 'pinia'

import { useAuthStore } from '@/stores/auth'
import { createFeedback } from '@/api/feedback'
import type { IssueTag, Rating } from '@/api/feedback'
import {
  deleteSession as deleteSessionApi,
  getSession,
  listSessions,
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
  const mode = ref<RequestQaMode>('AUTO')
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
    stop()
    sessionLoadSeq += 1
    currentSessionId.value = null
    messages.value = []
    sessionLoading.value = false
    sessionError.value = ''
    streamError.value = ''
  }

  async function openSession(sessionId: number): Promise<void> {
    if (!auth.isAuthenticated) {
      return
    }
    stop()
    const loadId = ++sessionLoadSeq
    sessionLoading.value = true
    sessionError.value = ''
    streamError.value = ''
    try {
      const detail = await getSession(sessionId)
      if (loadId !== sessionLoadSeq) {
        return
      }
      currentSessionId.value = detail.session.id
      messages.value = buildHistoryMessages(detail.records)
    } catch (error) {
      if (loadId !== sessionLoadSeq) {
        return
      }
      sessionError.value = errorMessage(error, '会话详情加载失败')
    } finally {
      if (loadId === sessionLoadSeq) {
        sessionLoading.value = false
      }
    }
  }

  /**
   * 清理跨账号/跨页残留状态：中止流式生成、清空会话与消息、恢复默认模式。
   * 由退出登录、登录/注册成功和 401 全局回调统一调用。
   */
  function reset(): void {
    stop()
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
  }

  async function removeSession(sessionId: number): Promise<void> {
    const wasCurrent = currentSessionId.value === sessionId
    if (wasCurrent) {
      // 正在查看的会话被删除前先中止流式，避免后端落库与删除操作竞争。
      stop()
    }
    await deleteSessionApi(sessionId)
    sessions.value = sessions.value.filter((item) => item.id !== sessionId)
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
        {
          onTrace: (trace: StreamTracePayload) => {
            if (!isCurrentRun()) {
              return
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
            assistant.content += delta
          },
          onDone: (done: StreamDonePayload) => {
            if (!isCurrentRun()) {
              return
            }
            doneReceived = true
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
        },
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

  function applyDonePayload(
    assistant: ChatMessage,
    done: StreamDonePayload,
    origin: string,
  ): void {
    if (done.error) {
      settleRunningTraceSteps(assistant.traceSteps, 'error')
      assistant.status = 'error'
      assistant.error = done.error.message
      return
    }
    settleRunningTraceSteps(assistant.traceSteps, 'ok')
    assistant.status = 'complete'
    // 以最终 done.answer 为准，校准流式拼接过程中可能缺失/重复的正文。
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
    assistant.recordId = done.qa_record_id ?? done.record_id ?? undefined
    assistant.mode =
      done.mode ?? (effectiveMode.value === 'AUTO' ? undefined : effectiveMode.value)
    if (done.session_id !== null) {
      assistant.sessionId = done.session_id
      currentSessionId.value = done.session_id
    }
    assistant.hasVersionConflict = done.has_version_conflict
    assistant.isAbstained = done.is_abstained
    assistant.degraded = done.degraded
    assistant.latencyMs = done.latency_ms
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

  function stop(): void {
    streamRunId += 1
    streaming.value = false
    for (const message of messages.value) {
      if (message.role === 'assistant' && message.status === 'streaming') {
        settleRunningTraceSteps(message.traceSteps, 'skipped')
        message.status = 'aborted'
        message.error = '已停止生成'
      }
    }
    if (controller) {
      const active = controller
      controller = null
      active.abort()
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

  function buildHistoryMessages(records: QaRecordItem[]): ChatMessage[] {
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
      result.push({
        localId: nextId('assistant'),
        role: 'assistant',
        content: stripLegacyWarningSuffix(record.answer, warnings),
        mode: record.mode,
        recordId: record.id,
        sessionId: currentSessionId.value ?? undefined,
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
        status: 'complete',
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
