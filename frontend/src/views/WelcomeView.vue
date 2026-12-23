<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'

import { fetchPublicStats } from '@/api/health'
import type { PublicStats } from '@/api/health'
import BrandMark from '@/components/BrandMark.vue'
import WelcomeBento from '@/components/welcome/WelcomeBento.vue'
import WelcomeDemoStage from '@/components/welcome/WelcomeDemoStage.vue'
import { useAuthStore } from '@/stores/auth'
import { prefersReducedMotion } from '@/utils/motion'

defineOptions({ name: 'WelcomeView' })

const auth = useAuthStore()
const stats = ref<PublicStats | null>(null)
const statsRef = ref<HTMLElement | null>(null)
const displayValues = ref<number[]>([0, 0, 0, 0])
const sealShift = ref(0)
const badgeShift = ref(0)

let statsObserver: IntersectionObserver | null = null
let countFrame: number | undefined
let scrollFrame: number | undefined
let countStarted = false
let disposed = false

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

function startCountUp(): void {
  if (disposed || countStarted || !stats.value) {
    return
  }
  countStarted = true
  const targetStats = stats.value
  const targets = [
    targetStats.effective_policies,
    targetStats.total_policy_chunks,
    targetStats.total_notices,
    targetStats.total_processes,
  ]
  if (prefersReducedMotion()) {
    displayValues.value = targets
    return
  }
  const start = performance.now()
  const duration = 900
  const tick = (now: number) => {
    if (disposed) {
      return
    }
    const progress = Math.min(1, Math.max(0, (now - start) / duration))
    const eased = 1 - Math.pow(1 - progress, 3)
    displayValues.value = targets.map((target) => Math.round(target * eased))
    if (progress < 1) {
      countFrame = window.requestAnimationFrame(tick)
    } else {
      displayValues.value = targets
      countFrame = undefined
    }
  }
  countFrame = window.requestAnimationFrame(tick)
}

async function loadStats(): Promise<void> {
  try {
    const data = await fetchPublicStats()
    if (disposed) {
      return
    }
    stats.value = isPublicStats(data) ? data : null
  } catch {
    // 统计不可用时整条数字栏隐藏，不影响展示页主体。
    if (disposed) {
      return
    }
    stats.value = null
  }
  if (disposed || !stats.value) {
    return
  }
  await nextTick()
  if (disposed) {
    return
  }
  if (prefersReducedMotion() || typeof IntersectionObserver === 'undefined') {
    startCountUp()
    return
  }
  if (statsRef.value && statsObserver) {
    statsObserver.observe(statsRef.value)
  } else {
    startCountUp()
  }
}

function updateScroll(): void {
  scrollFrame = undefined
  if (disposed) {
    return
  }
  if (prefersReducedMotion()) {
    sealShift.value = 0
    badgeShift.value = 0
    return
  }
  const offset = Math.min(window.scrollY || 0, 720)
  sealShift.value = Math.round(offset * 0.16 * 10) / 10
  badgeShift.value = Math.round(offset * -0.05 * 10) / 10
}

function handleScroll(): void {
  if (scrollFrame !== undefined) {
    return
  }
  scrollFrame = window.requestAnimationFrame(updateScroll)
}

function scrollToDemo(): void {
  document.getElementById('qa-demo')?.scrollIntoView({
    behavior: prefersReducedMotion() ? 'auto' : 'smooth',
    block: 'start',
  })
}

onMounted(() => {
  if (typeof IntersectionObserver !== 'undefined') {
    statsObserver = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          startCountUp()
          statsObserver?.disconnect()
          statsObserver = null
        }
      },
      { threshold: 0.25 },
    )
  }
  window.addEventListener('scroll', handleScroll, { passive: true })
  updateScroll()
  void loadStats()
})

onBeforeUnmount(() => {
  disposed = true
  window.removeEventListener('scroll', handleScroll)
  statsObserver?.disconnect()
  statsObserver = null
  if (scrollFrame !== undefined) {
    window.cancelAnimationFrame(scrollFrame)
    scrollFrame = undefined
  }
  if (countFrame !== undefined) {
    window.cancelAnimationFrame(countFrame)
    countFrame = undefined
  }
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
        <span
          class="hero-seal"
          aria-hidden="true"
          :style="{ transform: `translate3d(0, ${sealShift}px, 0)` }"
        >
          策
        </span>
        <div class="hero-inner">
          <p class="hero-eyebrow">浙江财经大学 · 政策智能问答</p>
          <h1 class="hero-title">政策有据，<span>一问即达</span></h1>
          <p class="hero-sub">
            把散落在办法、通知与校历里的条款，整理成一条可以逐条核对的回答。
          </p>

          <div
            class="hero-badges"
            aria-hidden="true"
            :style="{ '--badge-shift': `${badgeShift}px` }"
          >
            <div class="hero-badge badge-a">
              <span class="hero-badge-inner">
                <span class="badge-mark is-repealed"></span>
                已排除旧版
              </span>
            </div>
            <div class="hero-badge badge-b">
              <span class="hero-badge-inner">
                <span class="badge-cite">[1]</span>
                原文溯源
              </span>
            </div>
            <div class="hero-badge badge-c">
              <span class="hero-badge-inner">
                <span class="badge-mark is-web"></span>
                官网实时检索
              </span>
            </div>
            <div class="hero-badge badge-d">
              <span class="hero-badge-inner">
                <span class="badge-mark is-indigo"></span>
                我的事项闭环
              </span>
            </div>
          </div>

          <div class="hero-actions">
            <RouterLink class="cta cta-primary" :to="heroPrimary.to">
              {{ heroPrimary.label }}
            </RouterLink>
            <button class="cta cta-ghost" type="button" @click="scrollToDemo">
              查看问答演示
            </button>
          </div>

          <Transition name="fade">
            <dl
              v-if="statItems.length"
              ref="statsRef"
              class="stats-bar"
              aria-label="知识库规模"
            >
              <div v-for="(item, index) in statItems" :key="item.label" class="stat-item">
                <dt>{{ item.label }}</dt>
                <dd>
                  <span class="stat-value">
                    {{ formatNumber(displayValues[index] ?? item.value) }}
                  </span>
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
            选择一个问题，看系统如何理解身份、裁决版本、逐条溯源，并在知识库未覆盖时转查校内官网。
          </p>
        </div>

        <WelcomeDemoStage />
      </section>

      <section class="section features-section">
        <div class="section-heading">
          <p class="section-kicker">能力速览</p>
          <h2>五项能力，一套可核对的答案</h2>
          <p class="section-desc">
            从版本裁决、官网兜底到办事清单与「我的事项」，所有结论都能回到公开原文。
          </p>
        </div>

        <WelcomeBento />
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
  will-change: transform;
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

/* ---------- 悬浮能力徽章 ---------- */
.hero-badges {
  position: absolute;
  inset: 0;
  z-index: 2;
  pointer-events: none;
}

.hero-badge {
  position: absolute;
  will-change: transform;
  transform: translate3d(0, calc(var(--badge-shift, 0px) * var(--depth, 1)), 0);
}

.badge-a {
  top: 21%;
  left: -78px;
  --depth: 0.8;
}

.badge-b {
  top: 9%;
  right: -70px;
  --depth: 1.15;
}

.badge-c {
  top: 41%;
  right: -112px;
  --depth: 0.55;
}

.badge-d {
  top: 49%;
  left: -112px;
  --depth: 0.62;
}

.hero-badge-inner {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  padding: 5px 11px;
  color: var(--ink-soft);
  background: rgba(255, 255, 255, 0.72);
  border: 1px solid var(--line);
  border-radius: 999px;
  box-shadow: 0 8px 20px -16px rgba(30, 58, 95, 0.4);
  backdrop-filter: blur(8px);
  font-size: 11.5px;
  line-height: 1.5;
  white-space: nowrap;
  animation: badge-bob 7s ease-in-out infinite;
}

.badge-b .hero-badge-inner {
  animation-delay: -2.4s;
}

.badge-c .hero-badge-inner {
  animation-delay: -4.6s;
}

.badge-d .hero-badge-inner {
  animation-delay: -1.8s;
}

.badge-mark {
  width: 5px;
  height: 5px;
  border-radius: 50%;
}

.badge-mark.is-repealed {
  background: var(--cinnabar);
}

.badge-mark.is-web {
  background: #0f766e;
}

.badge-mark.is-indigo {
  background: var(--indigo);
}

.badge-cite {
  color: var(--indigo);
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 600;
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
  max-width: 640px;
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

.features-section {
  padding-bottom: clamp(48px, 8vh, 84px);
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

@keyframes badge-bob {
  0%,
  100% {
    transform: translateY(0);
  }
  50% {
    transform: translateY(-5px);
  }
}

@media (max-width: 1120px) {
  .hero-badges {
    position: static;
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    justify-content: center;
    margin-top: 20px;
  }

  .hero-badge {
    position: static;
    transform: none;
  }

  .hero-badges + .hero-actions {
    margin-top: 22px;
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
    margin-top: 22px;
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

  .hero-badges {
    display: grid;
    grid-template-columns: repeat(2, max-content);
    gap: 8px 10px;
    justify-content: center;
  }
}

@media (prefers-reduced-motion: reduce) {
  .hero-seal,
  .hero-badge {
    transform: none !important;
  }

  .hero-badge-inner,
  .hero-eyebrow,
  .hero-title,
  .hero-sub,
  .hero-actions {
    animation: none !important;
  }

  .fade-enter-active,
  .fade-leave-active {
    transition: none !important;
  }
}
</style>
