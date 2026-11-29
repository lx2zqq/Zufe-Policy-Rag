<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { TraceStepView } from '@/utils/trace'

const props = withDefaults(
  defineProps<{
    steps: TraceStepView[]
    fallbackReason?: string | null
    live?: boolean
  }>(),
  {
    fallbackReason: null,
    live: false,
  },
)

const open = ref(props.live)
const totalElapsed = computed(() =>
  props.steps.reduce((total, step) => total + (step.elapsedMs ?? 0), 0),
)

watch(
  () => props.live,
  (live) => {
    if (live) {
      open.value = true
    }
  },
)

function statusLabel(status: TraceStepView['status']): string {
  const labels: Record<TraceStepView['status'], string> = {
    ok: '完成',
    error: '异常',
    running: '执行中',
    skipped: '跳过',
  }
  return labels[status]
}
</script>

<template>
  <section class="trace-panel" :class="{ 'is-live': live, 'is-open': open }">
    <button class="trace-toggle" type="button" @click="open = !open">
      <span class="trace-mark" aria-hidden="true">轨</span>
      <span class="trace-title">
        <strong>Agent 执行轨迹</strong>
        <small>
          {{ steps.length }} 步
          <template v-if="totalElapsed"> · {{ totalElapsed }} ms</template>
        </small>
      </span>
      <span v-if="fallbackReason" class="trace-fallback">已回退 G2</span>
      <span class="trace-caret" aria-hidden="true">{{ open ? '−' : '+' }}</span>
    </button>

    <div v-if="open" class="trace-body">
      <div v-if="fallbackReason" class="fallback-banner">
        <span aria-hidden="true">↩</span>
        <p>{{ fallbackReason }}</p>
      </div>

      <div v-if="!steps.length" class="trace-empty">
        <i aria-hidden="true"></i>
        {{ live ? '正在初始化 Agent…' : '本轮没有记录执行轨迹' }}
      </div>

      <ol v-else class="trace-list">
        <li
          v-for="step in steps"
          :key="step.key"
          class="trace-step"
          :class="`is-${step.status}`"
        >
          <span class="step-axis" aria-hidden="true">
            <i></i>
          </span>
          <div class="step-copy">
            <div class="step-head">
              <strong>{{ step.title }}</strong>
              <span v-if="step.toolName" class="step-tool">{{ step.toolName }}</span>
              <span class="step-status">{{ statusLabel(step.status) }}</span>
              <span v-if="step.elapsedMs !== undefined" class="step-time">
                {{ step.elapsedMs }} ms
              </span>
            </div>
            <p>{{ step.summary }}</p>
          </div>
        </li>
      </ol>
    </div>
  </section>
</template>

<style scoped>
.trace-panel {
  overflow: hidden;
  background: rgba(25, 36, 31, 0.028);
  border: 1px solid var(--line);
  border-radius: 2px;
}

.trace-panel.is-live {
  border-color: rgba(159, 49, 40, 0.24);
}

.trace-toggle {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 9px 12px;
  color: var(--ink);
  text-align: left;
  background: transparent;
  border: 0;
  cursor: pointer;
}

.trace-toggle:hover {
  background: rgba(25, 36, 31, 0.025);
}

.trace-mark {
  display: grid;
  flex: 0 0 auto;
  width: 24px;
  height: 24px;
  color: var(--cinnabar);
  border: 1px solid rgba(159, 49, 40, 0.26);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 10px;
  place-items: center;
}

.trace-title {
  display: flex;
  flex: 1;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}

.trace-title strong {
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.04em;
}

.trace-title small {
  color: var(--ink-faint);
  font-size: 9px;
  letter-spacing: 0.04em;
}

.trace-fallback {
  padding: 2px 6px;
  color: #9b631f;
  background: rgba(170, 134, 82, 0.12);
  border-radius: 999px;
  font-size: 9px;
  font-weight: 600;
  white-space: nowrap;
}

.trace-caret {
  width: 18px;
  color: var(--ink-faint);
  font-family: Georgia, serif;
  font-size: 15px;
  text-align: center;
}

.trace-body {
  padding: 4px 14px 13px;
  border-top: 1px solid var(--line);
}

.fallback-banner {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 8px 10px;
  margin: 9px 0 4px;
  color: #8a5a1c;
  background: rgba(170, 134, 82, 0.1);
  border-left: 2px solid var(--gold);
  font-size: 10px;
  line-height: 1.7;
}

.fallback-banner p {
  margin: 0;
}

.trace-empty {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 2px 8px;
  color: var(--ink-faint);
  font-size: 10px;
}

.trace-empty i {
  width: 6px;
  height: 6px;
  background: var(--cinnabar-soft);
  border-radius: 50%;
  animation: trace-pulse 1.1s ease-in-out infinite;
}

.trace-list {
  padding: 2px 0 0;
  margin: 0;
  list-style: none;
}

.trace-step {
  display: grid;
  grid-template-columns: 16px minmax(0, 1fr);
  gap: 7px;
  padding-top: 10px;
}

.step-axis {
  position: relative;
  display: flex;
  justify-content: center;
}

.step-axis::after {
  position: absolute;
  top: 9px;
  bottom: -12px;
  left: 50%;
  width: 1px;
  content: '';
  background: var(--line);
}

.trace-step:last-child .step-axis::after {
  display: none;
}

.step-axis i {
  position: relative;
  z-index: 1;
  width: 7px;
  height: 7px;
  margin-top: 4px;
  background: var(--surface);
  border: 1px solid var(--moss);
  border-radius: 50%;
}

.trace-step.is-error .step-axis i {
  background: var(--cinnabar);
  border-color: var(--cinnabar);
}

.trace-step.is-running .step-axis i {
  background: var(--gold);
  border-color: var(--gold);
  animation: trace-pulse 1s ease-in-out infinite;
}

.trace-step.is-skipped .step-axis i {
  border-color: var(--line-strong);
}

.step-copy {
  min-width: 0;
}

.step-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 7px;
}

.step-head strong {
  font-size: 10px;
  font-weight: 600;
}

.step-tool {
  padding: 1px 5px;
  color: var(--ink-faint);
  background: rgba(25, 36, 31, 0.05);
  border-radius: 2px;
  font-family: Consolas, monospace;
  font-size: 8px;
}

.step-status {
  color: var(--moss);
  font-size: 8px;
  font-weight: 600;
}

.trace-step.is-error .step-status {
  color: var(--cinnabar);
}

.trace-step.is-skipped .step-status {
  color: var(--ink-faint);
}

.step-time {
  margin-left: auto;
  color: var(--ink-faint);
  font-family: Georgia, serif;
  font-size: 8px;
}

.step-copy p {
  margin: 3px 0 0;
  color: var(--ink-soft);
  font-size: 10px;
  line-height: 1.65;
}

@keyframes trace-pulse {
  0%,
  100% {
    opacity: 0.3;
  }
  50% {
    opacity: 1;
  }
}
</style>
