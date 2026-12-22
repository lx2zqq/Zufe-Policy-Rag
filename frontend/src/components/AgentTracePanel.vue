<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { Citation, EvidenceCounts } from '@/api/qa'
import { evidenceCountsFromCitations } from '@/utils/trace'
import type { TraceStepView } from '@/utils/trace'

const MAX_EVIDENCE_POOL_ITEMS = 16

const props = withDefaults(
  defineProps<{
    steps: TraceStepView[]
    evidenceCounts?: EvidenceCounts | null
    citations?: Citation[]
    fallbackReason?: string | null
    live?: boolean
  }>(),
  {
    evidenceCounts: null,
    citations: () => [],
    fallbackReason: null,
    live: false,
  },
)

const open = ref(false)
const fallbackActive = computed(
  () =>
    Boolean(props.fallbackReason) ||
    props.steps.some(
      (step) =>
        step.phase === 'fallback' ||
        step.stage === 'fallback_to_g2' ||
        step.title === '回退基础检索',
    ),
)
const GENERIC_FALLBACK_REASONS = new Set([
  '已切换基础检索',
  '已回退基础检索',
  '回退基础检索',
])

const fallbackBanner = computed(() => {
  if (!fallbackActive.value) {
    return ''
  }
  const raw = props.fallbackReason?.trim()
  const cleaned = raw ? cleanSummary(raw) : ''
  if (!cleaned || GENERIC_FALLBACK_REASONS.has(cleaned)) {
    return '部分检索步骤未完成，已切换基础检索继续回答。'
  }
  return `部分检索步骤未完成（${cleaned}），已切换基础检索继续回答。`
})

const totalElapsed = computed(() =>
  props.steps.reduce((total, step) => total + (step.elapsedMs ?? 0), 0),
)

const resolvedEvidenceCounts = computed<{
  policy: number
  notice: number
  web: number
} | null>(() => {
  if (props.evidenceCounts !== null && props.evidenceCounts !== undefined) {
    return {
      policy: Math.max(0, Math.floor(props.evidenceCounts.policy)),
      notice: Math.max(0, Math.floor(props.evidenceCounts.notice)),
      web: Math.max(0, Math.floor(props.evidenceCounts.web ?? 0)),
    }
  }
  if (props.citations.length > 0) {
    const derived = evidenceCountsFromCitations(props.citations)
    return { policy: derived.policy, notice: derived.notice, web: derived.web ?? 0 }
  }
  return null
})

const summary = computed(() => {
  let stepClauses = 0
  let stepNotices = 0
  let stepWeb = 0
  let diffs = 0
  let hasProcess = false
  let hasClauseRead = false
  let hasClarification = false
  let hasLookup = false
  let hasLookupError = false
  let hasLookupHit = false

  for (const step of props.steps) {
    if (step.phase === 'clarification' && step.status === 'ok') {
      hasClarification = true
    }
    const isRetrievalStep =
      step.stage === 'retrieval' ||
      step.toolName === 'search_policy' ||
      step.toolName === 'search_notices_and_calendar' ||
      step.toolName === 'search_official_web' ||
      step.toolName === 'get_process_checklist' ||
      step.toolName === 'get_policy_clauses' ||
      step.toolName === 'compare_policy_versions'

    if (isRetrievalStep && step.status !== 'skipped') {
      hasLookup = true
      if (step.status === 'error') {
        hasLookupError = true
      }
    }

    if (step.status !== 'ok') {
      continue
    }

    if (step.stage === 'retrieval') {
      const policyCount = extractNumber(step.summary, /(?:政策依据|候选政策)\s*(\d+)\s*条/)
      const noticeCount = extractNumber(
        step.summary,
        /(?:通知(?:\/校历)?依据|候选通知(?:\/校历)?)\s*(\d+)\s*条/,
      )
      const vectorCount = extractNumber(step.summary, /向量检索(?:命中|到)\s*(\d+)\s*条/)
      stepClauses = Math.max(stepClauses, policyCount + vectorCount)
      stepNotices = Math.max(stepNotices, noticeCount)
      if (policyCount + noticeCount + vectorCount > 0) {
        hasLookupHit = true
      }
    } else if (step.toolName === 'search_policy') {
      const count = extractNumber(step.summary, /(\d+)\s*条/)
      stepClauses = Math.max(stepClauses, count)
      if (count > 0) {
        hasLookupHit = true
      }
    } else if (step.toolName === 'compare_policy_versions') {
      const count = extractNumber(step.summary, /(\d+)\s*处/)
      diffs = Math.max(diffs, count)
      if (count > 0 || !step.summary.includes('未找到')) {
        hasLookupHit = true
      }
    } else if (step.toolName === 'search_notices_and_calendar') {
      const count = extractNumber(step.summary, /(\d+)\s*条/)
      stepNotices = Math.max(stepNotices, count)
      if (count > 0) {
        hasLookupHit = true
      }
    } else if (step.toolName === 'search_official_web') {
      const count = extractNumber(step.summary, /(\d+)\s*条/)
      stepWeb = Math.max(stepWeb, count)
      if (count > 0) {
        hasLookupHit = true
      }
    } else if (step.toolName === 'get_process_checklist') {
      if (!step.summary.includes('未找到')) {
        hasProcess = true
        hasLookupHit = true
      }
    } else if (step.toolName === 'get_policy_clauses') {
      if (!step.summary.includes('未找到')) {
        stepClauses = Math.max(stepClauses, extractNumber(step.summary, /(\d+)\s*条/))
        hasClauseRead = true
        hasLookupHit = true
      }
    }
  }

  const authoritative = resolvedEvidenceCounts.value
  const clauses = authoritative
    ? authoritative.policy
    : Math.min(stepClauses, MAX_EVIDENCE_POOL_ITEMS)
  const notices = authoritative ? authoritative.notice : stepNotices
  const webResults = authoritative ? authoritative.web : stepWeb
  const effectiveHit =
    clauses > 0 ||
    notices > 0 ||
    webResults > 0 ||
    diffs > 0 ||
    hasProcess ||
    (!authoritative && hasLookupHit)

  if (props.live) {
    const liveParts = ['正在处理']
    if (clauses > 0) {
      liveParts.push(`已查阅 ${clauses} 条条款`)
    }
    if (notices > 0) {
      liveParts.push(`已查阅 ${notices} 条通知`)
    }
    if (webResults > 0) {
      liveParts.push(`已检索 ${webResults} 条官网公开页面`)
    }
    return `${liveParts.join(' · ')}…`
  }

  const parts: string[] = []
  if (clauses) {
    parts.push(`已查阅 ${clauses} 条条款`)
  }
  if (diffs) {
    parts.push(`对比 ${diffs} 处差异`)
  }
  if (notices) {
    parts.push(`已查阅 ${notices} 条通知`)
  }
  if (webResults) {
    parts.push(`官网检索 ${webResults} 条`)
  }
  if (hasClauseRead && !clauses && !authoritative) {
    parts.push('读取条款原文')
  }
  if (hasProcess) {
    parts.push('核对办理流程')
  }
  if (hasClarification && !parts.length) {
    parts.push('需补充信息后继续')
  }
  if (!parts.length && hasLookup && !effectiveHit) {
    parts.push(hasLookupError ? '部分检索步骤异常' : '未命中相关依据')
  }
  if (!parts.length && props.steps.length) {
    parts.push(`完成 ${props.steps.length} 个步骤`)
  }

  if (totalElapsed.value > 0) {
    parts.push(formatDuration(totalElapsed.value))
  }
  return parts.join(' · ') || '已获取回答依据'
})

watch(
  () => props.live,
  (live) => {
    if (live) {
      open.value = false
    }
  },
)

function extractNumber(text: string, pattern: RegExp): number {
  const match = text.match(pattern)
  return match ? Number(match[1]) : 0
}

function formatDuration(ms: number): string {
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`
}

function statusLabel(status: TraceStepView['status']): string {
  const labels: Record<TraceStepView['status'], string> = {
    ok: '',
    empty: '未命中',
    error: '异常',
    running: '进行中',
    skipped: '跳过',
  }
  return labels[status]
}

function cleanSummary(text: string): string {
  return text
    .replace(/Planner\s*判断证据已足够，准备生成回答/g, '已收集足够依据，准备生成回答')
    .replace(/Planner\s*模型调用失败/g, '分析规划服务调用失败')
    .replace(/Planner\s*模型不可用/g, '规划服务暂不可用')
    .replace(/Planner\s*JSON\s*或\s*Schema\s*校验失败（连续\s*(\d+)\s*次）/g, '规划结果校验未通过（连续 $1 次）')
    .replace(/Planner\s*连续\s*\d+\s*次输出非法\s*JSON/g, '规划输出格式异常')
    .replace(/Agent\s*未收集到可用于回答的证据/g, '未收集到可用于回答的依据')
    .replace(/生成服务不可用，\s*G0\s*已停止生成/g, '生成服务暂不可用，已停止生成')
    .replace(/\bG[0-3]\s*模式已返回结果/g, '已完成检索并生成回答')
    .replace(/Agent\s*回退\s*G2[：:]?/g, '检索回退：')
    .replace(/\bPlanner\s*/gi, '规划')
    .replace(/\bAgent\s*/gi, '深度检索')
    .replace(/\bJSON\s*/gi, '结构化结果')
    .replace(/\bSchema\s*/gi, '结构格式')
    .replace(/\bDeepSeek\s*/gi, '')
    .replace(/\bG[0-3]\s*模式/g, '当前模式')
    .replace(/\s{2,}/g, ' ')
    .trim()
}
</script>

<template>
  <section class="trace" :class="{ 'is-live': live, 'is-open': open }">
    <button
      class="trace-bar"
      type="button"
      :aria-expanded="open"
      @click="open = !open"
    >
      <svg class="trace-icon" viewBox="0 0 20 20" aria-hidden="true">
        <circle cx="9" cy="9" r="5.2" fill="none" stroke="currentColor" stroke-width="1.4" />
        <path d="m13 13 3.4 3.4" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
      </svg>
      <span v-if="live" class="live-dot" aria-hidden="true"></span>
      <span class="trace-summary">{{ summary }}</span>
      <span v-if="fallbackActive" class="fallback-tag">已回退</span>
      <svg class="trace-caret" :class="{ 'is-open': open }" viewBox="0 0 12 12" aria-hidden="true">
        <path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.2" />
      </svg>
    </button>

    <div v-if="open" class="trace-detail">
      <p v-if="fallbackBanner" class="fallback-note">{{ fallbackBanner }}</p>

      <p v-if="!steps.length" class="trace-empty">
        {{ live ? '正在初始化检索…' : '本轮没有记录检索步骤' }}
      </p>

      <ol v-else class="trace-list">
        <li
          v-for="step in steps"
          :key="step.key"
          class="trace-step"
          :class="`is-${step.status}`"
        >
          <span class="step-dot" aria-hidden="true"></span>
          <div class="step-main">
            <span class="step-title">{{ step.title }}</span>
            <span class="step-summary">{{ cleanSummary(step.summary) }}</span>
          </div>
          <span v-if="statusLabel(step.status)" class="step-state">
            {{ statusLabel(step.status) }}
          </span>
          <span v-if="step.elapsedMs !== undefined" class="step-time">
            {{ formatDuration(step.elapsedMs) }}
          </span>
        </li>
      </ol>
    </div>
  </section>
</template>

<style scoped>
.trace {
  margin-bottom: 14px;
}

.trace-bar {
  display: flex;
  gap: 8px;
  align-items: center;
  width: 100%;
  padding: 9px 12px;
  color: var(--ink-faint);
  text-align: left;
  background: linear-gradient(180deg, #fbfaf6, #f5f3ed);
  border: 1px solid var(--line);
  border-radius: 12px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.trace-bar:hover {
  color: var(--ink-soft);
  background: var(--surface);
  border-color: rgba(30, 58, 95, 0.14);
  box-shadow: 0 4px 12px -10px rgba(30, 58, 95, 0.35);
}

.trace.is-open .trace-bar {
  border-color: var(--line);
  border-bottom-right-radius: 8px;
  border-bottom-left-radius: 8px;
}

.trace-icon {
  flex: 0 0 auto;
  width: 13px;
  height: 13px;
  opacity: 0.7;
}

.live-dot {
  flex: 0 0 auto;
  width: 7px;
  height: 7px;
  background: var(--indigo);
  border-radius: 50%;
  animation: trace-live 1.6s var(--ease) infinite;
}

.trace-summary {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.fallback-tag {
  flex: 0 0 auto;
  padding: 1px 6px;
  color: var(--amber);
  background: var(--amber-faint);
  border: 1px solid rgba(180, 83, 9, 0.1);
  border-radius: 999px;
  font-size: 12px;
}

.trace-caret {
  flex: 0 0 auto;
  width: 11px;
  height: 11px;
  color: var(--ink-muted);
  transition: transform var(--dur) var(--ease);
}

.trace-caret.is-open {
  transform: rotate(180deg);
}

.trace-detail {
  padding: 12px 13px 10px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-top: 0;
  border-bottom-right-radius: 12px;
  border-bottom-left-radius: 12px;
  box-shadow: 0 8px 20px -20px rgba(30, 58, 95, 0.3);
  animation: trace-reveal var(--dur) var(--ease) both;
}

.fallback-note {
  padding: 6px 9px;
  margin: 0 0 7px;
  color: var(--amber);
  background: var(--amber-faint);
  border-radius: 7px;
  font-size: 12px;
  line-height: 1.6;
}

.trace-empty {
  margin: 2px 0;
  color: var(--ink-faint);
  font-size: 13px;
}

.trace-list {
  padding: 0;
  margin: 0;
  list-style: none;
}

.trace-step {
  display: flex;
  gap: 8px;
  align-items: flex-start;
  padding: 8px 0;
  border-bottom: 1px solid var(--line);
}

.trace-step:last-child {
  border-bottom: 0;
}

.step-dot {
  flex: 0 0 auto;
  width: 7px;
  height: 7px;
  margin-top: 7px;
  background: var(--ink-muted);
  border-radius: 50%;
}

.trace-step.is-ok .step-dot {
  background: var(--indigo);
  box-shadow: 0 0 0 3px rgba(30, 58, 95, 0.06);
}

.trace-step.is-empty .step-dot {
  background: transparent;
  border: 1.5px solid var(--ink-muted);
}

.trace-step.is-error .step-dot {
  background: var(--cinnabar);
  box-shadow: 0 0 0 3px rgba(178, 58, 43, 0.08);
}

.trace-step.is-running .step-dot {
  background: var(--indigo);
  animation: trace-live 1.6s var(--ease) infinite;
}

.trace-step.is-skipped .step-dot {
  background: var(--ink-muted);
}

.step-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.step-title {
  color: var(--ink-soft);
  font-size: 13px;
  font-weight: 500;
}

.step-summary {
  color: var(--ink-faint);
  font-size: 13px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.step-state {
  flex: 0 0 auto;
  color: var(--ink-muted);
  font-size: 12px;
}

.trace-step.is-empty .step-state {
  color: var(--ink-muted);
}

.trace-step.is-error .step-state {
  color: var(--cinnabar);
}

.trace-step.is-running .step-state {
  color: var(--indigo);
}

.trace-step.is-skipped .step-state {
  color: var(--ink-muted);
}

.step-time {
  flex: 0 0 auto;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

@keyframes trace-live {
  0%,
  100% {
    opacity: 0.4;
    box-shadow: 0 0 0 0 rgba(30, 58, 95, 0.16);
  }
  50% {
    opacity: 1;
    box-shadow: 0 0 0 4px rgba(30, 58, 95, 0);
  }
}

@keyframes trace-reveal {
  from {
    opacity: 0;
    transform: translateY(-4px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}
</style>
