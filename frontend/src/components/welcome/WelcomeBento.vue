<script setup lang="ts">
import type { ComponentPublicInstance } from 'vue'
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'

import { OFFICIAL_DOMAINS } from './demoData'
import { prefersReducedMotion } from '@/utils/motion'

interface ProcessStep {
  id: string
  label: string
  done: boolean
}

type CalendarTab = 'semester' | 'all' | 'archive'

const versionActive = ref(false)

const comparePosition = ref(52)
const compareStyle = computed(() => ({
  '--compare-pos': `${comparePosition.value}%`,
  '--compare-ratio': `${comparePosition.value / 100}`,
}))
const compareStateLabel = computed(() => {
  if (comparePosition.value < 34) {
    return '以旧版为参照'
  }
  if (comparePosition.value > 66) {
    return '以修订版为准'
  }
  return '逐条比对差异'
})

const processSteps = reactive<ProcessStep[]>([
  { id: 'qualify', label: '核对转专业申请资格', done: true },
  { id: 'transcript', label: '准备成绩单与申请表', done: true },
  { id: 'college', label: '提交接收学院审核', done: false },
  { id: 'confirm', label: '确认录取结果并办理转入', done: false },
])
const processDoneCount = computed(() => processSteps.filter((step) => step.done).length)
const processAllDone = computed(() => processDoneCount.value === processSteps.length)
const processProgress = computed(() =>
  Math.round((processDoneCount.value / processSteps.length) * 100),
)
const showTaskToast = ref(false)
let toastTimer: number | undefined

function toggleStep(step: ProcessStep): void {
  step.done = !step.done
  if (processAllDone.value) {
    if (toastTimer !== undefined) {
      window.clearTimeout(toastTimer)
    }
    showTaskToast.value = true
    toastTimer = window.setTimeout(() => {
      showTaskToast.value = false
      toastTimer = undefined
    }, 2400)
  } else {
    if (toastTimer !== undefined) {
      window.clearTimeout(toastTimer)
      toastTimer = undefined
    }
    showTaskToast.value = false
  }
}

const calendarTab = ref<CalendarTab>('semester')
const calendarTabs: Array<{ key: CalendarTab; label: string }> = [
  { key: 'semester', label: '当前学年' },
  { key: 'all', label: '全部' },
  { key: 'archive', label: '往期归档' },
]
const calendarCells = Array.from({ length: 28 }, (_, index) => ({
  exam: index >= 16 && index <= 21,
  past: index >= 3 && index <= 6,
  muted: index < 2,
}))
const calendarNote = computed(() => {
  if (calendarTab.value === 'archive') {
    return '往期归档 · 上学年校历'
  }
  if (calendarTab.value === 'all') {
    return '当前学年与往期通知'
  }
  return '期末考试周 · 第 18—19 周'
})
const calendarMonthLabel = computed(() =>
  calendarTab.value === 'archive' ? '往期归档' : '12 月',
)

const visibleCards = ref<boolean[]>([false, false, false, false, false])
const cardElements: HTMLElement[] = []
let revealObserver: IntersectionObserver | null = null

function setCardEl(index: number, el: Element | ComponentPublicInstance | null): void {
  if (el instanceof HTMLElement) {
    cardElements[index] = el
  }
}

function markVisible(index: number): void {
  if (index < 0 || index >= visibleCards.value.length || visibleCards.value[index]) {
    return
  }
  const next = [...visibleCards.value]
  next[index] = true
  visibleCards.value = next
}

onMounted(() => {
  if (prefersReducedMotion() || typeof IntersectionObserver === 'undefined') {
    visibleCards.value = visibleCards.value.map(() => true)
    return
  }
  revealObserver = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) {
          continue
        }
        const raw = (entry.target as HTMLElement).dataset.cardIndex
        markVisible(raw === undefined ? -1 : Number(raw))
        revealObserver?.unobserve(entry.target)
      }
    },
    { threshold: 0.16, rootMargin: '0px 0px -36px 0px' },
  )
  cardElements.forEach((el) => {
    if (el) {
      revealObserver?.observe(el)
    }
  })
})

onBeforeUnmount(() => {
  revealObserver?.disconnect()
  revealObserver = null
  if (toastTimer !== undefined) {
    window.clearTimeout(toastTimer)
    toastTimer = undefined
  }
})
</script>

<template>
  <div class="feature-grid">
    <article
      :ref="(el) => setCardEl(0, el)"
      :data-card-index="0"
      class="feature-card"
      :class="{ 'is-visible': visibleCards[0] }"
    >
      <div
        class="feature-visual version-visual"
        :class="{ 'is-adjudicated': versionActive }"
        role="button"
        tabindex="0"
        :aria-pressed="versionActive"
        aria-label="演示版本裁决：旧版已废止，现行有效版本被引用"
        @click="versionActive = !versionActive"
        @keydown.enter.prevent="versionActive = !versionActive"
        @keydown.space.prevent="versionActive = !versionActive"
      >
        <span class="feature-index" aria-hidden="true">01</span>
        <div class="version-stage">
          <div class="version-doc version-old">
            <span class="doc-name">勤工助学管理办法（2020 版）</span>
            <span class="version-stamp">已废止</span>
          </div>
          <div class="version-doc version-new">
            <span class="version-head">
              <span class="mini-tag is-active">现行有效</span>
              <span class="mini-cite">[1]</span>
            </span>
            <span class="doc-name-current">勤工助学管理办法（2024 修订）</span>
            <span class="doc-clause">第二章 · 岗位申请</span>
          </div>
        </div>
      </div>
      <div class="feature-copy">
        <h3>版本感知问答</h3>
        <p>回答只引用现行有效条款，已废止的旧版自动排除，不再混用。</p>
      </div>
    </article>

    <article
      :ref="(el) => setCardEl(1, el)"
      :data-card-index="1"
      class="feature-card reveal-delay-1"
      :class="{ 'is-visible': visibleCards[1] }"
    >
      <div class="feature-visual compare-visual">
        <span class="feature-index" aria-hidden="true">02</span>
        <div class="compare-box">
          <div class="compare-head">
            <span class="compare-side" :class="{ 'is-on': comparePosition < 50 }">
              2021 旧版
            </span>
            <span class="compare-state">{{ compareStateLabel }}</span>
            <span
              class="compare-side is-right"
              :class="{ 'is-on': comparePosition >= 50 }"
            >
              2024 修订
            </span>
          </div>
          <div class="compare-cols" :style="compareStyle">
            <div class="compare-col is-old">
              <span class="compare-row is-removed">每学年申请一次</span>
              <span class="compare-row is-removed">第一学年无补考记录</span>
              <span class="compare-row">需无违纪处分</span>
            </div>
            <div class="compare-col is-current">
              <span class="compare-row is-added">每学期申请一次</span>
              <span class="compare-row is-added">绩点不低于 2.5</span>
              <span class="compare-row">需无违纪处分</span>
            </div>
            <span class="compare-scan" aria-hidden="true"></span>
          </div>
          <input
            v-model.number="comparePosition"
            class="compare-slider"
            type="range"
            min="0"
            max="100"
            step="1"
            aria-label="拖动滑块对照新旧条款差异"
          />
        </div>
      </div>
      <div class="feature-copy">
        <h3>政策库与版本对比</h3>
        <p>按发布与修订时间并排对照，改了什么、何时生效一眼看清。</p>
      </div>
    </article>

    <article
      :ref="(el) => setCardEl(2, el)"
      :data-card-index="2"
      class="feature-card is-wide reveal-delay-2"
      :class="{ 'is-visible': visibleCards[2] }"
    >
      <div class="feature-visual process-visual">
        <span class="feature-index" aria-hidden="true">03</span>
        <div class="process-box">
          <div class="process-head">
            <div class="process-meta">
              <span class="process-title">办事清单 · 办理进度</span>
              <span class="process-count">{{ processDoneCount }}/{{ processSteps.length }} 步</span>
            </div>
            <Transition name="toast-pop" mode="out-in">
              <span v-if="showTaskToast" key="toast" class="task-toast" role="status">
                已加入我的事项
              </span>
              <span v-else-if="processAllDone" key="done" class="process-status is-done">
                已加入我的事项
              </span>
              <span v-else key="hint" class="process-status">点击勾选步骤</span>
            </Transition>
          </div>
          <div
            class="process-bar"
            role="progressbar"
            :aria-valuenow="processProgress"
            aria-valuemin="0"
            aria-valuemax="100"
          >
            <span :style="{ width: `${processProgress}%` }"></span>
          </div>
          <ul class="check-visual">
            <li v-for="step in processSteps" :key="step.id">
              <button
                type="button"
                class="check-step"
                :class="{ 'is-done': step.done }"
                :aria-pressed="step.done"
                @click="toggleStep(step)"
              >
                <span class="check-box" aria-hidden="true">
                  <svg
                    v-if="step.done"
                    width="9"
                    height="9"
                    viewBox="0 0 10 10"
                  >
                    <path
                      d="M2 5.2 4 7.2 8 2.8"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="1.6"
                      stroke-linecap="round"
                      stroke-linejoin="round"
                    />
                  </svg>
                </span>
                <span>{{ step.label }}</span>
              </button>
            </li>
          </ul>
        </div>
      </div>
      <div class="feature-copy">
        <h3>办事清单 → 我的事项</h3>
        <p>把办事清单拆成可勾选步骤，一键导入「我的事项」，材料和截止节点一个不漏。</p>
      </div>
    </article>

    <article
      :ref="(el) => setCardEl(3, el)"
      :data-card-index="3"
      class="feature-card reveal-delay-3"
      :class="{ 'is-visible': visibleCards[3] }"
    >
      <div class="feature-visual calendar-visual">
        <span class="feature-index" aria-hidden="true">04</span>
        <div class="calendar-card">
          <div class="calendar-tabs" aria-label="通知范围">
            <button
              v-for="tab in calendarTabs"
              :key="tab.key"
              type="button"
              class="cal-tab"
              :class="{ 'is-active': calendarTab === tab.key }"
              :aria-pressed="calendarTab === tab.key"
              @click="calendarTab = tab.key"
            >
              {{ tab.label }}
            </button>
          </div>
          <div class="calendar-head">
            <span class="cal-month">{{ calendarMonthLabel }}</span>
            <span class="cal-note" :class="{ 'is-archive': calendarTab === 'archive' }">
              {{ calendarNote }}
            </span>
          </div>
          <div class="calendar-grid" :class="`is-${calendarTab}`">
            <span
              v-for="(cell, index) in calendarCells"
              :key="index"
              class="cal-cell"
              :class="{
                'is-exam': cell.exam && calendarTab !== 'archive',
                'is-past':
                  cell.past && (calendarTab === 'archive' || calendarTab === 'all'),
                'is-muted':
                  cell.muted || (calendarTab === 'semester' && cell.past),
              }"
            ></span>
          </div>
          <div class="cal-legend" aria-hidden="true">
            <span><i class="legend-dot is-exam"></i>考试周</span>
            <span><i class="legend-dot is-past"></i>往期通知</span>
          </div>
        </div>
      </div>
      <div class="feature-copy">
        <h3>教务通知与校历同步</h3>
        <p>通知与校历持续同步，考试周和关键节点不再错过。</p>
      </div>
    </article>

    <article
      :ref="(el) => setCardEl(4, el)"
      :data-card-index="4"
      class="feature-card reveal-delay-4"
      :class="{ 'is-visible': visibleCards[4] }"
    >
      <div class="feature-visual web-visual">
        <span class="feature-index" aria-hidden="true">05</span>
        <div class="web-shield">
          <div class="web-shield-head">
            <span class="web-shield-badge">官网实时检索</span>
            <span class="web-shield-note">仅校内官方域名</span>
          </div>
          <ul class="web-nodes">
            <li
              v-for="(domain, index) in OFFICIAL_DOMAINS"
              :key="domain"
              class="web-node"
              :class="{ 'is-hit': index === 1 }"
            >
              <span class="web-node-dot" aria-hidden="true"></span>
              <span class="web-node-name">{{ domain }}</span>
              <span v-if="index === 1" class="web-node-flag">命中</span>
            </li>
          </ul>
          <p class="web-shield-foot">
            <span class="web-shield-check" aria-hidden="true">✓</span>
            只信校内官网，不混入外部杂讯
          </p>
        </div>
      </div>
      <div class="feature-copy">
        <h3>官网白名单实时检索</h3>
        <p>政策库未收录的最新动态，只在 4 个校内官方域名内实时检索，不混入外部杂讯。</p>
      </div>
    </article>
  </div>
</template>

<style scoped>
.feature-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: clamp(14px, 2vw, 20px);
}

.feature-card {
  --reveal-delay: 0ms;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
  opacity: 0;
  transform: translateY(18px);
  transition:
    opacity 0.58s var(--ease) var(--reveal-delay),
    transform 0.58s var(--ease) var(--reveal-delay),
    border-color 0.3s var(--ease),
    box-shadow 0.3s var(--ease);
}

.feature-card.reveal-delay-1 {
  --reveal-delay: 70ms;
}

.feature-card.reveal-delay-2 {
  --reveal-delay: 120ms;
}

.feature-card.reveal-delay-3 {
  --reveal-delay: 90ms;
}

.feature-card.reveal-delay-4 {
  --reveal-delay: 150ms;
}

.feature-card.is-visible {
  opacity: 1;
  transform: none;
}

.feature-card.is-visible:hover {
  border-color: rgba(30, 58, 95, 0.16);
  box-shadow: var(--shadow-float);
  transform: translateY(-3px);
  transition:
    border-color 0.3s var(--ease),
    box-shadow 0.3s var(--ease),
    transform 0.3s var(--ease);
}

.feature-visual {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 10px;
  min-height: 186px;
  padding: 26px clamp(20px, 3vw, 32px);
  overflow: hidden;
  background: linear-gradient(150deg, #fbfaf6, #f3f1ea);
  border-bottom: 1px solid var(--line);
}

.feature-visual::before {
  position: absolute;
  inset: 0;
  pointer-events: none;
  content: '';
  background-image: radial-gradient(rgba(30, 58, 95, 0.08) 0.6px, transparent 0.75px);
  background-size: 17px 17px;
  opacity: 0.35;
  mask-image: radial-gradient(ellipse 80% 90% at 50% 50%, #000 10%, transparent 80%);
}

.feature-index {
  position: absolute;
  top: 14px;
  right: 17px;
  z-index: 1;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 10.5px;
  letter-spacing: 0.08em;
}

.feature-copy {
  padding: 20px clamp(20px, 3vw, 26px) 24px;
}

.feature-copy h3 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 19px;
  font-weight: 600;
  letter-spacing: 0.01em;
}

.feature-copy p {
  margin: 7px 0 0;
  color: var(--ink-faint);
  font-size: 13px;
  line-height: 1.85;
}

/* ---------- 01 版本感知问答 ---------- */
.version-visual {
  align-items: center;
  cursor: pointer;
}

.version-stage {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 100%;
  max-width: 340px;
}

.version-doc {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 9px 12px;
  border: 1px solid var(--line);
  border-radius: 10px;
  transition:
    opacity 0.34s var(--ease),
    transform 0.34s var(--ease),
    border-color 0.34s var(--ease),
    box-shadow 0.34s var(--ease),
    background-color 0.34s var(--ease);
}

.version-old {
  align-self: flex-start;
  width: 88%;
  padding-right: 62px;
  background: #f6f4ee;
  border-style: dashed;
}

.version-new {
  align-self: flex-end;
  width: 94%;
  background: var(--surface);
  box-shadow: 0 4px 14px -12px rgba(30, 58, 95, 0.4);
}

.version-old .doc-name {
  position: relative;
  align-self: flex-start;
  max-width: 100%;
  overflow: hidden;
  color: var(--ink-muted);
  font-size: 11.5px;
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.version-old .doc-name::after {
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
  transition: transform 0.34s var(--ease);
}

.version-stamp {
  position: absolute;
  top: 50%;
  right: 8px;
  padding: 0 6px;
  color: #fff;
  background: var(--cinnabar);
  border-radius: 4px;
  font-family: var(--font-serif);
  font-size: 10px;
  line-height: 1.65;
  letter-spacing: 0.08em;
  opacity: 0.65;
  transform: translateY(-50%) rotate(-8deg) scale(0.96);
  transition:
    opacity 0.26s var(--ease) 0.1s,
    transform 0.3s var(--ease) 0.1s,
    box-shadow 0.3s var(--ease) 0.1s;
}

.version-head {
  display: flex;
  gap: 6px;
  align-items: center;
  justify-content: space-between;
}

.mini-tag {
  flex: 0 0 auto;
  padding: 0 7px;
  border-radius: 999px;
  font-size: 10px;
  line-height: 1.65;
  white-space: nowrap;
}

.mini-tag.is-active {
  color: var(--moss);
  background: var(--success-faint);
  border: 1px solid rgba(47, 125, 91, 0.15);
}

.mini-cite {
  padding: 0 5px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.14);
  border-radius: 4px;
  font-family: var(--font-mono);
  font-size: 9.5px;
  font-weight: 600;
  line-height: 1.6;
}

.doc-name-current {
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 12px;
  font-weight: 600;
  line-height: 1.5;
}

.doc-clause {
  color: var(--ink-muted);
  font-size: 10px;
  line-height: 1.5;
}

.version-visual:hover .version-old,
.version-visual.is-adjudicated .version-old {
  opacity: 0.5;
  transform: translateY(6px) scale(0.97);
}

.version-visual:hover .version-old .doc-name::after,
.version-visual.is-adjudicated .version-old .doc-name::after {
  transform: scaleX(1);
}

.version-visual:hover .version-stamp,
.version-visual.is-adjudicated .version-stamp {
  opacity: 1;
  box-shadow: 0 4px 10px -6px rgba(178, 58, 43, 0.55);
  transform: translateY(-50%) rotate(-8deg) scale(1.06);
}

.version-visual:hover .version-new,
.version-visual.is-adjudicated .version-new {
  border-color: rgba(30, 58, 95, 0.34);
  background: #fff;
  box-shadow:
    0 0 0 3px rgba(30, 58, 95, 0.06),
    0 14px 26px -20px rgba(30, 58, 95, 0.55);
  transform: translateY(-4px);
}

/* ---------- 02 政策库与版本对比 ---------- */
.compare-visual {
  align-items: center;
}

.compare-box {
  position: relative;
  z-index: 1;
  width: 100%;
  max-width: 340px;
}

.compare-head {
  display: flex;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.compare-side {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 10px;
  white-space: nowrap;
  transition: color 0.25s var(--ease);
}

.compare-side.is-on {
  color: var(--indigo);
  font-weight: 600;
}

.compare-state {
  padding: 1px 8px;
  color: var(--ink-faint);
  background: rgba(255, 255, 255, 0.7);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 10px;
  white-space: nowrap;
}

.compare-cols {
  position: relative;
  display: flex;
  gap: 10px;
  padding: 2px;
  margin: -2px;
  overflow: hidden;
}

.compare-col {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
  padding: 10px 9px;
  background: rgba(255, 255, 255, 0.72);
  border: 1px solid var(--line);
  border-radius: 10px;
  transition:
    opacity 0.25s var(--ease),
    transform 0.25s var(--ease),
    border-color 0.25s var(--ease);
}

.compare-col.is-old {
  opacity: calc(1 - (var(--compare-ratio, 0.5) * 0.5));
  transform: translateY(calc(var(--compare-ratio, 0.5) * 3px));
}

.compare-col.is-current {
  background: var(--surface);
  border-color: rgba(30, 58, 95, 0.18);
  box-shadow: 0 8px 20px -20px rgba(30, 58, 95, 0.5);
  opacity: calc(0.55 + (var(--compare-ratio, 0.5) * 0.45));
  transform: translateY(calc((1 - var(--compare-ratio, 0.5)) * 3px));
}

.compare-row {
  padding: 4px 7px;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border-radius: 5px;
  font-size: 11px;
  line-height: 1.55;
}

.compare-row.is-removed {
  color: #8b5a4f;
  background: var(--cinnabar-faint);
  text-decoration: line-through;
  text-decoration-color: rgba(178, 58, 43, 0.45);
}

.compare-row.is-added {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.compare-scan {
  position: absolute;
  top: 2px;
  bottom: 2px;
  left: var(--compare-pos, 50%);
  width: 1px;
  pointer-events: none;
  background: linear-gradient(
    180deg,
    transparent,
    rgba(30, 58, 95, 0.34) 20%,
    rgba(30, 58, 95, 0.34) 80%,
    transparent
  );
  box-shadow: 0 0 10px rgba(30, 58, 95, 0.22);
  transform: translateX(-50%);
  transition: left 0.08s linear;
}

.compare-slider {
  width: 100%;
  height: 18px;
  margin: 6px 0 0;
  accent-color: var(--indigo);
  cursor: pointer;
}

/* ---------- 03 办事清单 → 我的事项 ---------- */
.feature-card.is-wide {
  display: grid;
  grid-column: 1 / -1;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 0.85fr);
}

.feature-card.is-wide .feature-visual {
  align-items: stretch;
  justify-content: center;
  min-height: 210px;
  padding-top: 40px;
  border-right: 1px solid var(--line);
  border-bottom: 0;
}

.feature-card.is-wide .feature-copy {
  display: flex;
  flex-direction: column;
  justify-content: center;
  padding: 26px clamp(22px, 3vw, 34px);
}

.process-box {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  gap: 10px;
  width: 100%;
  max-width: 440px;
  margin: 0 auto;
}

.process-head {
  display: flex;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
  min-height: 24px;
}

.process-meta {
  display: flex;
  gap: 8px;
  align-items: baseline;
  min-width: 0;
}

.process-title {
  color: var(--ink-soft);
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.02em;
  white-space: nowrap;
}

.process-count {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 10.5px;
  white-space: nowrap;
}

.process-status {
  color: var(--ink-muted);
  font-size: 10.5px;
  white-space: nowrap;
}

.process-status.is-done {
  color: var(--moss);
  font-weight: 600;
}

.task-toast {
  display: inline-flex;
  gap: 4px;
  align-items: center;
  padding: 2px 9px;
  color: var(--moss);
  background: var(--success-faint);
  border: 1px solid rgba(47, 125, 91, 0.18);
  border-radius: 999px;
  font-size: 10.5px;
  font-weight: 600;
  white-space: nowrap;
}

.task-toast::before {
  width: 4px;
  height: 4px;
  content: '';
  background: currentColor;
  border-radius: 50%;
}

.process-bar {
  height: 5px;
  overflow: hidden;
  background: var(--surface-muted);
  border-radius: 999px;
  box-shadow: inset 0 0 0 1px rgba(16, 24, 40, 0.04);
}

.process-bar span {
  display: block;
  height: 100%;
  background: linear-gradient(90deg, var(--indigo) 0%, var(--indigo-bright) 100%);
  border-radius: 999px;
  transition: width 0.45s var(--ease);
}

.check-visual {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 0;
  margin: 0;
  list-style: none;
}

.check-step {
  display: flex;
  gap: 9px;
  align-items: center;
  width: 100%;
  padding: 8px 11px;
  color: var(--ink-faint);
  background: rgba(255, 255, 255, 0.78);
  border: 1px solid var(--line);
  border-radius: 9px;
  font-size: 12px;
  line-height: 1.5;
  text-align: left;
  cursor: pointer;
  transition:
    color 0.2s var(--ease),
    background-color 0.2s var(--ease),
    border-color 0.2s var(--ease),
    transform 0.2s var(--ease),
    box-shadow 0.2s var(--ease);
}

.check-step:hover {
  color: var(--ink-soft);
  background: var(--surface);
  border-color: rgba(30, 58, 95, 0.18);
  box-shadow: 0 4px 12px -10px rgba(30, 58, 95, 0.4);
  transform: translateX(2px);
}

.check-step.is-done {
  color: var(--ink-soft);
  background: var(--surface);
  border-color: rgba(30, 58, 95, 0.14);
}

.check-box {
  display: grid;
  flex: 0 0 16px;
  width: 16px;
  height: 16px;
  color: transparent;
  background: #fff;
  border: 1px solid var(--line-strong);
  border-radius: 4px;
  place-items: center;
  transition:
    color 0.2s var(--ease),
    background-color 0.2s var(--ease),
    border-color 0.2s var(--ease);
}

.check-step.is-done .check-box {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
}

.toast-pop-enter-active,
.toast-pop-leave-active {
  transition:
    opacity 0.24s var(--ease),
    transform 0.24s var(--ease);
}

.toast-pop-enter-from,
.toast-pop-leave-to {
  opacity: 0;
  transform: translateY(3px) scale(0.94);
}

/* ---------- 04 教务通知与校历 ---------- */
.calendar-visual {
  align-items: center;
}

.calendar-card {
  position: relative;
  z-index: 1;
  width: 100%;
  max-width: 300px;
  padding: 13px 14px 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 12px;
  box-shadow: 0 8px 22px -24px rgba(30, 58, 95, 0.55);
}

.calendar-tabs {
  display: flex;
  gap: 2px;
  padding: 2px;
  margin-bottom: 9px;
  background: var(--surface-muted);
  border-radius: 999px;
}

.cal-tab {
  flex: 1;
  padding: 4px 0;
  color: var(--ink-muted);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 10px;
  line-height: 1.5;
  white-space: nowrap;
  cursor: pointer;
  transition:
    color 0.2s var(--ease),
    background-color 0.2s var(--ease),
    box-shadow 0.2s var(--ease);
}

.cal-tab:hover {
  color: var(--ink-soft);
}

.cal-tab.is-active {
  color: var(--ink);
  background: var(--surface);
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
  font-weight: 600;
}

.calendar-head {
  display: flex;
  gap: 8px;
  align-items: baseline;
  justify-content: space-between;
  margin-bottom: 8px;
}

.cal-month {
  color: var(--ink);
  font-family: var(--font-mono);
  font-size: 10.5px;
  font-weight: 600;
  white-space: nowrap;
}

.cal-note {
  color: var(--cinnabar);
  font-size: 9.5px;
  line-height: 1.5;
  text-align: right;
}

.cal-note.is-archive {
  color: var(--gold);
}

.calendar-grid {
  display: grid;
  grid-template-columns: repeat(7, 1fr);
  gap: 4px;
}

.cal-cell {
  height: 12px;
  background: var(--surface-muted);
  border: 1px solid rgba(16, 24, 40, 0.04);
  border-radius: 3px;
  transition:
    background-color 0.3s var(--ease),
    border-color 0.3s var(--ease),
    opacity 0.3s var(--ease);
}

.cal-cell.is-muted {
  opacity: 0.35;
}

.cal-cell.is-exam {
  background: var(--indigo);
  border-color: var(--indigo);
  opacity: 0.84;
  animation: cal-breathe 2.6s ease-in-out infinite;
}

.calendar-grid.is-all .cal-cell.is-exam:nth-child(2n) {
  animation-delay: 0.5s;
}

.cal-cell.is-past {
  background: #e7cda5;
  border-color: rgba(154, 106, 58, 0.36);
}

.cal-legend {
  display: flex;
  gap: 10px;
  margin-top: 8px;
  color: var(--ink-muted);
  font-size: 9.5px;
}

.legend-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  margin-right: 4px;
  vertical-align: -1px;
  border-radius: 2px;
}

.legend-dot.is-exam {
  background: var(--indigo);
}

.legend-dot.is-past {
  background: #d8b98a;
}

/* ---------- 05 官网白名单实时检索 ---------- */
.web-visual {
  align-items: center;
}

.web-shield {
  position: relative;
  z-index: 1;
  width: 100%;
  max-width: 340px;
  padding: 12px;
  background: linear-gradient(155deg, #f4f9f7, #eef4f1);
  border: 1px solid rgba(15, 118, 110, 0.16);
  border-radius: 12px;
  box-shadow: 0 8px 22px -24px rgba(15, 118, 110, 0.45);
}

.web-shield-head {
  display: flex;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.web-shield-badge {
  padding: 1px 7px;
  color: #0f766e;
  background: #e6f4f1;
  border: 1px solid rgba(15, 118, 110, 0.16);
  border-radius: 999px;
  font-size: 10px;
  font-weight: 600;
  white-space: nowrap;
}

.web-shield-note {
  color: var(--ink-muted);
  font-size: 10px;
  white-space: nowrap;
}

.web-nodes {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
  padding: 0;
  margin: 0;
  list-style: none;
}

.web-node {
  position: relative;
  display: flex;
  gap: 6px;
  align-items: center;
  min-width: 0;
  padding: 5px 7px;
  overflow: hidden;
  color: var(--ink-muted);
  background: rgba(255, 255, 255, 0.72);
  border: 1px solid rgba(15, 118, 110, 0.1);
  border-radius: 7px;
  font-family: var(--font-mono);
  font-size: 9.5px;
  line-height: 1.4;
}

.web-node::after {
  position: absolute;
  inset: 0;
  z-index: 2;
  pointer-events: none;
  content: '';
  background: linear-gradient(
    100deg,
    transparent 30%,
    rgba(15, 118, 110, 0.14) 50%,
    transparent 70%
  );
  transform: translateX(-130%);
  animation: node-sweep 3.4s var(--ease) infinite;
}

.web-node-dot {
  flex: 0 0 5px;
  width: 5px;
  height: 5px;
  background: rgba(15, 118, 110, 0.24);
  border-radius: 50%;
  animation: node-dot 3.4s ease-in-out infinite;
}

.web-node:nth-child(1)::after,
.web-node:nth-child(1) .web-node-dot {
  animation-delay: 0s;
}

.web-node:nth-child(2)::after,
.web-node:nth-child(2) .web-node-dot {
  animation-delay: 0.5s;
}

.web-node:nth-child(3)::after,
.web-node:nth-child(3) .web-node-dot {
  animation-delay: 1s;
}

.web-node:nth-child(4)::after,
.web-node:nth-child(4) .web-node-dot {
  animation-delay: 1.5s;
}

.web-node-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.web-node.is-hit {
  color: #0f766e;
  background: #e6f4f1;
  border-color: rgba(15, 118, 110, 0.32);
  font-weight: 600;
}

.web-node.is-hit .web-node-dot {
  background: #0f766e;
  border-radius: 50%;
  box-shadow: 0 0 0 3px rgba(15, 118, 110, 0.14);
  animation: none;
}

.web-node-flag {
  flex: 0 0 auto;
  padding: 0 4px;
  margin-left: auto;
  color: #fff;
  background: #0f766e;
  border-radius: 3px;
  font-family: var(--font-sans);
  font-size: 8.5px;
  line-height: 1.5;
}

.web-shield-foot {
  display: flex;
  gap: 5px;
  align-items: center;
  margin: 8px 0 0;
  color: var(--ink-muted);
  font-size: 10px;
  line-height: 1.5;
}

.web-shield-check {
  display: grid;
  flex: 0 0 13px;
  width: 13px;
  height: 13px;
  color: #0f766e;
  background: #e6f4f1;
  border-radius: 50%;
  font-size: 8px;
  place-items: center;
}

@keyframes cal-breathe {
  0%,
  100% {
    opacity: 0.66;
  }
  50% {
    opacity: 1;
  }
}

@keyframes node-sweep {
  0% {
    transform: translateX(-130%);
  }
  10%,
  100% {
    transform: translateX(130%);
  }
}

@keyframes node-dot {
  0%,
  100% {
    background: rgba(15, 118, 110, 0.22);
    box-shadow: 0 0 0 0 rgba(15, 118, 110, 0);
  }
  6%,
  16% {
    background: #0f766e;
    box-shadow: 0 0 0 3px rgba(15, 118, 110, 0.16);
  }
}

@media (max-width: 860px) {
  .feature-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .feature-card.is-wide {
    display: flex;
  }

  .feature-card.is-wide .feature-visual {
    min-height: 196px;
    border-right: 0;
    border-bottom: 1px solid var(--line);
  }
}

@media (max-width: 480px) {
  .feature-visual {
    min-height: 168px;
    padding: 24px 18px;
  }

  .feature-card.is-wide .feature-visual {
    min-height: 188px;
    padding-top: 38px;
  }

  .compare-cols {
    gap: 8px;
  }

  .compare-col {
    padding: 10px 8px;
  }

  .compare-row {
    font-size: 10.5px;
  }

  .process-head {
    flex-wrap: wrap;
  }

  .web-nodes {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (prefers-reduced-motion: reduce) {
  .feature-card {
    opacity: 1 !important;
    transform: none !important;
    transition: none !important;
  }

  .feature-card.is-visible:hover {
    transform: none !important;
  }

  .version-doc,
  .version-old .doc-name::after,
  .version-stamp,
  .compare-col,
  .compare-scan,
  .process-bar span,
  .cal-cell,
  .cal-tab,
  .check-step,
  .check-box,
  .toast-pop-enter-active,
  .toast-pop-leave-active {
    transition: none !important;
  }

  .cal-cell.is-exam,
  .web-node::after,
  .web-node-dot {
    animation: none !important;
  }

  .cal-cell.is-exam {
    opacity: 0.84;
  }

  .web-node::after {
    display: none;
  }
}
</style>
