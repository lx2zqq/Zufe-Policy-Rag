<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { TraceStepView } from '@/utils/trace'

const props = withDefaults(
  defineProps<{
    steps: TraceStepView[]
    fallbackReason?: string | null
    live?: boolean
    isAdmin?: boolean
    citationCount?: number
  }>(),
  {
    fallbackReason: null,
    live: false,
    isAdmin: false,
    citationCount: 0,
  },
)

const emit = defineEmits<{
  'open-sources': []
}>()

const open = ref(false)
const fallbackActive = computed(
  () => Boolean(props.fallbackReason) || props.steps.some((step) => step.title.includes('回退')),
)
const fallbackNote = computed(() =>
  fallbackActive.value ? '部分检索步骤未完成，已切换基础检索继续回答。' : '',
)
const cleanedFallbackReason = computed(() => {
  const reason = props.fallbackReason?.trim()
  return reason ? cleanSummary(reason) : ''
})

const totalElapsed = computed(() =>
  props.steps.reduce((total, step) => total + (step.elapsedMs ?? 0), 0),
)

const showStudentBar = computed(() => props.live || props.citationCount > 0)

const studentLabel = computed(() => {
  if (props.live) {
    return '正在查阅政策依据…'
  }
  return `已查阅 ${props.citationCount} 条依据`
})

const summary = computed(() => {
  if (props.live) {
    return '正在处理…'
  }

  let clauses = 0
  let diffs = 0
  let notices = 0
  let hasProcess = false
  let hasClauseRead = false

  for (const step of props.steps) {
    if (step.toolName === 'search_policy') {
      clauses += extractNumber(step.summary, /(\d+)\s*条/)
    } else if (step.toolName === 'compare_policy_versions') {
      diffs += extractNumber(step.summary, /(\d+)\s*处/)
    } else if (step.toolName === 'search_notices_and_calendar') {
      notices += extractNumber(step.summary, /(\d+)\s*条/)
    } else if (step.toolName === 'get_process_checklist') {
      hasProcess = true
    } else if (step.toolName === 'get_policy_clauses') {
      // 条款原文读取也计入查阅总数，避免与检索命中数叠加后显示偏少。
      clauses += extractNumber(step.summary, /(\d+)\s*条/)
      hasClauseRead = true
    }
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
  if (hasClauseRead && !clauses) {
    parts.push('读取条款原文')
  }
  if (hasProcess) {
    parts.push('核对办理流程')
  }
  if (!parts.length && props.steps.length) {
    parts.push(`完成 ${props.steps.length} 个步骤`)
  }
  if (fallbackActive.value) {
    parts.push('已回退基础检索')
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
    error: '异常',
    running: '进行中',
    skipped: '跳过',
  }
  return labels[status]
}

function cleanSummary(text: string): string {
  return text
    .replace(/Agent\s*回退\s*G2[：:]?/g, '检索回退：')
    .replace(/Planner/g, '规划')
    .replace(/JSON/g, '结构化结果')
    .replace(/\s{2,}/g, ' ')
    .trim()
}
</script>

<template>
  <section v-if="isAdmin" class="trace" :class="{ 'is-live': live, 'is-open': open }">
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
      <p v-if="fallbackNote" class="fallback-note">{{ fallbackNote }}</p>
      <p v-if="cleanedFallbackReason" class="fallback-reason">
        {{ cleanedFallbackReason }}
      </p>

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

  <section v-else-if="showStudentBar" class="trace is-student" :class="{ 'is-live': live }">
    <div v-if="live" class="trace-bar is-static">
      <svg class="trace-icon" viewBox="0 0 20 20" aria-hidden="true">
        <circle cx="9" cy="9" r="5.2" fill="none" stroke="currentColor" stroke-width="1.4" />
        <path d="m13 13 3.4 3.4" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
      </svg>
      <span class="live-dot" aria-hidden="true"></span>
      <span class="trace-summary">{{ studentLabel }}</span>
    </div>
    <button
      v-else
      class="trace-bar is-clickable"
      type="button"
      @click.stop="emit('open-sources')"
    >
      <svg class="trace-icon" viewBox="0 0 20 20" aria-hidden="true">
        <circle cx="9" cy="9" r="5.2" fill="none" stroke="currentColor" stroke-width="1.4" />
        <path d="m13 13 3.4 3.4" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
      </svg>
      <span class="trace-summary">{{ studentLabel }}</span>
      <span class="trace-action">查看依据</span>
    </button>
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

.trace-bar.is-static {
  cursor: default;
}

.trace-bar.is-static:hover {
  color: var(--ink-faint);
  background: linear-gradient(180deg, #fbfaf6, #f5f3ed);
  border-color: var(--line);
  box-shadow: none;
}

.trace-action {
  flex: 0 0 auto;
  color: var(--indigo);
  font-size: 12px;
  font-weight: 500;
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

.fallback-reason {
  padding: 0 2px;
  margin: 0 0 7px;
  color: var(--ink-faint);
  font-size: 12px;
  line-height: 1.6;
  overflow-wrap: anywhere;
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
