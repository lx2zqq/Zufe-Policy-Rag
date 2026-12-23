<script setup lang="ts">
import type { ComponentPublicInstance } from 'vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'

import { demoCases } from './demoData'
import { prefersReducedMotion } from '@/utils/motion'

interface RenderedPart {
  text?: string
  citeId?: number
}

interface BeamGeometry {
  path: string
  x1: number
  y1: number
  x2: number
  y2: number
}

const activeIndex = ref(0)
const currentStep = ref(0)
const visibleChars = ref(0)
const typing = ref(false)
const finished = ref(false)
const activeCite = ref<number | null>(null)
const hoverCiteId = ref<number | null>(null)
const pulseSourceId = ref<number | null>(null)
const webScanIndex = ref(-1)
const webHit = ref(false)
const taskGenerated = ref(false)
const beam = ref<BeamGeometry | null>(null)
const beamKey = ref(0)

const bodyRef = ref<HTMLElement | null>(null)
const citeRefs = new Map<number, HTMLElement>()
const sourceRefs = new Map<number, HTMLElement>()

const emittedCiteIds = new Set<number>()
let timeouts: number[] = []
let typeTimer: number | undefined
let pulseTimer: number | undefined
let taskTimer: number | undefined
let beamFrame: number | undefined
let beamResizeObserver: ResizeObserver | null = null
let runToken = 0
let disposed = false

const activeCase = computed(() => demoCases[activeIndex.value])
const activeSteps = computed(() => activeCase.value.steps)
const webSearch = computed(() => activeCase.value.webSearch)
const taskPreview = computed(() => activeCase.value.taskPreview)
const focusedCiteId = computed(() => hoverCiteId.value ?? activeCite.value)
const isWebCase = computed(() => Boolean(webSearch.value))
const showWebScanner = computed(() => isWebCase.value && currentStep.value >= 1)
const sourcesReady = computed(() =>
  isWebCase.value ? webHit.value || currentStep.value >= 2 : currentStep.value >= 1,
)
const showExcludedCard = computed(
  () =>
    !isWebCase.value &&
    currentStep.value === 1 &&
    activeCase.value.excludedDocs.length > 0,
)

// 打字机按字符预算截断：角标需等它之前的文字全部输出后才出现。
const visibleParts = computed<RenderedPart[]>(() => {
  const parts: RenderedPart[] = []
  const revealed = visibleChars.value
  let textBefore = 0
  for (const part of activeCase.value.answer) {
    if (part.kind === 'text') {
      const remaining = revealed - textBefore
      if (remaining <= 0) {
        break
      }
      parts.push({ text: part.text.slice(0, remaining) })
      textBefore += part.text.length
    } else if (revealed >= textBefore) {
      parts.push({ citeId: part.id })
    }
  }
  return parts
})

const visibleCiteCount = computed(
  () => visibleParts.value.filter((part) => part.citeId !== undefined).length,
)

const waitingLabel = computed(() => {
  if (currentStep.value <= 0) {
    return '正在理解问题与身份…'
  }
  if (currentStep.value === 1) {
    return isWebCase.value
      ? '政策库暂未收录，正在检索校内官网…'
      : '已命中条款，正在裁决版本与身份…'
  }
  return '正在逐条溯源，组织回答…'
})

const excludedLabel = computed(() =>
  activeCase.value.excludedDocs[0]?.reason === '身份不符' ? '身份分流' : '版本裁决',
)

const excludedPrefix = computed(() => {
  const docs = activeCase.value.excludedDocs
  if (!docs.length) {
    return ''
  }
  return docs[0].reason === '已废止'
    ? `已自动排除已废止旧版 ${docs.length} 份：`
    : `已自动过滤不适用条款 ${docs.length} 份：`
})

const excludedSummary = computed(() =>
  activeCase.value.excludedDocs.map((doc) => `${doc.title}（${doc.reason}）`).join('、'),
)

function totalCharsOf(index: number): number {
  return demoCases[index].answer.reduce(
    (sum, part) => sum + (part.kind === 'text' ? part.text.length : 0),
    0,
  )
}

function clearTimers(): void {
  timeouts.forEach((id) => window.clearTimeout(id))
  timeouts = []
  if (typeTimer !== undefined) {
    window.clearInterval(typeTimer)
    typeTimer = undefined
  }
  if (pulseTimer !== undefined) {
    window.clearTimeout(pulseTimer)
    pulseTimer = undefined
  }
  if (taskTimer !== undefined) {
    window.clearTimeout(taskTimer)
    taskTimer = undefined
  }
  if (beamFrame !== undefined) {
    window.cancelAnimationFrame(beamFrame)
    beamFrame = undefined
  }
}

function schedule(task: () => void, delay: number): void {
  const token = runToken
  timeouts.push(
    window.setTimeout(() => {
      if (disposed || token !== runToken) {
        return
      }
      task()
    }, delay),
  )
}

function triggerPulse(id: number): void {
  if (disposed || prefersReducedMotion()) {
    return
  }
  if (pulseTimer !== undefined) {
    window.clearTimeout(pulseTimer)
  }
  pulseSourceId.value = id
  pulseTimer = window.setTimeout(() => {
    pulseTimer = undefined
    if (pulseSourceId.value === id) {
      pulseSourceId.value = null
    }
  }, 950)
}

function generateTask(): void {
  if (disposed || !activeCase.value.taskPreview || taskGenerated.value) {
    return
  }
  if (taskTimer !== undefined) {
    window.clearTimeout(taskTimer)
    taskTimer = undefined
  }
  taskGenerated.value = true
}

function scheduleAutoTask(): void {
  if (
    disposed ||
    prefersReducedMotion() ||
    !activeCase.value.taskPreview ||
    taskGenerated.value
  ) {
    return
  }
  if (taskTimer !== undefined) {
    window.clearTimeout(taskTimer)
  }
  const token = runToken
  taskTimer = window.setTimeout(() => {
    taskTimer = undefined
    if (disposed || token !== runToken) {
      return
    }
    generateTask()
  }, 1100)
}

function startTyping(total: number): void {
  if (total <= 0) {
    typing.value = false
    finished.value = true
    scheduleAutoTask()
    return
  }
  typing.value = true
  const token = runToken
  typeTimer = window.setInterval(() => {
    if (disposed || token !== runToken) {
      return
    }
    // 每帧输出 1–2 个字符，比匀速逐字更接近真实流式节奏。
    visibleChars.value = Math.min(total, visibleChars.value + 1 + Math.floor(Math.random() * 2))
    if (visibleChars.value >= total) {
      if (typeTimer !== undefined) {
        window.clearInterval(typeTimer)
        typeTimer = undefined
      }
      typing.value = false
      finished.value = true
      scheduleAutoTask()
    }
  }, 24)
}

function play(index: number): void {
  clearTimers()
  runToken += 1
  activeIndex.value = index
  currentStep.value = 0
  visibleChars.value = 0
  typing.value = false
  finished.value = false
  activeCite.value = null
  hoverCiteId.value = null
  pulseSourceId.value = null
  webScanIndex.value = -1
  webHit.value = false
  taskGenerated.value = false
  beam.value = null
  emittedCiteIds.clear()
  citeRefs.clear()
  sourceRefs.clear()

  const target = demoCases[index]
  const total = totalCharsOf(index)

  if (prefersReducedMotion()) {
    currentStep.value = target.steps.length - 1
    visibleChars.value = total
    finished.value = true
    if (target.webSearch) {
      webScanIndex.value = target.webSearch.domains.length
      webHit.value = true
    }
    if (target.taskPreview) {
      taskGenerated.value = true
    }
    return
  }

  schedule(() => {
    currentStep.value = 1
  }, 1050)

  if (target.webSearch) {
    const domains = target.webSearch.domains
    domains.forEach((_, domainIndex) => {
      schedule(() => {
        webScanIndex.value = domainIndex
      }, 1320 + domainIndex * 300)
    })
    const hitAt = 1320 + domains.length * 300
    schedule(() => {
      webScanIndex.value = domains.length
      webHit.value = true
    }, hitAt)
    schedule(() => {
      currentStep.value = 2
    }, hitAt + 360)
    schedule(() => {
      startTyping(total)
    }, hitAt + 620)
  } else {
    schedule(() => {
      currentStep.value = 2
    }, 2400)
    schedule(() => {
      startTyping(total)
    }, 2670)
  }
}

function setCiteRef(
  id: number | undefined,
  el: Element | ComponentPublicInstance | null,
): void {
  if (id === undefined) {
    return
  }
  if (el instanceof HTMLElement) {
    citeRefs.set(id, el)
  } else {
    citeRefs.delete(id)
  }
  if (focusedCiteId.value === id) {
    scheduleBeam()
  }
}

function setSourceRef(
  id: number,
  el: Element | ComponentPublicInstance | null,
): void {
  if (el instanceof HTMLElement) {
    sourceRefs.set(id, el)
  } else {
    sourceRefs.delete(id)
  }
  if (focusedCiteId.value === id) {
    scheduleBeam()
  }
}

function hoverCitation(id: number | undefined): void {
  if (id === undefined) {
    return
  }
  hoverCiteId.value = id
}

function clearHoverCitation(id: number | undefined): void {
  if (id !== undefined && hoverCiteId.value === id) {
    hoverCiteId.value = null
  }
}

function focusCitation(id: number | undefined, fromSource = false): void {
  if (id === undefined) {
    return
  }
  activeCite.value = activeCite.value === id ? null : id
  if (
    fromSource ||
    activeCite.value === null ||
    !window.matchMedia('(max-width: 980px)').matches
  ) {
    return
  }
  void nextTick(() => {
    const target = sourceRefs.get(id)
    target?.scrollIntoView({
      behavior: prefersReducedMotion() ? 'auto' : 'smooth',
      block: 'center',
    })
  })
}

function scheduleBeam(): void {
  if (disposed || beamFrame !== undefined) {
    return
  }
  beamFrame = window.requestAnimationFrame(() => {
    beamFrame = undefined
    updateBeam()
  })
}

function updateBeam(): void {
  if (disposed) {
    beam.value = null
    return
  }
  const id = focusedCiteId.value
  if (id === null || window.innerWidth <= 980) {
    beam.value = null
    return
  }
  const body = bodyRef.value
  const citeEl = citeRefs.get(id)
  const sourceEl = sourceRefs.get(id)
  if (!body || !citeEl || !sourceEl) {
    beam.value = null
    return
  }
  const bodyRect = body.getBoundingClientRect()
  const citeRect = citeEl.getBoundingClientRect()
  const sourceRect = sourceEl.getBoundingClientRect()
  if (!bodyRect.width || !citeRect.width || !sourceRect.width) {
    beam.value = null
    return
  }
  const x1 = citeRect.right - bodyRect.left
  const y1 = citeRect.top + citeRect.height / 2 - bodyRect.top
  const x2 = sourceRect.left - bodyRect.left
  const y2 = sourceRect.top + Math.min(sourceRect.height * 0.36, 72) - bodyRect.top
  if (x2 <= x1 + 8) {
    beam.value = null
    return
  }
  const dx = Math.max(44, (x2 - x1) * 0.46)
  const path = `M ${x1.toFixed(1)} ${y1.toFixed(1)} C ${(x1 + dx).toFixed(1)} ${y1.toFixed(1)}, ${(
    x2 - dx
  ).toFixed(1)} ${y2.toFixed(1)}, ${x2.toFixed(1)} ${y2.toFixed(1)}`
  if (beam.value?.path === path) {
    return
  }
  beam.value = { path, x1, y1, x2, y2 }
  beamKey.value += 1
}

function handleResize(): void {
  scheduleBeam()
}

watch(focusedCiteId, scheduleBeam)
watch(visibleCiteCount, scheduleBeam)
watch(currentStep, scheduleBeam)
watch(visibleParts, (parts) => {
  if (disposed || prefersReducedMotion()) {
    return
  }
  for (const part of parts) {
    if (part.citeId !== undefined && !emittedCiteIds.has(part.citeId)) {
      emittedCiteIds.add(part.citeId)
      triggerPulse(part.citeId)
    }
  }
})

onMounted(() => {
  window.addEventListener('resize', handleResize, { passive: true })
  if (typeof ResizeObserver !== 'undefined' && bodyRef.value) {
    // 回答流式换行或「我的事项」展开会改变容器尺寸，光束可见时同步重算端点。
    beamResizeObserver = new ResizeObserver(() => {
      if (focusedCiteId.value !== null) {
        scheduleBeam()
      }
    })
    beamResizeObserver.observe(bodyRef.value)
  }
  play(0)
})

onBeforeUnmount(() => {
  disposed = true
  clearTimers()
  window.removeEventListener('resize', handleResize)
  beamResizeObserver?.disconnect()
  beamResizeObserver = null
  citeRefs.clear()
  sourceRefs.clear()
  beam.value = null
})
</script>

<template>
  <div class="demo-frame">
    <div class="demo-tabs" role="tablist" aria-label="示例问题">
      <button
        v-for="(item, index) in demoCases"
        :id="`demo-tab-${item.key}`"
        :key="item.key"
        type="button"
        role="tab"
        class="demo-tab"
        aria-controls="qa-demo-panel"
        :class="{ 'is-active': index === activeIndex }"
        :aria-selected="index === activeIndex"
        @click="play(index)"
      >
        <span class="tab-index">Q{{ index + 1 }}</span>
        <span>{{ item.tab }}</span>
      </button>
    </div>

    <div class="demo-progress">
      <ol class="demo-steps">
        <li
          v-for="(step, index) in activeSteps"
          :key="step.title"
          class="demo-step"
          :class="{ 'is-active': currentStep === index, 'is-done': currentStep > index }"
        >
          <span class="step-dot">
            <svg
              v-if="currentStep > index"
              width="11"
              height="11"
              viewBox="0 0 12 12"
              aria-hidden="true"
            >
              <path
                d="M2.5 6.2 5 8.6l4.5-5"
                fill="none"
                stroke="currentColor"
                stroke-width="1.6"
                stroke-linecap="round"
                stroke-linejoin="round"
              />
            </svg>
            <template v-else>0{{ index + 1 }}</template>
          </span>
          <span class="step-copy">
            <strong>{{ step.title }}</strong>
            <span v-if="currentStep >= index" class="step-detail">
              {{ step.detail }}
            </span>
          </span>
        </li>
      </ol>
    </div>

    <div
      id="qa-demo-panel"
      ref="bodyRef"
      class="demo-body"
      role="tabpanel"
      :aria-labelledby="`demo-tab-${activeCase.key}`"
    >
      <div class="answer-pane">
        <div class="answer-question">
          <span class="question-badge">问</span>
          <div class="question-copy">
            <p>{{ activeCase.question }}</p>
            <span class="identity-chip">
              <span class="identity-dot" aria-hidden="true"></span>
              已识别身份 · {{ activeCase.identity }}
            </span>
          </div>
        </div>

        <div class="answer-content">
          <p v-if="visibleChars === 0 && !typing && !finished" class="answer-waiting">
            {{ waitingLabel }}
          </p>
          <p class="answer-text" :aria-busy="typing">
            <template v-for="(part, index) in visibleParts" :key="index">
              <span v-if="part.text">{{ part.text }}</span>
              <button
                v-else-if="part.citeId !== undefined"
                :ref="(el) => setCiteRef(part.citeId, el)"
                type="button"
                class="cite-mark"
                :data-cite="part.citeId"
                :class="{ 'is-active': focusedCiteId === part.citeId }"
                :aria-label="`查看第 ${part.citeId} 条原文依据`"
                @mouseenter="hoverCitation(part.citeId)"
                @mouseleave="clearHoverCitation(part.citeId)"
                @focus="hoverCitation(part.citeId)"
                @blur="clearHoverCitation(part.citeId)"
                @click="focusCitation(part.citeId)"
              >
                [{{ part.citeId }}]
              </button>
            </template>
            <span v-if="typing" class="typing-caret" aria-hidden="true"></span>
          </p>

          <div v-if="finished" class="answer-verified" aria-live="polite">
            <svg width="13" height="13" viewBox="0 0 14 14" aria-hidden="true">
              <circle
                cx="7"
                cy="7"
                r="5.6"
                fill="none"
                stroke="currentColor"
                stroke-width="1.1"
              />
              <path
                d="M4.4 7.2 6.2 9l3.4-3.8"
                fill="none"
                stroke="currentColor"
                stroke-width="1.3"
                stroke-linecap="round"
                stroke-linejoin="round"
              />
            </svg>
            <span>已核对 {{ activeCase.sources.length }} 条{{ isWebCase ? '官网' : '原文' }}依据</span>
          </div>

          <template v-if="finished && taskPreview">
            <div class="task-action-bar">
              <div class="task-action-copy">
                <span class="task-action-icon" aria-hidden="true">✓</span>
                <div>
                  <strong>材料清单已整理</strong>
                  <span>转为可勾选的个人待办，附上截止节点</span>
                </div>
              </div>
              <button
                type="button"
                class="task-action-btn"
                :class="{ 'is-done': taskGenerated }"
                :disabled="taskGenerated"
                @click="generateTask"
              >
                {{ taskGenerated ? '已加入我的事项' : '一键生成个人待办' }}
              </button>
            </div>

            <Transition name="task-reveal">
              <div v-if="taskGenerated" class="task-preview">
                <header class="task-preview-head">
                  <div>
                    <span class="task-preview-kicker">我的事项</span>
                    <h4>{{ taskPreview?.title }}</h4>
                  </div>
                  <span class="task-due">截止 · {{ taskPreview?.dueLabel }}</span>
                </header>
                <ul class="task-preview-list">
                  <li
                    v-for="(step, index) in taskPreview?.steps ?? []"
                    :key="step.label"
                  >
                    <span class="task-check" aria-hidden="true">{{ index + 1 }}</span>
                    <span class="task-step-label">{{ step.label }}</span>
                    <span class="task-step-due">{{ step.due }}</span>
                  </li>
                </ul>
                <footer class="task-preview-foot">
                  <span>已加入「我的事项」</span>
                  <RouterLink to="/login?redirect=/tasks">登录后查看 →</RouterLink>
                </footer>
              </div>
            </Transition>
          </template>
        </div>

        <div class="answer-footer">
          <button type="button" class="text-button" @click="play(activeIndex)">
            <svg width="13" height="13" viewBox="0 0 14 14" aria-hidden="true">
              <path
                d="M11.4 5.2A4.6 4.6 0 1 0 11.8 8"
                fill="none"
                stroke="currentColor"
                stroke-width="1.3"
                stroke-linecap="round"
              />
              <path
                d="M11.6 2.4v3h-3"
                fill="none"
                stroke="currentColor"
                stroke-width="1.3"
                stroke-linecap="round"
                stroke-linejoin="round"
              />
            </svg>
            重播演示
          </button>
          <RouterLink class="text-link" to="/login">
            登录后亲自提问 <span aria-hidden="true">→</span>
          </RouterLink>
        </div>
      </div>

      <aside class="source-pane" aria-label="原文依据">
        <header class="source-pane-head">
          <span class="source-title">原文依据</span>
          <span v-if="sourcesReady" class="source-count">
            {{ activeCase.sources.length }} 条
          </span>
        </header>

        <div v-if="currentStep < 1" class="source-loading">
          <span class="skeleton-line"></span>
          <span class="skeleton-line"></span>
          <span class="skeleton-line"></span>
          <p>{{ isWebCase ? '正在检索校内政策库…' : '正在检索条款并裁决版本…' }}</p>
        </div>

        <template v-else>
          <div v-if="showWebScanner" class="web-scanner" :class="{ 'is-hit': webHit }">
            <div class="web-scanner-head">
              <span class="web-scanner-label">官网实时检索</span>
              <span class="web-scanner-note">
                {{ webHit ? '命中官方页面 · 已抓取原文' : '政策库未收录 · 扫描校内官方域名' }}
              </span>
            </div>
            <ul class="web-domain-list">
              <li
                v-for="(domain, index) in webSearch?.domains ?? []"
                :key="domain"
                class="web-domain"
                :class="{
                  'is-scanning': webScanIndex === index && !webHit,
                  'is-scanned': webScanIndex > index || webHit,
                  'is-hit': webHit && (webSearch?.matchedDomains.includes(domain) ?? false),
                }"
              >
                <span class="web-domain-dot" aria-hidden="true"></span>
                <span class="web-domain-name">{{ domain }}</span>
                <span
                  v-if="webHit && (webSearch?.matchedDomains.includes(domain) ?? false)"
                  class="web-domain-hit"
                >
                  命中
                </span>
              </li>
            </ul>
            <p v-if="!webHit" class="web-kb-miss">
              政策库暂未收录最新通知，正在转查校内官网…
            </p>
            <p v-else class="web-kb-miss is-hit">
              已命中 {{ webSearch?.matchedDomains.join(' / ') }} 公开页面，仅采用校内官网原文
            </p>
          </div>

          <div v-if="!sourcesReady" class="source-loading">
            <span class="skeleton-line"></span>
            <span class="skeleton-line"></span>
            <span class="skeleton-line"></span>
            <p>{{ webHit ? '正在整理官网原文…' : '正在依次核对校内官方域名…' }}</p>
          </div>

          <div
            v-else
            class="source-list"
            :class="{ 'is-adjudicating': currentStep === 1 && !isWebCase }"
          >
            <Transition name="excluded-collapse">
              <div v-if="showExcludedCard" class="excluded-stack">
                <div class="excluded-stack-inner">
                  <article
                    v-for="doc in activeCase.excludedDocs"
                    :key="`excluded-${doc.title}`"
                    class="source-card excluded-card"
                    :class="
                      doc.reason === '已废止' ? 'is-reason-repealed' : 'is-reason-filtered'
                    "
                  >
                    <header>
                      <span class="source-index excluded-index">
                        {{ doc.reason === '已废止' ? '旧版' : '不适用' }}
                      </span>
                      <span class="source-clause">{{ doc.edition }}</span>
                    </header>
                    <h3>
                      <span class="excluded-strike">{{ doc.title }}</span>
                    </h3>
                    <p class="excluded-note">{{ doc.note }}</p>
                    <span class="excluded-stamp">{{ doc.reason }}</span>
                  </article>
                </div>
              </div>
            </Transition>

            <article
              v-for="source in activeCase.sources"
              :id="`demo-source-${source.id}`"
              :key="source.id"
              :ref="(el) => setSourceRef(source.id, el)"
              :data-source="source.id"
              class="source-card"
              role="button"
              tabindex="0"
              :aria-pressed="activeCite === source.id"
              :class="{
                'is-web': source.kind === 'web',
                'is-fresh': isWebCase && webHit && currentStep < 2,
                'is-adjudicated': !isWebCase && currentStep >= 1,
                'is-entering': !isWebCase && currentStep === 1,
                'is-active': focusedCiteId === source.id,
                'is-selected': activeCite === source.id,
                'is-pulsing': pulseSourceId === source.id,
              }"
              @mouseenter="hoverCitation(source.id)"
              @mouseleave="clearHoverCitation(source.id)"
              @focus="hoverCitation(source.id)"
              @blur="clearHoverCitation(source.id)"
              @click="focusCitation(source.id, true)"
              @keydown.enter.prevent="focusCitation(source.id, true)"
              @keydown.space.prevent="focusCitation(source.id, true)"
            >
              <header>
                <span class="source-index">[{{ source.id }}]</span>
                <span class="source-tag" :class="{ 'is-web': source.kind === 'web' }">
                  {{ source.tag }}
                </span>
                <span class="source-clause">{{ source.clause }}</span>
              </header>
              <h3>{{ source.title }}</h3>
              <p class="source-edition">{{ source.edition }}</p>
              <p v-if="source.domain" class="source-domain">
                来源域名 · {{ source.domain }}
              </p>
              <blockquote>{{ source.excerpt }}</blockquote>
            </article>

            <Transition name="excluded-summary">
              <p
                v-if="currentStep >= 2 && activeCase.excludedDocs.length"
                class="source-excluded"
              >
                <span class="excluded-mark">{{ excludedLabel }}</span>
                {{ excludedPrefix }}{{ excludedSummary }}
              </p>
            </Transition>
          </div>
        </template>
      </aside>

      <svg v-if="beam" :key="beamKey" class="trace-overlay" aria-hidden="true">
        <path class="beam-path" :d="beam.path" pathLength="1" />
        <path class="beam-flow" :d="beam.path" />
        <circle class="beam-node" :cx="beam.x1" :cy="beam.y1" r="3" />
        <circle class="beam-node beam-node-end" :cx="beam.x2" :cy="beam.y2" r="3.2" />
      </svg>
    </div>
  </div>

  <p class="demo-note">演示示例 · 实际条款请登录后检索</p>
</template>

<style scoped>
.demo-frame {
  overflow: hidden;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-pop);
}

.demo-note {
  margin: 10px 2px 0;
  color: var(--ink-muted);
  font-size: 11.5px;
  letter-spacing: 0.02em;
  text-align: right;
}

.demo-tabs {
  display: flex;
  gap: 6px;
  padding: 12px clamp(14px, 2vw, 20px);
  overflow-x: auto;
  background: linear-gradient(180deg, #fff, #fbf9f4);
  border-bottom: 1px solid var(--line);
  scrollbar-width: none;
}

.demo-tabs::-webkit-scrollbar {
  display: none;
}

.demo-tab {
  display: inline-flex;
  flex: 0 0 auto;
  gap: 8px;
  align-items: center;
  padding: 8px 16px;
  color: var(--ink-faint);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 999px;
  font-size: 13px;
  white-space: nowrap;
  cursor: pointer;
  transition:
    color var(--dur) var(--ease),
    background-color var(--dur) var(--ease),
    border-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.demo-tab:hover {
  color: var(--ink-soft);
  background: var(--surface-muted);
}

.demo-tab.is-active {
  color: var(--ink);
  background: var(--surface);
  border-color: var(--line-strong);
  box-shadow:
    0 1px 2px rgba(15, 23, 42, 0.04),
    0 6px 16px -12px rgba(30, 58, 95, 0.4);
  font-weight: 600;
}

.tab-index {
  color: var(--cinnabar);
  font-family: var(--font-mono);
  font-size: 11px;
  letter-spacing: 0.02em;
}

.demo-progress {
  padding: 19px clamp(16px, 2.6vw, 28px);
  background: var(--canvas);
  border-bottom: 1px solid var(--line);
}

.demo-steps {
  position: relative;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: clamp(10px, 2vw, 26px);
  padding: 0;
  margin: 0;
  list-style: none;
}

.demo-steps::before {
  position: absolute;
  top: 13px;
  right: 12%;
  left: 12%;
  height: 1px;
  content: '';
  background: var(--line-strong);
}

.demo-step {
  position: relative;
  z-index: 1;
  display: flex;
  gap: 10px;
  align-items: flex-start;
  min-width: 0;
}

.step-dot {
  display: grid;
  flex: 0 0 27px;
  width: 27px;
  height: 27px;
  color: var(--ink-muted);
  background: var(--canvas);
  border: 1px solid var(--line-strong);
  border-radius: 50%;
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 500;
  place-items: center;
  transition:
    color var(--dur) var(--ease),
    background-color var(--dur) var(--ease),
    border-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.demo-step.is-active .step-dot {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
  box-shadow: 0 0 0 4px rgba(30, 58, 95, 0.08);
}

.demo-step.is-done .step-dot {
  color: #fff;
  background: var(--indigo-bright);
  border-color: var(--indigo-bright);
}

.step-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  padding-top: 3px;
}

.step-copy strong {
  color: var(--ink-muted);
  font-size: 12.5px;
  font-weight: 500;
  line-height: 1.5;
  transition: color var(--dur) var(--ease);
}

.demo-step.is-active .step-copy strong,
.demo-step.is-done .step-copy strong {
  color: var(--ink);
}

.step-detail {
  color: var(--ink-muted);
  font-size: 11.5px;
  line-height: 1.55;
  animation: detail-in 0.32s var(--ease) both;
}

.demo-step.is-active .step-detail {
  color: var(--indigo);
}

.demo-body {
  position: relative;
  display: grid;
  grid-template-columns: minmax(0, 1.06fr) minmax(0, 0.94fr);
  min-height: 400px;
}

.answer-pane {
  display: flex;
  flex-direction: column;
  padding: clamp(20px, 3vw, 30px);
}

.answer-question {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  padding: 12px 14px;
  background: var(--surface-muted);
  border: 1px solid rgba(16, 24, 40, 0.05);
  border-radius: 12px;
}

.question-badge {
  display: grid;
  flex: 0 0 22px;
  width: 22px;
  height: 22px;
  margin-top: 1px;
  color: #fff;
  background: var(--indigo);
  border-radius: 7px;
  font-family: var(--font-serif);
  font-size: 12px;
  place-items: center;
}

.question-copy {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.question-copy p {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 14.5px;
  font-weight: 600;
  line-height: 1.6;
}

.identity-chip {
  display: inline-flex;
  align-self: flex-start;
  gap: 5px;
  align-items: center;
  padding: 1px 7px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.1);
  border-radius: 999px;
  font-size: 10.5px;
  line-height: 1.6;
}

.identity-dot {
  width: 4px;
  height: 4px;
  background: var(--indigo-bright);
  border-radius: 50%;
}

.answer-content {
  flex: 1;
  padding-top: 22px;
}

.answer-waiting {
  margin: 0;
  color: var(--ink-muted);
  font-size: 13px;
  line-height: 1.9;
  animation: waiting-pulse 1.6s ease-in-out infinite;
}

.answer-text {
  margin: 0;
  color: var(--ink-soft);
  font-size: 14.5px;
  line-height: 2;
  text-align: justify;
}

.cite-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 21px;
  height: 19px;
  padding: 0 5px;
  margin: 0 2px;
  color: var(--indigo);
  vertical-align: baseline;
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.14);
  border-radius: 5px;
  font-family: var(--font-mono);
  font-size: 10.5px;
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
  transform: translateY(-1px);
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.cite-mark:hover {
  background: var(--indigo-soft);
  border-color: rgba(30, 58, 95, 0.3);
}

.cite-mark.is-active {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
  box-shadow: 0 0 0 3px rgba(30, 58, 95, 0.1);
}

.typing-caret {
  display: inline-block;
  width: 2px;
  height: 1.05em;
  margin-left: 2px;
  vertical-align: -0.16em;
  background: var(--cinnabar);
  animation: caret-blink 0.9s steps(1) infinite;
}

.answer-verified {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  padding: 5px 10px;
  margin-top: 18px;
  color: var(--moss);
  background: var(--success-faint);
  border: 1px solid rgba(47, 125, 91, 0.14);
  border-radius: 999px;
  font-size: 11.5px;
  animation: detail-in 0.4s var(--ease) both;
}

/* ---------- 问答转事项 ---------- */
.task-action-bar {
  display: flex;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
  padding: 10px 12px;
  margin-top: 14px;
  background: linear-gradient(120deg, #f6f4ee, #fbf9f4);
  border: 1px solid var(--line);
  border-radius: 12px;
  animation: detail-in 0.4s var(--ease) both;
}

.task-action-copy {
  display: flex;
  gap: 9px;
  align-items: center;
  min-width: 0;
}

.task-action-icon {
  display: grid;
  flex: 0 0 24px;
  width: 24px;
  height: 24px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.12);
  border-radius: 8px;
  font-family: var(--font-serif);
  font-size: 12px;
  place-items: center;
}

.task-action-copy strong {
  display: block;
  color: var(--ink);
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1.4;
}

.task-action-copy span {
  display: block;
  color: var(--ink-muted);
  font-size: 11px;
  line-height: 1.5;
}

.task-action-btn {
  display: inline-flex;
  flex: 0 0 auto;
  gap: 5px;
  align-items: center;
  padding: 7px 13px;
  color: #fff;
  background: var(--indigo);
  border: 1px solid transparent;
  border-radius: 999px;
  box-shadow: 0 8px 18px -12px rgba(30, 58, 95, 0.55);
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition:
    background-color 0.2s var(--ease),
    transform 0.2s var(--ease),
    box-shadow 0.2s var(--ease);
}

.task-action-btn:hover:not(:disabled) {
  background: var(--indigo-bright);
  box-shadow: 0 10px 20px -12px rgba(30, 58, 95, 0.62);
  transform: translateY(-1px);
}

.task-action-btn:disabled,
.task-action-btn.is-done {
  color: var(--moss);
  background: var(--success-faint);
  border-color: rgba(47, 125, 91, 0.18);
  box-shadow: none;
  cursor: default;
}

.task-preview {
  padding: 13px 14px 12px;
  margin-top: 12px;
  background: #fff;
  border: 1px solid rgba(30, 58, 95, 0.16);
  border-radius: 14px;
  box-shadow: 0 14px 30px -24px rgba(30, 58, 95, 0.5);
}

.task-preview-head {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  justify-content: space-between;
  margin-bottom: 9px;
}

.task-preview-kicker {
  color: var(--indigo);
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 0.08em;
}

.task-preview h4 {
  margin: 2px 0 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.45;
}

.task-due {
  flex: 0 0 auto;
  padding: 2px 8px;
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border: 1px solid rgba(178, 58, 43, 0.14);
  border-radius: 999px;
  font-size: 10.5px;
  white-space: nowrap;
}

.task-preview-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 0;
  margin: 0;
  list-style: none;
}

.task-preview-list li {
  display: flex;
  gap: 8px;
  align-items: center;
  padding: 6px 8px;
  color: var(--ink-soft);
  background: var(--surface-muted);
  border-radius: 8px;
  font-size: 11.5px;
  line-height: 1.5;
}

.task-check {
  display: grid;
  flex: 0 0 16px;
  width: 16px;
  height: 16px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.12);
  border-radius: 5px;
  font-family: var(--font-mono);
  font-size: 9px;
  place-items: center;
}

.task-step-label {
  flex: 1;
  min-width: 0;
}

.task-step-due {
  flex: 0 0 auto;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 10px;
  white-space: nowrap;
}

.task-preview-foot {
  display: flex;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  padding-top: 8px;
  margin-top: 9px;
  color: var(--moss);
  border-top: 1px dashed var(--line);
  font-size: 10.5px;
}

.task-preview-foot a {
  color: var(--indigo);
  font-weight: 600;
}

.task-reveal-enter-active,
.task-reveal-leave-active {
  transition:
    opacity 0.32s var(--ease),
    transform 0.32s var(--ease);
}

.task-reveal-enter-from,
.task-reveal-leave-to {
  opacity: 0;
  transform: translateY(-6px);
}

.answer-footer {
  display: flex;
  gap: 16px;
  align-items: center;
  justify-content: space-between;
  padding-top: 18px;
  margin-top: 22px;
  border-top: 1px dashed var(--line-strong);
}

.text-button {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  padding: 0;
  color: var(--ink-faint);
  background: none;
  border: 0;
  font-size: 12.5px;
  cursor: pointer;
  transition: color var(--dur-fast) var(--ease);
}

.text-button:hover {
  color: var(--indigo);
}

.text-link {
  color: var(--indigo);
  font-size: 12.5px;
  font-weight: 600;
  transition: color var(--dur-fast) var(--ease);
}

.text-link:hover {
  color: var(--indigo-bright);
  text-decoration: underline;
  text-underline-offset: 3px;
}

/* ---------- 原文依据 ---------- */
.source-pane {
  padding: clamp(18px, 2.4vw, 24px);
  background: linear-gradient(180deg, #fbfaf6, #fdfcf9);
  border-left: 1px solid var(--line);
}

.source-pane-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 13px;
}

.source-title {
  color: var(--ink-faint);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.08em;
}

.source-count {
  color: var(--indigo);
  font-family: var(--font-mono);
  font-size: 11px;
}

.source-loading {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding-top: 8px;
}

.source-loading .skeleton-line {
  height: 9px;
}

.source-loading .skeleton-line:nth-child(2) {
  width: 82%;
}

.source-loading .skeleton-line:nth-child(3) {
  width: 64%;
}

.source-loading p {
  margin: 6px 0 0;
  color: var(--ink-muted);
  font-size: 12px;
}

/* ---------- 官网实时检索扫描 ---------- */
.web-scanner {
  padding: 11px 12px 10px;
  margin-bottom: 10px;
  background: linear-gradient(150deg, #f3f8f6, #eef5f2);
  border: 1px solid rgba(15, 118, 110, 0.16);
  border-radius: 12px;
  transition:
    border-color 0.3s var(--ease),
    box-shadow 0.3s var(--ease);
}

.web-scanner.is-hit {
  border-color: rgba(15, 118, 110, 0.34);
  box-shadow: 0 0 0 3px rgba(15, 118, 110, 0.07);
}

.web-scanner-head {
  display: flex;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.web-scanner-label {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  color: #0f766e;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.06em;
}

.web-scanner-label::before {
  width: 5px;
  height: 5px;
  content: '';
  background: #0f766e;
  border-radius: 50%;
  box-shadow: 0 0 0 3px rgba(15, 118, 110, 0.12);
}

.web-scanner-note {
  color: var(--ink-muted);
  font-size: 10.5px;
  text-align: right;
}

.web-domain-list {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
  padding: 0;
  margin: 0;
  list-style: none;
}

.web-domain {
  position: relative;
  display: flex;
  gap: 6px;
  align-items: center;
  min-width: 0;
  padding: 4px 7px;
  overflow: hidden;
  color: var(--ink-muted);
  background: rgba(255, 255, 255, 0.72);
  border: 1px solid rgba(15, 118, 110, 0.1);
  border-radius: 7px;
  font-family: var(--font-mono);
  font-size: 9.8px;
  line-height: 1.45;
  transition:
    color 0.25s var(--ease),
    background-color 0.25s var(--ease),
    border-color 0.25s var(--ease),
    box-shadow 0.25s var(--ease);
}

.web-domain::after {
  position: absolute;
  inset: 0;
  z-index: 2;
  pointer-events: none;
  content: '';
  background: linear-gradient(
    100deg,
    transparent 30%,
    rgba(255, 255, 255, 0.7) 50%,
    transparent 70%
  );
  transform: translateX(-120%);
}

.web-domain.is-scanning {
  color: var(--ink-soft);
  background: #fff;
  border-color: rgba(15, 118, 110, 0.36);
  box-shadow: 0 0 0 3px rgba(15, 118, 110, 0.08);
}

.web-domain.is-scanning::after {
  animation: domain-sweep 0.7s var(--ease) both;
}

.web-domain.is-scanned {
  color: var(--ink-faint);
}

.web-domain.is-hit {
  color: #0f766e;
  background: #e6f4f1;
  border-color: rgba(15, 118, 110, 0.38);
  box-shadow: 0 0 0 2px rgba(15, 118, 110, 0.06);
  font-weight: 600;
}

.web-domain-dot {
  position: relative;
  z-index: 1;
  flex: 0 0 5px;
  width: 5px;
  height: 5px;
  background: rgba(15, 118, 110, 0.22);
  border-radius: 50%;
  transition:
    background-color 0.25s var(--ease),
    box-shadow 0.25s var(--ease);
}

.web-domain.is-scanning .web-domain-dot {
  background: #0f766e;
  box-shadow: 0 0 0 3px rgba(15, 118, 110, 0.16);
  animation: dot-pulse 0.55s ease-in-out infinite alternate;
}

.web-domain.is-hit .web-domain-dot {
  background: #0f766e;
  box-shadow: 0 0 0 3px rgba(15, 118, 110, 0.14);
}

.web-domain-name {
  position: relative;
  z-index: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.web-domain-hit {
  position: relative;
  z-index: 1;
  flex: 0 0 auto;
  padding: 0 5px;
  margin-left: auto;
  color: #fff;
  background: #0f766e;
  border-radius: 3px;
  font-family: var(--font-sans);
  font-size: 9px;
  line-height: 1.5;
}

.web-kb-miss {
  margin: 8px 0 0;
  color: var(--ink-muted);
  font-size: 11px;
  line-height: 1.6;
}

.web-kb-miss.is-hit {
  color: #0f766e;
}

/* ---------- 来源卡片与版本裁决 ---------- */
.source-list {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.source-list.is-adjudicating {
  padding: 4px;
  margin: -4px;
  overflow: hidden;
}

.source-list.is-adjudicating::after {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  z-index: 4;
  width: 42%;
  pointer-events: none;
  content: '';
  background: linear-gradient(
    95deg,
    transparent 0%,
    rgba(255, 255, 255, 0.75) 45%,
    rgba(214, 178, 122, 0.28) 55%,
    transparent 100%
  );
  transform: translateX(-130%) skewX(-8deg);
  animation: scan-sweep 1.05s var(--ease) 0.05s both;
}

.source-card {
  position: relative;
  z-index: 1;
  padding: 14px 15px 13px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 13px;
  cursor: pointer;
  transition:
    border-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease),
    background-color var(--dur) var(--ease);
}

.source-card:hover {
  border-color: rgba(30, 58, 95, 0.22);
}

.source-card.is-adjudicated {
  border-color: rgba(30, 58, 95, 0.2);
}

.source-card.is-active {
  border-color: rgba(30, 58, 95, 0.34);
  box-shadow:
    0 0 0 3px rgba(30, 58, 95, 0.06),
    0 10px 24px -18px rgba(30, 58, 95, 0.42);
  transform: translateY(-1px);
}

.source-card.is-selected {
  border-color: rgba(30, 58, 95, 0.42);
  box-shadow:
    0 0 0 3px rgba(30, 58, 95, 0.08),
    0 12px 26px -18px rgba(30, 58, 95, 0.5);
}

.source-card.is-web {
  --pulse-rgb: 15, 118, 110;
  border-color: rgba(15, 118, 110, 0.2);
}

.source-card.is-web.is-active {
  border-color: rgba(15, 118, 110, 0.4);
  box-shadow:
    0 0 0 3px rgba(15, 118, 110, 0.08),
    0 10px 24px -18px rgba(15, 118, 110, 0.4);
}

.source-card.is-web.is-selected {
  border-color: rgba(15, 118, 110, 0.46);
  box-shadow:
    0 0 0 3px rgba(15, 118, 110, 0.1),
    0 12px 26px -18px rgba(15, 118, 110, 0.46);
}

.source-card.is-entering {
  animation: card-lock 0.78s var(--ease) 0.32s both;
}

.source-card.is-entering + .source-card.is-entering {
  animation-delay: 0.4s;
}

.source-card.is-fresh {
  animation: source-in 0.45s var(--ease) both;
}

.source-card.is-fresh + .source-card.is-fresh {
  animation-delay: 0.09s;
}

.source-card.is-pulsing {
  animation: source-pulse 0.95s var(--ease);
}

.source-card > header {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  align-items: center;
}

.source-index {
  color: var(--indigo);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 600;
}

.source-tag {
  padding: 1px 7px;
  color: var(--moss);
  background: var(--success-faint);
  border: 1px solid rgba(47, 125, 91, 0.15);
  border-radius: 999px;
  font-size: 10.5px;
  line-height: 1.6;
}

.source-tag.is-web {
  color: #0f766e;
  background: #e6f4f1;
  border-color: rgba(15, 118, 110, 0.16);
  font-weight: 600;
}

.source-clause {
  margin-left: auto;
  color: var(--ink-muted);
  font-size: 10.5px;
}

.source-card h3 {
  margin: 7px 0 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.5;
}

.source-edition {
  margin: 2px 0 8px;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 10.5px;
}

.source-domain {
  display: inline-flex;
  align-items: center;
  padding: 0 6px;
  margin: -3px 0 8px;
  color: #0f766e;
  background: #f0f8f6;
  border: 1px solid rgba(15, 118, 110, 0.12);
  border-radius: 4px;
  font-family: var(--font-mono);
  font-size: 9.5px;
  line-height: 1.7;
}

.source-card blockquote {
  padding-left: 10px;
  margin: 0;
  color: var(--ink-faint);
  border-left: 2px solid rgba(30, 58, 95, 0.14);
  font-size: 12px;
  line-height: 1.8;
}

.excluded-stack {
  display: grid;
  grid-template-rows: 1fr;
}

.excluded-stack-inner {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-height: 0;
  overflow: hidden;
  animation: source-in 0.36s var(--ease) both;
}

.excluded-collapse-leave-active {
  overflow: hidden;
  pointer-events: none;
  transition:
    grid-template-rows 0.42s cubic-bezier(0.4, 0, 0.2, 1),
    opacity 0.32s var(--ease),
    transform 0.42s cubic-bezier(0.4, 0, 0.2, 1),
    margin-bottom 0.42s cubic-bezier(0.4, 0, 0.2, 1);
}

.excluded-collapse-leave-to {
  grid-template-rows: 0fr;
  margin-bottom: -10px;
  opacity: 0;
  transform: translateY(8px) scale(0.97);
}

.excluded-card {
  padding: 11px 13px 11px;
  cursor: default;
  background: #fbf9f5;
  border-style: dashed;
}

.excluded-card:hover {
  border-color: rgba(16, 24, 40, 0.14);
}

.excluded-card > header {
  padding-right: 56px;
}

.excluded-card .source-clause {
  margin-left: auto;
  text-align: right;
}

.excluded-index {
  color: var(--cinnabar);
}

.excluded-card.is-reason-filtered .excluded-index {
  color: var(--ink-faint);
}

.excluded-strike {
  position: relative;
  display: inline-block;
}

.excluded-strike::after {
  position: absolute;
  top: 52%;
  right: -2px;
  left: -2px;
  height: 1.5px;
  content: '';
  background: var(--cinnabar);
  border-radius: 2px;
  transform: scaleX(0);
  transform-origin: left center;
  animation: strike-grow 0.3s var(--ease) 0.32s both;
}

.excluded-note {
  margin: 6px 0 0;
  color: var(--ink-muted);
  font-size: 11px;
  line-height: 1.6;
}

.excluded-stamp {
  position: absolute;
  top: 12px;
  right: 12px;
  z-index: 2;
  padding: 1px 7px;
  color: #fff;
  background: var(--cinnabar);
  border: 1px solid rgba(255, 255, 255, 0.35);
  border-radius: 4px;
  font-family: var(--font-serif);
  font-size: 11px;
  letter-spacing: 0.08em;
  opacity: 0;
  transform: rotate(-8deg) scale(1.35);
  animation: stamp-in 0.32s var(--ease) 0.34s both;
}

.excluded-card.is-reason-filtered .excluded-stamp {
  background: var(--ink-faint);
}

.source-excluded {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  max-height: 120px;
  margin: 2px 2px 0;
  overflow: hidden;
  color: var(--ink-muted);
  font-size: 11px;
  line-height: 1.7;
}

.excluded-summary-enter-active {
  overflow: hidden;
  transition:
    max-height 0.34s cubic-bezier(0.4, 0, 0.2, 1) 0.14s,
    margin-top 0.34s cubic-bezier(0.4, 0, 0.2, 1) 0.14s,
    opacity 0.28s var(--ease) 0.14s;
}

.excluded-summary-enter-from {
  max-height: 0;
  margin-top: 0;
  opacity: 0;
}

.excluded-mark {
  flex: 0 0 auto;
  padding: 1px 6px;
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border: 1px solid rgba(178, 58, 43, 0.12);
  border-radius: 4px;
  font-size: 10px;
  letter-spacing: 0.04em;
}

/* ---------- 溯源光束 ---------- */
.trace-overlay {
  position: absolute;
  inset: 0;
  z-index: 6;
  width: 100%;
  height: 100%;
  overflow: visible;
  pointer-events: none;
}

.beam-path {
  fill: none;
  stroke: var(--indigo);
  stroke-width: 1.4;
  stroke-linecap: round;
  stroke-dasharray: 1;
  stroke-dashoffset: 1;
  opacity: 0.85;
  filter: drop-shadow(0 0 3px rgba(30, 58, 95, 0.2));
  animation: beam-draw 0.42s var(--ease) forwards;
}

.beam-flow {
  fill: none;
  stroke: var(--cinnabar);
  stroke-width: 2;
  stroke-linecap: round;
  stroke-dasharray: 2 10;
  opacity: 0.7;
  animation: beam-flow 0.9s linear infinite;
}

.beam-node {
  fill: var(--surface);
  stroke: var(--indigo);
  stroke-width: 1.4;
}

.beam-node-end {
  fill: var(--indigo);
  stroke: var(--surface);
  stroke-width: 1.6;
}

@keyframes detail-in {
  from {
    opacity: 0;
    transform: translateY(3px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

@keyframes source-in {
  from {
    opacity: 0;
    transform: translateY(6px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

@keyframes card-lock {
  0% {
    opacity: 0;
    border-color: var(--line);
    box-shadow: none;
    transform: translateY(10px);
  }
  45% {
    opacity: 1;
    transform: translateY(3px);
  }
  100% {
    opacity: 1;
    border-color: rgba(30, 58, 95, 0.34);
    box-shadow:
      0 0 0 3px rgba(30, 58, 95, 0.06),
      0 12px 24px -20px rgba(30, 58, 95, 0.5);
    transform: translateY(-1px);
  }
}

@keyframes source-pulse {
  0% {
    box-shadow: 0 0 0 0 rgba(var(--pulse-rgb, 30, 58, 95), 0);
    transform: translateY(0);
  }
  38% {
    border-color: rgba(var(--pulse-rgb, 30, 58, 95), 0.48);
    box-shadow:
      0 0 0 5px rgba(var(--pulse-rgb, 30, 58, 95), 0.1),
      0 14px 30px -20px rgba(var(--pulse-rgb, 30, 58, 95), 0.5);
    transform: translateY(-3px);
  }
  100% {
    box-shadow: 0 0 0 0 rgba(var(--pulse-rgb, 30, 58, 95), 0);
    transform: translateY(0);
  }
}

@keyframes scan-sweep {
  from {
    transform: translateX(-130%) skewX(-8deg);
  }
  to {
    transform: translateX(310%) skewX(-8deg);
  }
}

@keyframes strike-grow {
  from {
    transform: scaleX(0);
  }
  to {
    transform: scaleX(1);
  }
}

@keyframes stamp-in {
  from {
    opacity: 0;
    transform: rotate(-10deg) scale(1.4);
  }
  to {
    opacity: 1;
    transform: rotate(-8deg) scale(1);
  }
}

@keyframes domain-sweep {
  from {
    transform: translateX(-120%);
  }
  to {
    transform: translateX(120%);
  }
}

@keyframes dot-pulse {
  from {
    box-shadow: 0 0 0 2px rgba(15, 118, 110, 0.12);
  }
  to {
    box-shadow: 0 0 0 5px rgba(15, 118, 110, 0.18);
  }
}

@keyframes waiting-pulse {
  0%,
  100% {
    opacity: 0.62;
  }
  50% {
    opacity: 1;
  }
}

@keyframes caret-blink {
  0%,
  45% {
    opacity: 1;
  }
  50%,
  100% {
    opacity: 0;
  }
}

@keyframes beam-draw {
  to {
    stroke-dashoffset: 0;
  }
}

@keyframes beam-flow {
  to {
    stroke-dashoffset: -24;
  }
}

@media (max-width: 980px) {
  .demo-body {
    grid-template-columns: minmax(0, 1fr);
  }

  .source-pane {
    border-top: 1px solid var(--line);
    border-left: 0;
  }

  .trace-overlay {
    display: none;
  }

  .demo-step {
    gap: 8px;
  }

  .demo-steps::before {
    right: 14%;
    left: 14%;
  }
}

@media (max-width: 760px) {
  .demo-tabs {
    padding: 10px 12px;
  }

  .demo-tab {
    padding: 7px 13px;
    font-size: 12.5px;
  }

  .demo-progress {
    padding: 16px;
  }

  .demo-steps {
    grid-template-columns: minmax(0, 1fr);
    gap: 12px;
  }

  .demo-steps::before {
    display: none;
  }

  .step-copy {
    padding-top: 4px;
  }

  .step-detail {
    font-size: 11px;
  }

  .answer-pane {
    padding: 20px 16px;
  }

  .answer-text {
    font-size: 14px;
    line-height: 1.95;
  }

  .task-action-bar {
    flex-wrap: wrap;
  }

  .answer-footer {
    flex-wrap: wrap;
    gap: 10px;
  }

  .source-pane {
    padding: 18px 16px 20px;
  }

  .web-scanner-head {
    flex-wrap: wrap;
  }

  .web-scanner-note {
    text-align: left;
  }
}

@media (max-width: 480px) {
  .demo-tab {
    gap: 5px;
    padding: 7px 9px;
    font-size: 12px;
  }

  .tab-index {
    font-size: 10px;
  }

  .task-action-bar {
    flex-direction: column;
    align-items: stretch;
  }

  .task-action-btn {
    justify-content: center;
  }

  .task-preview-head {
    flex-wrap: wrap;
  }

  .task-preview-list li {
    align-items: flex-start;
  }

  .task-step-due {
    padding-top: 1px;
  }

  .source-clause {
    margin-left: 0;
  }

  .web-domain-list {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (prefers-reduced-motion: reduce) {
  .step-dot,
  .cite-mark,
  .source-card,
  .web-domain,
  .web-domain-dot,
  .task-action-btn,
  .task-reveal-enter-active,
  .task-reveal-leave-active,
  .excluded-collapse-leave-active,
  .excluded-summary-enter-active,
  .demo-tab {
    transition: none !important;
  }

  .answer-waiting,
  .typing-caret,
  .answer-verified,
  .step-detail,
  .task-action-bar,
  .excluded-stack-inner,
  .source-card.is-entering,
  .source-card.is-fresh,
  .source-card.is-pulsing,
  .excluded-card,
  .excluded-strike::after,
  .excluded-stamp,
  .web-domain::after,
  .web-domain.is-scanning .web-domain-dot,
  .source-list.is-adjudicating::after {
    animation: none !important;
  }

  .web-domain::after {
    display: none;
  }

  .beam-path {
    stroke-dashoffset: 0;
    animation: none !important;
  }

  .beam-flow {
    animation: none !important;
  }
}
</style>
