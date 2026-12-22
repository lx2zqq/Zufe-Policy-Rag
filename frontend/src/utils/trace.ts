import type { Citation, EvidenceCounts, StreamTracePayload } from '@/api/qa'

import { STAGE_LABELS, TOOL_LABELS } from './display'

export type TraceStatus = 'ok' | 'empty' | 'error' | 'running' | 'skipped'

const GENERIC_FALLBACK_REASONS = new Set([
  '已切换基础检索',
  '已回退基础检索',
  '回退基础检索',
])

const ERROR_DETAIL_RE = /异常|失败|未通过|不可用|超时|参数/
const LEGACY_EMPTY_TOOL_SUMMARY_RE =
  /^(?:命中\s*0\s*条|未命中|未找到|政策文档\s+\d+\s+不存在$|找到单个文档但没有可用的版本关系)|中未找到指定条款$/
const LEGACY_EMPTY_RETRIEVAL_SUMMARY_RE =
  /^(?:未命中相关政策或通知依据|向量检索命中\s*0\s*条|未找到相关政策依据)/

export interface TraceStepView {
  key: string
  stage?: string
  title: string
  summary: string
  status: TraceStatus
  elapsedMs?: number
  toolName?: string | null
  phase?: string
}

export function traceStepFromEvent(
  payload: StreamTracePayload,
  sequence: number,
): TraceStepView {
  const title =
    typeof payload.title === 'string' && payload.title.trim()
      ? payload.title.trim()
      : titleFor(payload.stage, payload.phase, payload.tool_name)
  const summary = payload.summary || '执行中'
  return {
    key: `${payload.stage}-${payload.step ?? sequence}-${sequence}`,
    stage: payload.stage,
    title,
    summary,
    status: coerceStepStatus(payload.status, {
      stage: payload.stage,
      phase: payload.phase,
      toolName: payload.tool_name ?? null,
      summary,
    }),
    elapsedMs: typeof payload.elapsed_ms === 'number' ? payload.elapsed_ms : undefined,
    toolName: payload.tool_name ?? null,
    phase: payload.phase,
  }
}

export function traceStepsFromHistory(trace: Record<string, unknown>): TraceStepView[] {
  const persistedSteps = trace.steps
  if (Array.isArray(persistedSteps) && persistedSteps.length > 0) {
    const mapped: TraceStepView[] = []
    persistedSteps.forEach((raw, index) => {
      const step = asRecord(raw)
      if (!step) {
        return
      }
      const stage = typeof step.stage === 'string' ? step.stage : 'agent_step'
      const phase = typeof step.phase === 'string' ? step.phase : undefined
      const toolName = typeof step.tool_name === 'string' ? step.tool_name : null
      const title =
        typeof step.title === 'string' && step.title.trim()
          ? step.title.trim()
          : titleFor(stage, phase, toolName)
      const summary = typeof step.summary === 'string' ? step.summary : '检索步骤'
      const normalized = coerceStepStatus(step.status, {
        stage,
        phase,
        toolName,
        summary,
      })
      mapped.push({
        key: `${stage}-${step.step ?? index}-${index}`,
        stage,
        title,
        summary,
        status: normalized === 'running' ? 'ok' : normalized,
        elapsedMs: typeof step.elapsed_ms === 'number' ? step.elapsed_ms : undefined,
        toolName,
        phase,
      })
    })
    if (mapped.length > 0) {
      // 历史记录若存在被抑制的回退步骤，与实时展示一致地过滤掉内部 phase=fallback 节点。
      if (trace.fallback_suppressed === true) {
        return mapped.filter(
          (step) =>
            step.phase !== 'fallback' &&
            !(step.stage === 'agent_step' && step.title === '检索回退'),
        )
      }
      return mapped
    }
  }

  const steps: TraceStepView[] = []
  const agent = asRecord(trace.agent)
  const agentSteps = agent?.steps

  if (Array.isArray(agentSteps)) {
    agentSteps.forEach((raw, index) => {
      const step = asRecord(raw)
      if (!step) {
        return
      }
      const phase = typeof step.phase === 'string' ? step.phase : undefined
      const toolName = typeof step.tool_name === 'string' ? step.tool_name : null
      const summary = typeof step.summary === 'string' ? step.summary : '检索步骤'
      steps.push({
        key: `agent-${step.step ?? index}-${index}`,
        stage: 'agent_step',
        title: titleFor('agent_step', phase, toolName),
        summary,
        status: coerceStepStatus(step.status, {
          stage: 'agent_step',
          phase,
          toolName,
          summary,
        }),
        elapsedMs: typeof step.elapsed_ms === 'number' ? step.elapsed_ms : undefined,
        toolName,
        phase,
      })
    })
  }

  if (!steps.length) {
    steps.push(...synthesizeStageSteps(trace))
  }

  if (
    trace.fallback_to_g2 === true &&
    !steps.some((step) => step.title === '回退基础检索')
  ) {
    steps.push({
      key: 'fallback-basic',
      title: '回退基础检索',
      summary: '检索步骤未完成，已切换基础检索继续回答',
      status: 'error',
    })
  }

  return steps
}

export function parseEvidenceCounts(value: unknown): EvidenceCounts | null {
  const record = asRecord(value)
  if (!record) {
    return null
  }
  const hasPolicy = typeof record.policy === 'number' && Number.isFinite(record.policy)
  const hasNotice = typeof record.notice === 'number' && Number.isFinite(record.notice)
  if (!hasPolicy && !hasNotice) {
    return null
  }
  const policy = hasPolicy ? Math.max(0, Math.floor(record.policy as number)) : 0
  const notice = hasNotice ? Math.max(0, Math.floor(record.notice as number)) : 0
  const web =
    typeof record.web === 'number' && Number.isFinite(record.web)
      ? Math.max(0, Math.floor(record.web))
      : 0
  return {
    policy,
    notice,
    web,
    total: policy + notice + web,
  }
}

export function evidenceCountsFromCitations(citations: Citation[]): EvidenceCounts {
  const seen = new Set<string>()
  let policy = 0
  let notice = 0
  let web = 0
  for (const item of citations) {
    const key = citationIdentityKey(item)
    if (seen.has(key)) {
      continue
    }
    seen.add(key)
    if (item.source_type === '正式政策') {
      policy += 1
    } else if (item.source_type === '官网实时检索') {
      web += 1
    } else {
      notice += 1
    }
  }
  return {
    policy,
    notice,
    web,
    total: policy + notice + web,
  }
}

export function traceEvidenceCounts(
  trace: Record<string, unknown>,
  citations?: Citation[],
): EvidenceCounts | null {
  const topLevel = parseEvidenceCounts(trace.evidence_counts)
  if (topLevel) {
    return topLevel
  }
  if (trace.fallback_to_g2 !== true) {
    const agent = asRecord(trace.agent)
    const agentCounts = parseEvidenceCounts(agent?.evidence_counts)
    if (agentCounts) {
      return agentCounts
    }
    if (Array.isArray(agent?.evidence) && agent.evidence.length > 0) {
      return evidenceCountsFromAgentItems(agent.evidence)
    }
  }
  const retrieval = asRecord(trace.retrieval)
  if (
    retrieval &&
    ('policy_evidence_count' in retrieval || 'notice_evidence_count' in retrieval)
  ) {
    const policy = Math.max(0, Math.floor(numberValue(retrieval.policy_evidence_count)))
    const notice = Math.max(0, Math.floor(numberValue(retrieval.notice_evidence_count)))
    return {
      policy,
      notice,
      total: policy + notice,
    }
  }
  if (citations && citations.length > 0) {
    return evidenceCountsFromCitations(citations)
  }
  return null
}

function citationIdentityKey(item: Citation): string {
  if (typeof item.chunk_id === 'number') {
    return `policy:${item.chunk_id}`
  }
  if (typeof item.notice_chunk_id === 'number') {
    return `notice_chunk:${item.notice_chunk_id}`
  }
  if (typeof item.notice_id === 'number') {
    return `notice:${item.notice_id}`
  }
  return `idx:${item.source_type}:${item.doc_title}:${item.clause_number ?? ''}:${item.index}`
}

function evidenceCountsFromAgentItems(items: unknown[]): EvidenceCounts {
  const seen = new Set<string>()
  let policy = 0
  let notice = 0
  let web = 0
  items.forEach((raw, idx) => {
    const record = asRecord(raw)
    if (!record) {
      return
    }
    const sourceType = typeof record.source_type === 'string' ? record.source_type : '正式政策'
    const docTitle = typeof record.doc_title === 'string' ? record.doc_title : ''
    const docNumber = typeof record.doc_number === 'string' ? record.doc_number : ''
    const clauseNumber = typeof record.clause_number === 'string' ? record.clause_number : ''
    const index = typeof record.index === 'number' ? record.index : idx + 1
    const key = docTitle
      ? `${sourceType}:${docTitle}:${docNumber}:${clauseNumber}:${index}`
      : `agent:${index}`
    if (seen.has(key)) {
      return
    }
    seen.add(key)
    if (sourceType === '正式政策') {
      policy += 1
    } else if (sourceType === '官网实时检索') {
      web += 1
    } else {
      notice += 1
    }
  })
  return {
    policy,
    notice,
    web,
    total: policy + notice + web,
  }
}

export function traceFallbackReason(trace: Record<string, unknown>): string | null {
  const agent = asRecord(trace.agent)
  const reason = agent?.fallback_reason ?? trace.fallback_reason
  return typeof reason === 'string' && reason ? reason : null
}

export function traceHasFallback(trace: Record<string, unknown>): boolean {
  if (trace.fallback_suppressed === true) {
    return false
  }
  const agent = asRecord(trace.agent)
  return trace.fallback_to_g2 === true || agent?.fallback_to_g2 === true
}

export function extractFallbackReasonFromSteps(steps: TraceStepView[]): string | null {
  for (const step of steps) {
    if (step.phase === 'fallback') {
      const reason = step.summary.trim()
      if (reason && !GENERIC_FALLBACK_REASONS.has(reason)) {
        return reason
      }
    }
  }
  for (const step of steps) {
    if (step.stage === 'fallback_to_g2' || step.title === '回退基础检索') {
      const match = step.summary.match(/（([^（）]+)）/)
      const reason = match?.[1]?.trim() ?? ''
      if (reason && !GENERIC_FALLBACK_REASONS.has(reason)) {
        return reason
      }
    }
  }
  return null
}

function synthesizeStageSteps(trace: Record<string, unknown>): TraceStepView[] {
  const steps: TraceStepView[] = []
  const version = asRecord(trace.version)
  if (version && version.enabled !== false) {
    const validIds = Array.isArray(version.valid_doc_ids) ? version.valid_doc_ids.length : 0
    const conflict = version.version_conflict === true
    steps.push({
      key: 'history-version',
      stage: 'version',
      title: '版本解析',
      summary: `适用政策范围 ${validIds} 份${conflict ? '，检测到同题多版本冲突' : ''}`,
      status: 'ok',
    })
  }

  const retrieval = asRecord(trace.retrieval)
  if (retrieval && retrieval.enabled !== false) {
    const policyCount = numberValue(retrieval.policy_evidence_count)
    const noticeCount = numberValue(retrieval.notice_evidence_count)
    const error = retrievalErrorDetail(retrieval)
    let retrievalSummary = '未命中相关政策或通知依据'
    if (error) {
      retrievalSummary = `检索异常：${error}`
    } else if (policyCount > 0 && noticeCount > 0) {
      retrievalSummary = `命中政策依据 ${policyCount} 条，通知/校历依据 ${noticeCount} 条`
    } else if (policyCount > 0) {
      retrievalSummary = `命中政策依据 ${policyCount} 条`
    } else if (noticeCount > 0) {
      retrievalSummary = `命中通知/校历依据 ${noticeCount} 条`
    }
    steps.push({
      key: 'history-retrieval',
      stage: 'retrieval',
      title: '混合检索',
      summary: retrievalSummary,
      status: error ? 'error' : policyCount + noticeCount > 0 ? 'ok' : 'empty',
    })
  }

  const citationCheck = asRecord(trace.citation_check)
  if (citationCheck) {
    const valid = citationCheck.has_valid_citation === true
    const mode = typeof citationCheck.mode === 'string' ? citationCheck.mode : ''
    steps.push({
      key: 'history-citation',
      title: '引用校验',
      summary: valid
        ? '已校验编号引用范围'
        : mode === 'clarification'
          ? '本轮转为关键槽位追问'
          : '未产生有效编号引用',
      status: valid ? 'ok' : 'skipped',
    })
  }

  const degradedMode = typeof trace.degraded_mode === 'string' ? trace.degraded_mode : ''
  if (degradedMode) {
    steps.push({
      key: 'history-degraded',
      title: '降级模式',
      summary:
        degradedMode === 'generation_unavailable_g0'
          ? '生成服务不可用，G0 已停止生成'
          : '生成服务不可用，已降级返回原文条款',
      status: 'error',
    })
  }

  if (!steps.length) {
    const mode = typeof trace.mode === 'string' ? trace.mode : '问答'
    steps.push({
      key: 'history-generate',
      title: '生成回答',
      summary: `${mode} 模式已返回结果`,
      status: 'ok',
    })
  }
  return steps
}

function titleFor(
  stage: string,
  phase?: string,
  toolName?: string | null,
): string {
  if (stage === 'agent_step') {
    if (phase === 'planner') {
      return '规划决策'
    }
    if (phase === 'clarification') {
      return '发起追问'
    }
    if (phase === 'fallback') {
      return '检索回退'
    }
    if (toolName && TOOL_LABELS[toolName]) {
      return TOOL_LABELS[toolName]
    }
    return '工具执行'
  }
  return STAGE_LABELS[stage] ?? stage
}

function coerceStepStatus(
  rawStatus: unknown,
  meta: {
    stage?: string
    phase?: string
    toolName?: string | null
    summary: string
  },
): TraceStatus {
  const normalized = normalizeStatus(rawStatus)
  const trimmed = meta.summary.trim()

  // 兼容历史已落库旧 trace：正常 0 命中/未找到曾被写成 status="error"。
  if (
    normalized === 'error' &&
    meta.phase !== 'fallback' &&
    meta.phase !== 'planner' &&
    (Boolean(meta.toolName) || meta.phase === 'tool') &&
    !ERROR_DETAIL_RE.test(trimmed) &&
    LEGACY_EMPTY_TOOL_SUMMARY_RE.test(trimmed)
  ) {
    return 'empty'
  }

  // 兼容历史 G1/G2 检索步骤：0 命中曾被写成 completed/ok。
  if (
    meta.stage === 'retrieval' &&
    normalized === 'ok' &&
    LEGACY_EMPTY_RETRIEVAL_SUMMARY_RE.test(trimmed)
  ) {
    return 'empty'
  }

  return normalized
}

function normalizeStatus(status: unknown): TraceStatus {
  if (status === 'ok' || status === 'completed') {
    return 'ok'
  }
  if (status === 'empty' || status === 'no_match') {
    return 'empty'
  }
  if (status === 'error') {
    return 'error'
  }
  if (status === 'running') {
    return 'running'
  }
  if (status === 'skipped') {
    return 'skipped'
  }
  return 'ok'
}

function numberValue(value: unknown): number {
  return typeof value === 'number' ? value : 0
}

function channelFailed(channel: Record<string, unknown>): boolean {
  return channel.bm25_status === 'error' && channel.vector_status !== 'ok'
}

function retrievalErrorDetail(retrieval: Record<string, unknown>): string {
  if (typeof retrieval.error === 'string' && retrieval.error.trim()) {
    return retrieval.error.trim()
  }
  if (retrieval.status === 'error') {
    return '检索服务暂时不可用'
  }
  const channels: Array<[string, Record<string, unknown>]> = []
  const policy = asRecord(retrieval.policy)
  if (policy) {
    channels.push(['policy', policy])
  } else if ('bm25_status' in retrieval || 'vector_status' in retrieval) {
    channels.push(['policy', retrieval])
  }
  const notices = asRecord(retrieval.notices)
  if (
    notices &&
    notices.status !== 'disabled_by_ablation' &&
    ('bm25_status' in notices || 'vector_status' in notices)
  ) {
    channels.push(['notices', notices])
  }
  if (!channels.length || !channels.every(([, channel]) => channelFailed(channel))) {
    return ''
  }
  const details: string[] = []
  const queryEmbedding = asRecord(retrieval.query_embedding)
  if (queryEmbedding?.status === 'error' && typeof queryEmbedding.error === 'string') {
    details.push(queryEmbedding.error)
  }
  for (const [, channel] of channels) {
    for (const field of ['bm25_error', 'vector_error']) {
      if (typeof channel[field] === 'string' && channel[field]) {
        details.push(channel[field] as string)
      }
    }
  }
  return details[0] || '检索服务暂时不可用'
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    return null
  }
  return value as Record<string, unknown>
}
