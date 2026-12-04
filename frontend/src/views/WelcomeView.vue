<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'

import { fetchPublicStats } from '@/api/health'
import type { PublicStats } from '@/api/health'
import BrandMark from '@/components/BrandMark.vue'
import { useAuthStore } from '@/stores/auth'

defineOptions({ name: 'WelcomeView' })

type AnswerPart = { kind: 'text'; text: string } | { kind: 'cite'; id: number }

interface SourceCard {
  id: number
  title: string
  edition: string
  clause: string
  excerpt: string
}

interface DemoCase {
  key: string
  tab: string
  question: string
  identity: string
  excluded: string
  excludedNote: string
  sources: SourceCard[]
  answer: AnswerPart[]
}

interface RenderedPart {
  text?: string
  citeId?: number
}

const demoCases: DemoCase[] = [
  {
    key: 'evaluation',
    tab: '综测与奖学金',
    question: '2023 级本科生综测加分与奖学金评定怎么算？',
    identity: '已识别身份：2023 级本科生',
    excluded: '已自动排除已废止旧版 1 份',
    excludedNote: '2020 版测评办法（已废止）',
    sources: [
      {
        id: 1,
        title: '浙江财经大学本科学生综合素质测评办法',
        edition: '2023 年修订 · 第二章 测评构成',
        clause: '测评构成',
        excerpt:
          '综合测评总分由德育、智育、体育、美育与劳动教育五部分构成，其中学业成绩占 70%，素质拓展加分占 30%。',
      },
      {
        id: 2,
        title: '浙江财经大学本科生奖学金评定办法',
        edition: '2024 年修订 · 第三章 评定比例',
        clause: '评定比例',
        excerpt:
          '一等、二等、三等奖学金分别按专业年级学生数的前 5%、15%、30% 确定推荐范围；同一学年内国家奖学金与校内奖学金不重复发放。',
      },
    ],
    answer: [
      {
        kind: 'text',
        text: '2023 级本科生适用《本科学生综合素质测评办法（2023 年修订）》：综合测评总分由德育、智育、体育、美育与劳动教育五部分构成，学业成绩占 70%，素质拓展加分占 30%。',
      },
      { kind: 'cite', id: 1 },
      {
        kind: 'text',
        text: '奖学金评定以学年综合测评排名为主要依据，一、二、三等奖学金分别面向专业年级前 5%、15%、30% 的学生；同一学年内国家奖学金与校内奖学金不重复发放。',
      },
      { kind: 'cite', id: 2 },
      {
        kind: 'text',
        text: '各项加分的具体认定材料，以学院当年公布的细则为准。',
      },
    ],
  },
  {
    key: 'transfer',
    tab: '转专业条件',
    question: '转专业申请条件在新旧版本里有什么变化？',
    identity: '已识别身份：2023 级本科生',
    excluded: '已自动排除已废止旧版 1 份',
    excludedNote: '2021 版转专业办法（已废止）',
    sources: [
      {
        id: 1,
        title: '浙江财经大学本科生转专业管理办法',
        edition: '2024 年修订 · 第二章 申请条件',
        clause: '申请条件',
        excerpt:
          '已修课程平均学分绩点不低于 2.5，且在校期间无违纪处分记录的本科生，可于每学期规定时间内提出转专业申请。',
      },
      {
        id: 2,
        title: '浙江财经大学本科生转专业管理办法',
        edition: '2024 年修订 · 第三章 工作程序',
        clause: '工作程序',
        excerpt:
          '接收学院可设置专业准入课程要求，并于申请学期前一学期随转专业通知一并公布；考核方式与时间由接收学院确定。',
      },
    ],
    answer: [
      {
        kind: 'text',
        text: '现行《本科生转专业管理办法（2024 年修订）》取消了旧版“第一学年无补考记录”的前置条件，改为要求已修课程平均学分绩点不低于 2.5，且在校期间无违纪处分记录。',
      },
      { kind: 'cite', id: 1 },
      {
        kind: 'text',
        text: '申请窗口也由每学年一次调整为每学期一次；接收学院可设置专业准入课程要求，但须提前一学期随通知公布。',
      },
      { kind: 'cite', id: 2 },
      {
        kind: 'text',
        text: '旧版“仅限大一学年申请”的限制已不再适用。',
      },
    ],
  },
  {
    key: 'calendar',
    tab: '校历与期末',
    question: '本学期校历与期末考试周安排',
    identity: '已识别身份：在校本科生',
    excluded: '已自动排除已废止旧版 1 份',
    excludedNote: '上学期校历（已过期）',
    sources: [
      {
        id: 1,
        title: '浙江财经大学 2026—2027 学年第一学期校历',
        edition: '2026 年 9 月发布 · 教学周次',
        clause: '学期安排',
        excerpt:
          '本学期共 18 个教学周，第 9 周为例行教学检查周，第 10 周安排期中考试。',
      },
      {
        id: 2,
        title: '关于本学期期末考试安排的通知',
        edition: '教务处 · 2026 年 11 月发布',
        clause: '考试安排',
        excerpt:
          '期末考试周安排在第 18—19 周，公共课统考时间以教务处通知为准；考试安排于考前两周在教务系统发布。',
      },
    ],
    answer: [
      {
        kind: 'text',
        text: '按最新校历，本学期共 18 个教学周，第 9 周为例行教学检查周，第 10 周安排期中考试。',
      },
      { kind: 'cite', id: 1 },
      {
        kind: 'text',
        text: '期末考试周安排在第 18—19 周；公共课统考时间以教务处通知为准，考试安排一般于考前两周在教务系统发布。',
      },
      { kind: 'cite', id: 2 },
      {
        kind: 'text',
        text: '节假日调课与临时调整，请以教务处补充通知为准。',
      },
    ],
  },
]

const auth = useAuthStore()
const activeIndex = ref(0)
const currentStep = ref(0)
const visibleChars = ref(0)
const typing = ref(false)
const finished = ref(false)
const activeCite = ref<number | null>(null)
const stats = ref<PublicStats | null>(null)

const activeCase = computed(() => demoCases[activeIndex.value])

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

const activeSteps = computed(() => {
  const current = activeCase.value
  return [
    { title: '理解问题与年级', detail: current.identity },
    {
      title: '检索条款与版本裁决',
      detail: `命中 ${current.sources.length} 条条款 · ${current.excluded}`,
    },
    {
      title: '逐条溯源生成回答',
      detail: `${current.sources.length} 条原文引用 · 可逐条回溯`,
    },
  ]
})

const waitingLabel = computed(() => {
  if (currentStep.value <= 0) {
    return '正在理解问题与年级…'
  }
  if (currentStep.value === 1) {
    return '已命中条款，正在裁决版本…'
  }
  return '正在逐条溯源，组织回答…'
})

const statItems = computed(() => {
  if (!stats.value) {
    return []
  }
  return [
    { label: '现行有效政策', value: stats.value.effective_policies, unit: '份' },
    { label: '政策条款', value: stats.value.total_policy_chunks, unit: '条' },
    { label: '教务通知', value: stats.value.total_notices, unit: '条' },
    { label: '办事清单', value: stats.value.total_processes, unit: '项' },
  ]
})

const heroPrimary = computed(() =>
  auth.isAuthenticated
    ? { to: '/chat', label: '进入工作台' }
    : { to: '/login', label: '登录 / 注册开始提问' },
)

const calendarCells = Array.from({ length: 28 }, (_, index) => ({
  exam: index >= 16 && index <= 21,
  muted: index < 2,
}))

let timers: number[] = []
let typeTimer: number | undefined
let disposed = false

function prefersReducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  )
}

function clearTimers(): void {
  timers.forEach((timer) => window.clearTimeout(timer))
  timers = []
  if (typeTimer !== undefined) {
    window.clearInterval(typeTimer)
    typeTimer = undefined
  }
}

function startTyping(total: number): void {
  if (total <= 0) {
    finished.value = true
    return
  }
  typing.value = true
  typeTimer = window.setInterval(() => {
    // 每帧输出 1–2 个字符，比匀速逐字更接近真实流式节奏。
    visibleChars.value = Math.min(total, visibleChars.value + 1 + Math.floor(Math.random() * 2))
    if (visibleChars.value >= total) {
      if (typeTimer !== undefined) {
        window.clearInterval(typeTimer)
        typeTimer = undefined
      }
      typing.value = false
      finished.value = true
    }
  }, 24)
}

function play(index: number): void {
  clearTimers()
  activeIndex.value = index
  activeCite.value = null
  visibleChars.value = 0
  typing.value = false
  finished.value = false

  const total = demoCases[index].answer.reduce(
    (sum, part) => sum + (part.kind === 'text' ? part.text.length : 0),
    0,
  )

  if (prefersReducedMotion()) {
    currentStep.value = 2
    visibleChars.value = total
    finished.value = true
    return
  }

  currentStep.value = 0
  timers.push(
    window.setTimeout(() => {
      currentStep.value = 1
    }, 1200),
  )
  timers.push(
    window.setTimeout(() => {
      currentStep.value = 2
    }, 2400),
  )
  timers.push(
    window.setTimeout(() => {
      startTyping(total)
    }, 2720),
  )
}

function focusCitation(id: number): void {
  activeCite.value = activeCite.value === id ? null : id
  if (activeCite.value === null || !window.matchMedia('(max-width: 900px)').matches) {
    return
  }
  void nextTick(() => {
    document.getElementById(`demo-source-${id}`)?.scrollIntoView({
      behavior: prefersReducedMotion() ? 'auto' : 'smooth',
      block: 'center',
    })
  })
}

function scrollToDemo(): void {
  document.getElementById('qa-demo')?.scrollIntoView({
    behavior: prefersReducedMotion() ? 'auto' : 'smooth',
    block: 'start',
  })
}

function formatNumber(value: number): string {
  return value.toLocaleString('zh-CN')
}

// 代理或静态服务器异常时可能返回非预期内容，校验后才渲染数字条。
function isPublicStats(value: PublicStats): boolean {
  const fields: Array<keyof PublicStats> = [
    'effective_policies',
    'total_policy_chunks',
    'total_notices',
    'total_processes',
  ]
  return fields.every((field) => typeof value[field] === 'number')
}

async function loadStats(): Promise<void> {
  try {
    const data = await fetchPublicStats()
    if (!disposed) {
      stats.value = isPublicStats(data) ? data : null
    }
  } catch {
    // 统计不可用时整条数字栏隐藏，不影响展示页主体。
    if (!disposed) {
      stats.value = null
    }
  }
}

onMounted(() => {
  void loadStats()
  play(0)
})

onBeforeUnmount(() => {
  disposed = true
  clearTimers()
})
</script>

<template>
  <div class="welcome-page">
    <header class="welcome-nav">
      <RouterLink class="nav-brand" to="/welcome" aria-label="浙财政策首页">
        <BrandMark :size="28" />
        <span class="nav-brand-text">浙财政策</span>
      </RouterLink>

      <div class="nav-actions">
        <template v-if="auth.isAuthenticated">
          <RouterLink class="nav-button is-solid" to="/chat">进入工作台</RouterLink>
        </template>
        <template v-else>
          <RouterLink class="nav-button" to="/login">登录</RouterLink>
          <RouterLink
            class="nav-button is-solid"
            :to="{ name: 'login', query: { mode: 'register' } }"
          >
            注册
          </RouterLink>
        </template>
      </div>
    </header>

    <main>
      <section class="hero">
        <span class="hero-seal" aria-hidden="true">策</span>
        <div class="hero-inner">
          <p class="hero-eyebrow">浙江财经大学 · 政策智能问答</p>
          <h1 class="hero-title">政策有据，<span>一问即达</span></h1>
          <p class="hero-sub">
            把散落在办法、通知与校历里的条款，整理成一条可以逐条核对的回答。
          </p>

          <div class="hero-actions">
            <RouterLink class="cta cta-primary" :to="heroPrimary.to">
              {{ heroPrimary.label }}
            </RouterLink>
            <button class="cta cta-ghost" type="button" @click="scrollToDemo">
              查看问答演示
            </button>
          </div>

          <Transition name="fade">
            <dl v-if="statItems.length" class="stats-bar" aria-label="知识库规模">
              <div v-for="item in statItems" :key="item.label" class="stat-item">
                <dt>{{ item.label }}</dt>
                <dd>
                  <span class="stat-value">{{ formatNumber(item.value) }}</span>
                  <span class="stat-unit">{{ item.unit }}</span>
                </dd>
              </div>
            </dl>
          </Transition>
        </div>
      </section>

      <section id="qa-demo" class="section demo-section">
        <div class="section-heading">
          <p class="section-kicker">问答演示</p>
          <h2>一次提问，如何走到原文</h2>
          <p class="section-desc">
            选择一个问题，看系统如何理解身份、裁决版本，并把每条结论落回公开条款。
          </p>
        </div>

        <div class="demo-frame">
          <div class="demo-tabs" role="tablist" aria-label="示例问题">
            <button
              v-for="(item, index) in demoCases"
              :key="item.key"
              type="button"
              role="tab"
              class="demo-tab"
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

          <div class="demo-body">
            <div class="answer-pane">
              <div class="answer-question">
                <span class="question-badge">问</span>
                <p>{{ activeCase.question }}</p>
              </div>

              <div class="answer-content">
                <p v-if="visibleChars === 0 && !typing && !finished" class="answer-waiting">
                  {{ waitingLabel }}
                </p>
                <p class="answer-text">
                  <template v-for="(part, index) in visibleParts" :key="index">
                    <span v-if="part.text">{{ part.text }}</span>
                    <button
                      v-else-if="part.citeId"
                      type="button"
                      class="cite-mark"
                      :class="{ 'is-active': activeCite === part.citeId }"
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
                  <span>已核对 {{ activeCase.sources.length }} 条原文依据</span>
                </div>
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
                <span v-if="currentStep >= 1" class="source-count">
                  {{ activeCase.sources.length }} 条
                </span>
              </header>

              <div v-if="currentStep < 1" class="source-loading">
                <span class="skeleton-line"></span>
                <span class="skeleton-line"></span>
                <span class="skeleton-line"></span>
                <p>正在检索条款并裁决版本…</p>
              </div>

              <div v-else class="source-list">
                <article
                  v-for="source in activeCase.sources"
                  :id="`demo-source-${source.id}`"
                  :key="source.id"
                  class="source-card"
                  :class="{ 'is-active': activeCite === source.id }"
                  tabindex="0"
                  @click="focusCitation(source.id)"
                  @keydown.enter.prevent="focusCitation(source.id)"
                  @keydown.space.prevent="focusCitation(source.id)"
                >
                  <header>
                    <span class="source-index">[{{ source.id }}]</span>
                    <span class="source-tag">现行有效</span>
                    <span class="source-clause">{{ source.clause }}</span>
                  </header>
                  <h3>{{ source.title }}</h3>
                  <p class="source-edition">{{ source.edition }}</p>
                  <blockquote>{{ source.excerpt }}</blockquote>
                </article>

                <p class="source-excluded">
                  <span class="excluded-mark">版本裁决</span>
                  {{ activeCase.excluded }}：{{ activeCase.excludedNote }}
                </p>
              </div>
            </aside>
          </div>
        </div>
        <p class="demo-note">演示示例 · 实际条款请登录后检索</p>
      </section>

      <section class="section features-section">
        <div class="section-heading">
          <p class="section-kicker">能力速览</p>
          <h2>四个场景，一套可核对的答案</h2>
          <p class="section-desc">
            从版本裁决到办事材料，所有结论都能回到公开原文。
          </p>
        </div>

        <div class="feature-grid">
          <article class="feature-card">
            <div class="feature-visual version-visual" aria-hidden="true">
              <span class="feature-index">01</span>
              <div class="mini-answer">
                <span class="mini-tag is-active">现行有效</span>
                <p>以 2024 修订版为准</p>
              </div>
              <div class="mini-doc">
                <span class="doc-name">勤工助学管理办法（2020 版）</span>
                <span class="mini-tag is-repealed">已废止</span>
              </div>
            </div>
            <div class="feature-copy">
              <h3>版本感知问答</h3>
              <p>回答只引用现行有效条款，已废止的旧版自动排除，不再混用。</p>
            </div>
          </article>

          <article class="feature-card">
            <div class="feature-visual compare-visual" aria-hidden="true">
              <span class="feature-index">02</span>
              <div class="compare-col">
                <span class="compare-label">2021 旧版</span>
                <span class="compare-row is-removed">每学年申请一次</span>
                <span class="compare-row">需无补考记录</span>
              </div>
              <div class="compare-col is-current">
                <span class="compare-label">2024 修订</span>
                <span class="compare-row is-added">每学期申请一次</span>
                <span class="compare-row">绩点不低于 2.5</span>
              </div>
            </div>
            <div class="feature-copy">
              <h3>政策库与版本对比</h3>
              <p>按发布与修订时间并排对照，改了什么、何时生效一眼看清。</p>
            </div>
          </article>

          <article class="feature-card">
            <div class="feature-visual checklist-visual" aria-hidden="true">
              <span class="feature-index">03</span>
              <ul class="check-visual">
                <li class="is-done">
                  <span class="check-box">
                    <svg width="9" height="9" viewBox="0 0 10 10">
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
                  确认转专业申请资格
                </li>
                <li class="is-done">
                  <span class="check-box">
                    <svg width="9" height="9" viewBox="0 0 10 10">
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
                  准备成绩单与申请表
                </li>
                <li>
                  <span class="check-box"></span>
                  提交接收学院审核
                </li>
              </ul>
            </div>
            <div class="feature-copy">
              <h3>办事清单</h3>
              <p>把散落的材料与流程拆成可勾选步骤，照着办即可。</p>
            </div>
          </article>

          <article class="feature-card">
            <div class="feature-visual calendar-visual" aria-hidden="true">
              <span class="feature-index">04</span>
              <div class="calendar-card">
                <div class="calendar-head">
                  <span class="cal-month">12 月</span>
                  <span class="cal-note">期末考试周 · 第 18—19 周</span>
                </div>
                <div class="calendar-grid">
                  <span
                    v-for="(cell, index) in calendarCells"
                    :key="index"
                    class="cal-cell"
                    :class="{ 'is-exam': cell.exam, 'is-muted': cell.muted }"
                  ></span>
                </div>
              </div>
            </div>
            <div class="feature-copy">
              <h3>教务通知与校历同步</h3>
              <p>通知、指南与校历持续同步，考试周和关键节点不再错过。</p>
            </div>
          </article>
        </div>
      </section>
    </main>

    <footer class="welcome-footer">
      <div class="footer-brand">
        <BrandMark :size="22" />
        <span>浙财政策</span>
      </div>
      <p>内容整理自学校公开文件，具体执行以最新发布为准。</p>
    </footer>
  </div>
</template>

<style scoped>
.welcome-page {
  position: relative;
  min-height: 100vh;
  overflow-x: hidden;
}

/* ---------- 顶部导航 ---------- */
.welcome-nav {
  position: sticky;
  top: 0;
  z-index: 40;
  display: flex;
  align-items: center;
  justify-content: space-between;
  height: var(--nav-height);
  padding: 0 clamp(18px, 4vw, 48px);
  background: rgba(245, 244, 239, 0.82);
  border-bottom: 1px solid rgba(16, 24, 40, 0.07);
  box-shadow: inset 0 -1px 0 rgba(255, 255, 255, 0.5);
  backdrop-filter: blur(18px) saturate(1.25);
}

.nav-brand {
  display: inline-flex;
  gap: 10px;
  align-items: center;
  padding: 2px 4px 2px 0;
  border-radius: 10px;
}

.nav-brand-text {
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0.045em;
}

.nav-actions {
  display: flex;
  gap: 8px;
  align-items: center;
}

.nav-button {
  display: inline-flex;
  align-items: center;
  height: 32px;
  padding: 0 16px;
  color: var(--ink-soft);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  transition:
    color var(--dur) var(--ease),
    background-color var(--dur) var(--ease),
    border-color var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.nav-button:hover {
  color: var(--indigo);
  background: rgba(255, 255, 255, 0.6);
  border-color: var(--line);
}

.nav-button.is-solid {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.12);
  font-weight: 600;
}

.nav-button.is-solid:hover {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
  transform: translateY(-1px);
}

/* ---------- 首屏 ---------- */
.hero {
  position: relative;
  display: grid;
  min-height: min(760px, calc(100vh - var(--nav-height)));
  padding: clamp(64px, 10vh, 118px) clamp(20px, 4vw, 48px) clamp(52px, 7vh, 80px);
  overflow: hidden;
  text-align: center;
  place-items: center;
}

.hero::before {
  position: absolute;
  inset: -18% -10% auto;
  height: 760px;
  pointer-events: none;
  content: '';
  background:
    radial-gradient(620px 400px at 50% 44%, rgba(30, 58, 95, 0.085), transparent 70%),
    radial-gradient(460px 320px at 63% 30%, rgba(178, 58, 43, 0.045), transparent 72%);
}

.hero-seal {
  position: absolute;
  right: clamp(-46px, 1vw, 48px);
  bottom: -0.16em;
  color: var(--cinnabar);
  font-family: var(--font-serif);
  font-size: clamp(260px, 36vw, 500px);
  font-weight: 600;
  line-height: 1;
  opacity: 0.035;
  pointer-events: none;
  user-select: none;
}

.hero-inner {
  position: relative;
  z-index: 1;
  width: min(100%, 820px);
}

.hero-eyebrow {
  display: inline-flex;
  gap: 10px;
  align-items: center;
  margin: 0 0 26px;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  letter-spacing: 0.2em;
  animation: rise-in 0.7s var(--ease) both;
}

.hero-eyebrow::before {
  width: 5px;
  height: 5px;
  content: '';
  background: var(--cinnabar);
  transform: rotate(45deg);
}

.hero-title {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: clamp(42px, 6.6vw, 74px);
  font-weight: 600;
  line-height: 1.22;
  letter-spacing: 0.015em;
  animation: rise-in 0.75s var(--ease) 0.06s both;
}

.hero-title span {
  color: var(--indigo);
}

.hero-sub {
  max-width: 560px;
  margin: clamp(20px, 3vh, 28px) auto 0;
  color: var(--ink-faint);
  font-size: clamp(14.5px, 1.5vw, 16px);
  line-height: 1.95;
  animation: rise-in 0.75s var(--ease) 0.12s both;
}

.hero-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  justify-content: center;
  margin-top: 34px;
  animation: rise-in 0.75s var(--ease) 0.18s both;
}

.cta {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 48px;
  padding: 0 27px;
  border: 1px solid transparent;
  border-radius: 999px;
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 0.01em;
  cursor: pointer;
  transition:
    color var(--dur) var(--ease),
    background-color var(--dur) var(--ease),
    border-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.cta-primary {
  color: #fff;
  background: linear-gradient(180deg, #294b75 0%, var(--indigo) 58%, #19324f 100%);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.14),
    0 1px 2px rgba(15, 23, 42, 0.08),
    0 12px 26px -14px rgba(30, 58, 95, 0.55);
}

.cta-primary:hover {
  background: linear-gradient(180deg, #31577f 0%, #25476d 58%, var(--indigo-deep) 100%);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.16),
    0 16px 30px -16px rgba(30, 58, 95, 0.62);
  transform: translateY(-1px);
}

.cta-ghost {
  color: var(--ink-soft);
  background: rgba(255, 255, 255, 0.62);
  border-color: var(--line-strong);
}

.cta-ghost:hover {
  color: var(--indigo);
  background: var(--surface);
  border-color: rgba(30, 58, 95, 0.26);
  transform: translateY(-1px);
}

.stats-bar {
  display: flex;
  gap: clamp(18px, 4.4vw, 46px);
  align-items: stretch;
  justify-content: center;
  width: fit-content;
  max-width: 100%;
  padding: 18px clamp(20px, 3vw, 30px);
  margin: clamp(44px, 7vh, 68px) auto 0;
  background: rgba(255, 255, 255, 0.55);
  border: 1px solid var(--line);
  border-radius: 18px;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.7);
  backdrop-filter: blur(8px);
}

.stat-item {
  min-width: 0;
  text-align: left;
}

.stat-item + .stat-item {
  padding-left: clamp(18px, 4.4vw, 46px);
  border-left: 1px solid var(--line);
}

.stat-item dt {
  color: var(--ink-muted);
  font-size: 11.5px;
  letter-spacing: 0.04em;
  white-space: nowrap;
}

.stat-item dd {
  margin: 4px 0 0;
  color: var(--ink);
  font-family: var(--font-mono);
  font-size: clamp(20px, 2.4vw, 25px);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  line-height: 1.2;
}

.stat-unit {
  margin-left: 3px;
  color: var(--ink-faint);
  font-family: var(--font-sans);
  font-size: 11.5px;
  font-weight: 400;
}

/* ---------- 区块通用 ---------- */
.section {
  width: 100%;
  max-width: 1180px;
  padding: clamp(58px, 9vh, 100px) clamp(18px, 4vw, 40px);
  margin: 0 auto;
}

.demo-section {
  scroll-margin-top: calc(var(--nav-height) + 12px);
}

.section-heading {
  max-width: 620px;
  margin-bottom: clamp(26px, 4vh, 36px);
}

.section-kicker {
  display: flex;
  gap: 10px;
  align-items: center;
  margin: 0 0 12px;
  color: var(--cinnabar);
  font-family: var(--font-mono);
  font-size: 12px;
  letter-spacing: 0.18em;
}

.section-kicker::before {
  width: 22px;
  height: 1px;
  content: '';
  background: currentColor;
  opacity: 0.55;
}

.section-heading h2 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: clamp(26px, 3.2vw, 36px);
  font-weight: 600;
  line-height: 1.35;
  letter-spacing: 0.01em;
}

.section-desc {
  margin: 12px 0 0;
  color: var(--ink-faint);
  font-size: 14px;
  line-height: 1.9;
}

/* ---------- 交互演示 ---------- */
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

.answer-question p {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 14.5px;
  font-weight: 600;
  line-height: 1.7;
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

.source-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.source-card {
  padding: 14px 15px 13px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 13px;
  cursor: pointer;
  animation: source-in 0.45s var(--ease) both;
  transition:
    border-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.source-card:nth-child(2) {
  animation-delay: 0.09s;
}

.source-card:hover {
  border-color: rgba(30, 58, 95, 0.22);
}

.source-card.is-active {
  border-color: rgba(30, 58, 95, 0.4);
  box-shadow:
    0 0 0 3px rgba(30, 58, 95, 0.07),
    0 10px 24px -18px rgba(30, 58, 95, 0.5);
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

.source-card blockquote {
  padding-left: 10px;
  margin: 0;
  color: var(--ink-faint);
  border-left: 2px solid rgba(30, 58, 95, 0.14);
  font-size: 12px;
  line-height: 1.8;
}

.source-excluded {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  margin: 12px 2px 0;
  color: var(--ink-muted);
  font-size: 11px;
  line-height: 1.7;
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

/* ---------- 能力速览 ---------- */
.features-section {
  padding-bottom: clamp(48px, 8vh, 84px);
}

.feature-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: clamp(14px, 2vw, 20px);
}

.feature-card {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-card);
  transition:
    border-color 0.3s var(--ease),
    box-shadow 0.3s var(--ease),
    transform 0.3s var(--ease);
}

.feature-card:hover {
  border-color: rgba(30, 58, 95, 0.16);
  box-shadow: var(--shadow-float);
  transform: translateY(-3px);
}

.feature-visual {
  position: relative;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 10px;
  min-height: 172px;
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

/* 能力卡预览：版本感知 */
.version-visual {
  align-items: flex-start;
}

.mini-answer {
  position: relative;
  z-index: 1;
  display: flex;
  gap: 8px;
  align-items: center;
  align-self: flex-start;
  max-width: 100%;
  padding: 8px 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px 10px 10px 3px;
  box-shadow: 0 4px 14px -12px rgba(30, 58, 95, 0.4);
}

.mini-answer p {
  margin: 0;
  color: var(--ink-soft);
  font-size: 12px;
  line-height: 1.5;
}

.mini-tag {
  flex: 0 0 auto;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 10px;
  line-height: 1.6;
  white-space: nowrap;
}

.mini-tag.is-active {
  color: var(--moss);
  background: var(--success-faint);
  border: 1px solid rgba(47, 125, 91, 0.15);
}

.mini-tag.is-repealed {
  color: var(--ink-muted);
  background: #eef1f4;
  border: 1px solid rgba(16, 24, 40, 0.06);
}

.mini-doc {
  position: relative;
  z-index: 1;
  display: flex;
  gap: 8px;
  align-items: center;
  align-self: flex-end;
  max-width: 100%;
  padding: 8px 12px;
  background: #f6f4ee;
  border: 1px dashed rgba(16, 24, 40, 0.16);
  border-radius: 3px 10px 10px 10px;
}

.doc-name {
  color: var(--ink-muted);
  font-size: 11.5px;
  line-height: 1.5;
  text-decoration: line-through;
  text-decoration-color: rgba(16, 24, 40, 0.28);
}

/* 能力卡预览：版本对比 */
.compare-visual {
  flex-direction: row;
  align-items: stretch;
  gap: 12px;
}

.compare-col {
  position: relative;
  z-index: 1;
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  padding: 12px;
  background: rgba(255, 255, 255, 0.72);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.compare-col.is-current {
  background: var(--surface);
  border-color: rgba(30, 58, 95, 0.2);
  box-shadow: 0 8px 20px -20px rgba(30, 58, 95, 0.6);
}

.compare-label {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 0.02em;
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
  text-decoration-color: rgba(178, 58, 43, 0.38);
}

.compare-row.is-added {
  color: var(--indigo);
  background: var(--indigo-faint);
}

/* 能力卡预览：办事清单 */
.checklist-visual {
  align-items: center;
}

.check-visual {
  position: relative;
  z-index: 1;
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 100%;
  max-width: 290px;
  padding: 0;
  margin: 0;
  list-style: none;
}

.check-visual li {
  display: flex;
  gap: 9px;
  align-items: center;
  padding: 8px 12px;
  color: var(--ink-faint);
  background: rgba(255, 255, 255, 0.78);
  border: 1px solid var(--line);
  border-radius: 9px;
  font-size: 11.5px;
  line-height: 1.5;
}

.check-visual li.is-done {
  color: var(--ink-soft);
  background: var(--surface);
}

.check-box {
  display: grid;
  flex: 0 0 15px;
  width: 15px;
  height: 15px;
  color: transparent;
  border: 1px solid var(--line-strong);
  border-radius: 4px;
  place-items: center;
}

.check-visual li.is-done .check-box {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
}

/* 能力卡预览：校历 */
.calendar-visual {
  align-items: center;
}

.calendar-card {
  position: relative;
  z-index: 1;
  width: 100%;
  max-width: 300px;
  padding: 14px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 12px;
  box-shadow: 0 8px 22px -24px rgba(30, 58, 95, 0.55);
}

.calendar-head {
  display: flex;
  gap: 10px;
  align-items: baseline;
  justify-content: space-between;
  margin-bottom: 9px;
}

.cal-month {
  color: var(--ink);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 600;
}

.cal-note {
  color: var(--cinnabar);
  font-size: 10px;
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
}

.cal-cell.is-muted {
  opacity: 0.35;
}

.cal-cell.is-exam {
  background: var(--indigo);
  border-color: var(--indigo);
  opacity: 0.82;
}

/* ---------- 页脚 ---------- */
.welcome-footer {
  display: flex;
  gap: 16px;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  max-width: 1180px;
  padding: 28px clamp(18px, 4vw, 40px) 40px;
  margin: 0 auto;
  border-top: 1px solid var(--line);
}

.footer-brand {
  display: flex;
  gap: 8px;
  align-items: center;
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.04em;
}

.welcome-footer p {
  margin: 0;
  color: var(--ink-muted);
  font-size: 11.5px;
  text-align: right;
}

/* ---------- 动效 ---------- */
.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.45s var(--ease);
}

.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}

@keyframes rise-in {
  from {
    opacity: 0;
    transform: translateY(14px);
  }
  to {
    opacity: 1;
    transform: none;
  }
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

/* ---------- 响应式 ---------- */
@media (max-width: 980px) {
  .demo-body {
    grid-template-columns: minmax(0, 1fr);
  }

  .source-pane {
    border-top: 1px solid var(--line);
    border-left: 0;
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
  .hero {
    min-height: auto;
    padding-top: 64px;
  }

  .hero-eyebrow {
    margin-bottom: 20px;
    font-size: 11px;
    letter-spacing: 0.14em;
  }

  .hero-sub {
    font-size: 14px;
    line-height: 1.85;
  }

  .hero-actions {
    margin-top: 28px;
  }

  .cta {
    height: 46px;
    padding: 0 22px;
    font-size: 13.5px;
  }

  .stats-bar {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 16px 22px;
    width: min(100%, 430px);
    padding: 18px 22px;
  }

  .stat-item {
    text-align: center;
  }

  .stat-item + .stat-item {
    padding-left: 0;
    border-left: 0;
  }

  .stat-item dd {
    font-size: 21px;
  }

  .section {
    padding-top: 58px;
    padding-bottom: 58px;
  }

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

  .answer-footer {
    flex-wrap: wrap;
    gap: 10px;
  }

  .source-pane {
    padding: 18px 16px 20px;
  }

  .feature-grid {
    grid-template-columns: minmax(0, 1fr);
  }

  .feature-visual {
    min-height: 158px;
  }

  .welcome-footer {
    flex-direction: column;
    gap: 10px;
    align-items: flex-start;
    padding-top: 24px;
  }

  .welcome-footer p {
    text-align: left;
  }
}

@media (max-width: 460px) {
  .nav-brand-text {
    font-size: 14px;
  }

  .nav-button {
    height: 30px;
    padding: 0 12px;
    font-size: 12.5px;
  }

  .hero-title {
    font-size: 38px;
  }

  .hero-actions {
    flex-direction: column;
    align-items: stretch;
    width: 100%;
  }

  .cta {
    width: 100%;
  }

  .stats-bar {
    gap: 14px 12px;
    padding: 16px;
  }

  .demo-tab {
    gap: 5px;
    padding: 7px 9px;
    font-size: 12px;
  }

  .tab-index {
    font-size: 10px;
  }

  .feature-visual {
    padding: 24px 18px;
  }

  .compare-visual {
    gap: 8px;
  }

  .compare-col {
    padding: 10px 8px;
  }

  .compare-row {
    font-size: 10.5px;
  }
}
</style>
