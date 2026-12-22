import type { Rating } from './feedback'
import http from './http'
import { getSSE, postSSE } from './sse'
import type { SSEMessage } from './sse'

export type QaMode = 'G0' | 'G1' | 'G2' | 'G3'
export type QaRecordStatus = 'streaming' | 'completed' | 'aborted' | 'failed'
export type RequestQaMode = QaMode | 'AUTO'
export type AblationMode = 'A1' | 'A2' | 'A3'
export type CitationSourceType = '正式政策' | '时效通知' | '办事指南' | '校历' | '官网实时检索'
export type ClarificationSlot = 'grade' | 'student_type' | 'topic'

export interface Citation {
  index: number
  original_index?: number
  source_type: CitationSourceType
  doc_title: string
  doc_number: string | null
  clause_number: string | null
  status: string
  source_url: string | null
  fetched_at: string | null
  excerpt: string
  doc_id?: number | null
  chunk_id?: number | null
  notice_id?: number | null
  notice_chunk_id?: number | null
}

export interface Clarification {
  missing_slot: ClarificationSlot
  question: string
  options: string[]
}

export interface AskRequest {
  question: string
  session_id?: number | null
  mode?: RequestQaMode
  grade?: string | null
  student_type?: string | null
  student_type_explicit?: boolean
  clarification_asked?: boolean
  ablation?: AblationMode | null
}

export interface AskResponse {
  question: string
  answer: string
  mode: QaMode
  session_id: number | null
  record_id: number | null
  citations: Citation[]
  has_version_conflict: boolean
  is_abstained: boolean
  degraded: boolean
  latency_ms: number
  prompt_tokens: number
  completion_tokens: number
  warnings: string[]
  clarification: Clarification | null
  trace: Record<string, unknown>
}

export interface QaSessionSummary {
  id: number
  title: string
  created_at: string
  updated_at: string
  record_count: number
}

export interface QaSessionListResponse {
  items: QaSessionSummary[]
  total: number
}

export interface QaRecordItem {
  id: number
  question: string
  answer: string
  mode: QaMode
  status?: QaRecordStatus
  error_message?: string | null
  citations: Citation[]
  trace: Record<string, unknown>
  has_version_conflict: boolean
  is_abstained: boolean
  latency_ms: number | null
  prompt_tokens: number | null
  completion_tokens: number | null
  created_at: string
  user_feedback: Rating | null
}

export interface QaRecordCancelResponse {
  record_id: number
  session_id: number
  status: QaRecordStatus
}

export interface StreamSessionPayload {
  session_id: number
  record_id: number
}

export interface QaSessionDetailResponse {
  session: QaSessionSummary
  records: QaRecordItem[]
}

export interface EvidenceCounts {
  policy: number
  notice: number
  web?: number
  total?: number
}

export interface StreamTracePayload {
  stage: string
  title?: string
  status: string
  summary: string
  elapsed_ms?: number
  tool_name?: string | null
  phase?: string
  step?: number
  step_count?: number
  fallback_to_g2?: boolean
  fallback_reason?: string | null
  evidence_counts?: EvidenceCounts
  [key: string]: unknown
}

export interface StreamDonePayload {
  status?: QaRecordStatus
  qa_record_id: number | null
  record_id?: number | null
  session_id: number | null
  mode?: QaMode
  answer?: string
  citations?: Citation[]
  evidence_counts?: EvidenceCounts
  has_version_conflict: boolean
  is_abstained: boolean
  latency_ms: number
  prompt_tokens?: number
  completion_tokens?: number
  tokens: {
    prompt_tokens: number
    completion_tokens: number
  }
  degraded: boolean
  clarification?: Clarification | null
  warnings?: string[]
  error?: {
    code: string
    message: string
  }
}

export interface StreamHandlers {
  onSession?: (payload: StreamSessionPayload) => void
  onTrace?: (payload: StreamTracePayload) => void
  onCitations?: (citations: Citation[]) => void
  onClarification?: (clarification: Clarification) => void
  onToken?: (delta: string) => void
  onDone?: (payload: StreamDonePayload) => void
  onError?: (error: Error) => void
}

function createSseEventDispatcher(
  handlers: StreamHandlers,
): (message: SSEMessage) => void {
  return (message: SSEMessage) => {
    let data: unknown
    try {
      data = JSON.parse(message.data)
    } catch {
      handlers.onError?.(new Error('流式事件解析失败'))
      return
    }
    switch (message.event) {
      case 'session':
        handlers.onSession?.(data as StreamSessionPayload)
        break
      case 'trace':
        handlers.onTrace?.(data as StreamTracePayload)
        break
      case 'citations':
        handlers.onCitations?.((data as { citations: Citation[] }).citations ?? [])
        break
      case 'clarification':
        handlers.onClarification?.(data as Clarification)
        break
      case 'token':
        handlers.onToken?.((data as { delta: string }).delta ?? '')
        break
      case 'done':
        handlers.onDone?.(data as StreamDonePayload)
        break
      case 'error': {
        const error = data as { message?: string }
        handlers.onError?.(new Error(error.message || '流式回答失败，请稍后重试'))
        break
      }
      default:
        break
    }
  }
}

export async function askQuestion(payload: AskRequest): Promise<AskResponse> {
  const { data } = await http.post<AskResponse>('/qa/ask', payload, { timeout: 120_000 })
  return data
}

export async function streamAsk(
  payload: AskRequest,
  handlers: StreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  await postSSE('/qa/stream', payload, {
    signal,
    onEvent: createSseEventDispatcher(handlers),
  })
}

export async function resumeRecordStream(
  recordId: number,
  handlers: StreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  await getSSE(`/qa/records/${recordId}/stream`, {
    signal,
    onEvent: createSseEventDispatcher(handlers),
  })
}

export async function cancelRecordStream(
  recordId: number,
): Promise<QaRecordCancelResponse> {
  const { data } = await http.post<QaRecordCancelResponse>(
    `/qa/records/${recordId}/cancel`,
  )
  return data
}

export async function listSessions(): Promise<QaSessionListResponse> {
  const { data } = await http.get<QaSessionListResponse>('/qa/sessions')
  return data
}

export async function getSession(sessionId: number): Promise<QaSessionDetailResponse> {
  const { data } = await http.get<QaSessionDetailResponse>(`/qa/sessions/${sessionId}`)
  return data
}

export async function deleteSession(sessionId: number): Promise<void> {
  await http.delete(`/qa/sessions/${sessionId}`)
}
