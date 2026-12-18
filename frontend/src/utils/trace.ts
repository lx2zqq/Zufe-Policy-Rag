import type { StreamTracePayload } from '@/api/qa'

import { STAGE_LABELS, TOOL_LABELS } from './display'

export type TraceStatus = 'ok' | 'error' | 'running' | 'skipped'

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
  return {
    key: `${payload.stage}-${payload.step ?? sequence}-${sequence}`,
    stage: payload.stage,
    title,
    summary: payload.summary || '执行中',
    status: normalizeStatus(payload.status),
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
      const normalized = normalizeStatus(step.status)
      mapped.push({
        key: `${stage}-${step.step ?? index}-${index}`,
        stage,
        title,
        summary: typeof step.summary === 'string' ? step.summary : '检索步骤',
        status: normalized === 'running' ? 'ok' : normalized,
        elapsedMs: typeof step.elapsed_ms === 'number' ? step.elapsed_ms : undefined,
        toolName,
        phase,
      })
    })
    if (mapped.length > 0) {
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
      steps.push({
        key: `agent-${step.step ?? index}-${index}`,
        stage: 'agent_step',
        title: titleFor('agent_step', phase, toolName),
        summary: typeof step.summary === 'string' ? step.summary : '检索步骤',
        status: normalizeStatus(step.status),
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

export function traceFallbackReason(trace: Record<string, unknown>): string | null {
  const agent = asRecord(trace.agent)
  const reason = agent?.fallback_reason ?? trace.fallback_reason
  return typeof reason === 'string' && reason ? reason : null
}

export function traceHasFallback(trace: Record<string, unknown>): boolean {
  const agent = asRecord(trace.agent)
  return trace.fallback_to_g2 === true || agent?.fallback_to_g2 === true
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
    const error = typeof retrieval.error === 'string' ? retrieval.error : ''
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
      status: error ? 'error' : 'ok',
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

function normalizeStatus(status: unknown): TraceStatus {
  if (status === 'ok' || status === 'completed') {
    return 'ok'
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

function asRecord(value: unknown): Record<string, unknown> | null {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    return null
  }
  return value as Record<string, unknown>
}
