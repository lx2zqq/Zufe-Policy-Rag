<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import { prefersReducedMotion } from '@/utils/motion'

interface TheaterScene {
  key: string
  label: string
  question: string
  identity: string
  kind: 'version' | 'web'
  oldDoc: { name: string; note: string } | null
  current: {
    name: string
    meta: string
    clause: string
    badge: string
  }
  excerpt: string
  domains: string[]
  matchedDomain: string
}

const scenes: TheaterScene[] = [
  {
    key: 'transfer',
    label: '本科转专业',
    question: '2024 级本科生转专业需要满足哪些条件？',
    identity: '2024 级本科生',
    kind: 'version',
    oldDoc: {
      name: '本科生转专业管理办法（2021 版）',
      note: '第一学年无补考记录',
    },
    current: {
      name: '本科生转专业管理办法（2024 修订）',
      meta: '第二章 · 申请条件',
      clause: '申请条件',
      badge: '现行有效',
    },
    excerpt: '平均学分绩点不低于 2.5，且在校期间无违纪处分记录。',
    domains: [],
    matchedDomain: '',
  },
  {
    key: 'scholarship',
    label: '研究生奖学金',
    question: '硕士研究生学业奖学金评定标准是什么？',
    identity: '硕士研究生',
    kind: 'version',
    oldDoc: {
      name: '学业奖学金评定办法（2021 版）',
      note: '旧版评定比例',
    },
    current: {
      name: '研究生学业奖学金管理办法（2024 修订）',
      meta: '第二章 · 评定等级',
      clause: '评定等级',
      badge: '现行有效',
    },
    excerpt: '硕士研究生按参评人数前 10%、20%、30% 分三等评定。',
    domains: [],
    matchedDomain: '',
  },
  {
    key: 'web',
    label: '官网实时检索',
    question: '本学期转专业补充通知在官网发布了吗？',
    identity: '2024 级本科生',
    kind: 'web',
    oldDoc: null,
    current: {
      name: '关于 2026 年转专业工作安排及补充通知',
      meta: 'jwc.zufe.edu.cn · 官网原文',
      clause: '官网原文',
      badge: '官网实时检索',
    },
    excerpt: '各学院接收计划与考核时间以教务处网站最新补充公告为准。',
    domains: ['www.zufe.edu.cn', 'jwc.zufe.edu.cn', 'xsgl.zufe.edu.cn', 'open.zufe.edu.cn'],
    matchedDomain: 'jwc.zufe.edu.cn',
  },
]

const sceneIndex = ref(0)
const stage = ref(0)
const scene = computed(() => scenes[sceneIndex.value])

const STAGE_VERDICT_AT = 1150
const STAGE_RESULT_AT = 2280
const SCENE_DURATION = 5800

let timers: number[] = []
let disposed = false

function clearTimers(): void {
  timers.forEach((timer) => window.clearTimeout(timer))
  timers = []
}

function schedule(task: () => void, delay: number): void {
  timers.push(
    window.setTimeout(() => {
      if (!disposed) {
        task()
      }
    }, delay),
  )
}

function playScene(index: number): void {
  clearTimers()
  sceneIndex.value = index
  stage.value = 0

  // 减少动态效果时直接呈现该场景的裁决终态，仍可通过圆点手动切换场景。
  if (prefersReducedMotion()) {
    stage.value = 2
    return
  }

  schedule(() => {
    stage.value = 1
  }, STAGE_VERDICT_AT)
  schedule(() => {
    stage.value = 2
  }, STAGE_RESULT_AT)
  schedule(() => {
    playScene((index + 1) % scenes.length)
  }, SCENE_DURATION)
}

onMounted(() => {
  playScene(0)
})

onBeforeUnmount(() => {
  disposed = true
  clearTimers()
})
</script>

<template>
  <div class="theater" aria-label="版本裁决与溯源动态演示">
    <header class="theater-head">
      <span class="theater-label">
        <span class="theater-dot" aria-hidden="true"></span>
        {{ scene.label }}
      </span>
      <div class="theater-pips" role="group" aria-label="切换演示场景">
        <button
          v-for="(item, index) in scenes"
          :key="item.key"
          type="button"
          class="theater-pip"
          :class="{ 'is-active': index === sceneIndex }"
          :aria-label="`查看场景：${item.label}`"
          :aria-pressed="index === sceneIndex"
          @click="playScene(index)"
        ></button>
      </div>
    </header>

    <Transition name="scene-swap" mode="out-in">
      <div :key="scene.key" class="theater-scene">
        <div class="theater-ask">
          <span class="ask-mark" aria-hidden="true">问</span>
          <p>{{ scene.question }}</p>
          <span class="ask-identity">{{ scene.identity }}</span>
        </div>

        <div class="theater-stage" :class="[`is-stage-${stage}`, `is-${scene.kind}`]">
          <template v-if="scene.kind === 'version'">
            <div
              v-if="scene.oldDoc"
              class="t-doc t-old"
              :class="{ 'is-struck': stage >= 1, 'is-gone': stage >= 2 }"
              aria-hidden="true"
            >
              <div class="t-old-main">
                <span class="t-old-name">{{ scene.oldDoc.name }}</span>
                <span class="t-old-note">{{ scene.oldDoc.note }}</span>
              </div>
              <span class="t-stamp">已废止</span>
            </div>

            <div class="t-doc t-current" :class="{ 'is-locked': stage >= 2 }">
              <div class="t-current-head">
                <span class="t-tag">{{ scene.current.badge }}</span>
                <span class="t-cite" aria-hidden="true">[1]</span>
              </div>
              <span class="t-name">{{ scene.current.name }}</span>
              <span class="t-meta">{{ scene.current.meta }}</span>
              <div class="t-current-foot" :class="{ 'is-shown': stage >= 2 }">
                <span class="t-clause">{{ scene.current.clause }}</span>
                <span class="t-excerpt">{{ scene.excerpt }}</span>
              </div>
            </div>
          </template>

          <template v-else>
            <div class="t-miss" :class="{ 'is-settled': stage >= 2 }">
              <span class="t-miss-dot" aria-hidden="true"></span>
              政策库暂未收录 · 转查校内官网
            </div>

            <div class="t-domains">
              <span
                v-for="(domain, index) in scene.domains"
                :key="domain"
                class="t-domain"
                :class="{
                  'is-scanning': stage === 1,
                  'is-hit': stage >= 2 && domain === scene.matchedDomain,
                }"
                :style="{ animationDelay: `${index * 140}ms` }"
              >
                <i class="t-domain-dot" aria-hidden="true"></i>
                {{ domain }}
              </span>
            </div>

            <div class="t-doc t-current t-web-card" :class="{ 'is-locked': stage >= 2 }">
              <div class="t-current-head">
                <span class="t-tag is-web">官网实时检索</span>
                <span class="t-cite" aria-hidden="true">[1]</span>
              </div>
              <span class="t-name">{{ scene.current.name }}</span>
              <span class="t-meta">{{ scene.current.meta }}</span>
            </div>
          </template>
        </div>
      </div>
    </Transition>
  </div>
</template>

<style scoped>
.theater {
  position: relative;
  padding: 12px 13px 13px;
  overflow: hidden;
  color: #fff;
  background: linear-gradient(155deg, rgba(255, 255, 255, 0.11), rgba(255, 255, 255, 0.045));
  border: 1px solid rgba(255, 255, 255, 0.16);
  border-radius: 15px;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.12),
    0 16px 36px -24px rgba(4, 12, 24, 0.6);
  backdrop-filter: blur(10px);
}

.theater-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.theater-label {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  color: rgba(255, 255, 255, 0.68);
  font-size: 10.5px;
  letter-spacing: 0.08em;
}

.theater-dot {
  width: 5px;
  height: 5px;
  background: #d6b27a;
  transform: rotate(45deg);
}

.theater-pips {
  display: flex;
  gap: 1px;
  align-items: center;
}

.theater-pip {
  position: relative;
  width: 20px;
  height: 18px;
  padding: 0;
  background: transparent;
  border: 0;
  cursor: pointer;
}

.theater-pip::before {
  position: absolute;
  top: 50%;
  left: 50%;
  width: 6px;
  height: 6px;
  content: '';
  background: rgba(255, 255, 255, 0.24);
  border-radius: 999px;
  transform: translate(-50%, -50%);
  transition:
    width 0.3s var(--ease),
    background-color 0.3s var(--ease);
}

.theater-pip:hover::before {
  background: rgba(255, 255, 255, 0.52);
}

.theater-pip.is-active::before {
  width: 16px;
  background: #d6b27a;
}

.theater-ask {
  display: flex;
  gap: 7px;
  align-items: center;
  min-height: 34px;
  margin-bottom: 8px;
}

.ask-mark {
  display: grid;
  flex: 0 0 19px;
  width: 19px;
  height: 19px;
  color: #1c3859;
  background: #f3e4c9;
  border-radius: 6px;
  font-family: var(--font-serif);
  font-size: 11px;
  font-weight: 600;
  place-items: center;
}

.theater-ask p {
  flex: 1;
  min-width: 0;
  margin: 0;
  color: rgba(255, 255, 255, 0.94);
  font-family: var(--font-serif);
  font-size: 12.5px;
  font-weight: 600;
  line-height: 1.5;
}

.ask-identity {
  flex: 0 0 auto;
  padding: 2px 7px;
  color: #f2dfc0;
  background: rgba(214, 178, 122, 0.16);
  border: 1px solid rgba(214, 178, 122, 0.34);
  border-radius: 999px;
  font-size: 10px;
  line-height: 1.5;
  white-space: nowrap;
  animation: identity-in 0.35s var(--ease) both;
}

.theater-stage {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 7px;
  min-height: 140px;
}

.t-doc {
  position: relative;
  padding: 8px 10px;
  background: rgba(10, 24, 42, 0.28);
  border: 1px solid rgba(255, 255, 255, 0.12);
  border-radius: 10px;
}

.t-old {
  max-height: 58px;
  overflow: hidden;
  transition:
    max-height 0.38s var(--ease),
    opacity 0.38s var(--ease),
    transform 0.38s var(--ease),
    padding 0.38s var(--ease),
    border-width 0.38s var(--ease);
}

.t-old.is-gone {
  max-height: 0;
  padding-top: 0;
  padding-bottom: 0;
  opacity: 0;
  border-width: 0;
  transform: translateY(8px) scale(0.96);
}

.t-old-main {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
  padding-right: 58px;
}

.t-old-name {
  position: relative;
  align-self: flex-start;
  max-width: 100%;
  overflow: hidden;
  color: rgba(255, 255, 255, 0.78);
  font-size: 11.5px;
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.t-old-name::after {
  position: absolute;
  top: 52%;
  right: -2px;
  left: -2px;
  height: 1.5px;
  content: '';
  background: #f08a78;
  border-radius: 2px;
  transform: scaleX(0);
  transform-origin: left center;
  transition: transform 0.34s var(--ease);
}

.t-old.is-struck .t-old-name::after {
  transform: scaleX(1);
}

.t-old-note {
  overflow: hidden;
  color: rgba(255, 255, 255, 0.48);
  font-size: 10px;
  line-height: 1.5;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.t-stamp {
  position: absolute;
  top: 50%;
  right: 9px;
  padding: 1px 6px;
  color: #fff3ef;
  background: rgba(190, 66, 50, 0.92);
  border: 1px solid rgba(255, 180, 166, 0.6);
  border-radius: 4px;
  font-family: var(--font-serif);
  font-size: 10px;
  line-height: 1.55;
  letter-spacing: 0.08em;
  opacity: 0;
  transform: translateY(-50%) rotate(-7deg) scale(1.35);
  transition:
    opacity 0.26s var(--ease) 0.16s,
    transform 0.3s var(--ease) 0.16s;
}

.t-old.is-struck .t-stamp {
  opacity: 1;
  transform: translateY(-50%) rotate(-7deg) scale(1);
}

.t-current {
  display: flex;
  flex-direction: column;
  gap: 1px;
  background: rgba(255, 255, 255, 0.06);
  border-color: rgba(255, 255, 255, 0.14);
  transition:
    border-color 0.34s var(--ease),
    background-color 0.34s var(--ease),
    box-shadow 0.34s var(--ease),
    transform 0.34s var(--ease),
    opacity 0.34s var(--ease);
}

.t-current.is-locked {
  background: rgba(255, 255, 255, 0.13);
  border-color: rgba(214, 178, 122, 0.55);
  box-shadow:
    0 0 0 3px rgba(214, 178, 122, 0.1),
    0 14px 28px -22px rgba(0, 0, 0, 0.7);
  transform: translateY(-1px);
}

.t-current-head {
  display: flex;
  gap: 6px;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 2px;
}

.t-tag {
  display: inline-flex;
  gap: 4px;
  align-items: center;
  padding: 0 6px;
  color: #c9f0df;
  background: rgba(47, 125, 91, 0.32);
  border: 1px solid rgba(126, 214, 177, 0.25);
  border-radius: 999px;
  font-size: 9.5px;
  line-height: 1.65;
}

.t-tag::before {
  width: 4px;
  height: 4px;
  content: '';
  background: #8ee0bd;
  border-radius: 50%;
}

.t-tag.is-web {
  color: #c5f0eb;
  background: rgba(15, 118, 110, 0.32);
  border-color: rgba(120, 220, 210, 0.28);
}

.t-tag.is-web::before {
  background: #7fe3d8;
}

.t-cite {
  padding: 0 5px;
  color: #d6b27a;
  background: rgba(214, 178, 122, 0.14);
  border: 1px solid rgba(214, 178, 122, 0.4);
  border-radius: 4px;
  font-family: var(--font-mono);
  font-size: 9.5px;
  font-weight: 600;
  line-height: 1.6;
  opacity: 0;
  transform: translateY(3px) scale(0.8);
  transition:
    opacity 0.3s var(--ease) 0.12s,
    transform 0.3s var(--ease) 0.12s;
}

.t-current.is-locked .t-cite {
  opacity: 1;
  transform: translateY(0) scale(1);
}

.t-name {
  color: #fff;
  font-family: var(--font-serif);
  font-size: 11.5px;
  font-weight: 600;
  line-height: 1.55;
}

.t-meta {
  color: rgba(255, 255, 255, 0.55);
  font-family: var(--font-mono);
  font-size: 9.5px;
  line-height: 1.5;
}

.t-current-foot {
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 0;
  margin-top: 0;
  overflow: hidden;
  opacity: 0;
  transform: translateY(4px);
  transition:
    max-height 0.38s var(--ease),
    opacity 0.32s var(--ease) 0.08s,
    transform 0.34s var(--ease) 0.08s,
    margin-top 0.34s var(--ease);
}

.t-current-foot.is-shown {
  max-height: 72px;
  margin-top: 5px;
  opacity: 1;
  transform: translateY(0);
}

.t-clause {
  align-self: flex-start;
  padding: 0 5px;
  color: #f0d9b4;
  background: rgba(214, 178, 122, 0.12);
  border: 1px solid rgba(214, 178, 122, 0.24);
  border-radius: 4px;
  font-size: 9.5px;
  line-height: 1.6;
}

.t-excerpt {
  display: -webkit-box;
  overflow: hidden;
  color: rgba(255, 255, 255, 0.68);
  font-size: 10.5px;
  line-height: 1.55;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.t-miss {
  display: inline-flex;
  align-self: flex-start;
  gap: 5px;
  align-items: center;
  padding: 1px 7px;
  color: rgba(255, 255, 255, 0.66);
  background: rgba(255, 255, 255, 0.06);
  border: 1px solid rgba(255, 255, 255, 0.12);
  border-radius: 999px;
  font-size: 9.5px;
  line-height: 1.65;
  transition: opacity 0.3s var(--ease);
}

.t-miss.is-settled {
  opacity: 0.55;
}

.t-miss-dot {
  width: 4px;
  height: 4px;
  background: #d6b27a;
  border-radius: 50%;
}

.t-domains {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 4px;
}

.t-domain {
  display: flex;
  gap: 4px;
  align-items: center;
  min-width: 0;
  padding: 2px 6px;
  overflow: hidden;
  color: rgba(255, 255, 255, 0.5);
  background: rgba(255, 255, 255, 0.045);
  border: 1px solid rgba(255, 255, 255, 0.1);
  border-radius: 6px;
  font-family: var(--font-mono);
  font-size: 9px;
  line-height: 1.6;
  white-space: nowrap;
}

.t-domain.is-scanning {
  animation: domain-scan 1.1s var(--ease) infinite;
}

.t-domain.is-hit {
  color: #c9f4ef;
  background: rgba(15, 118, 110, 0.32);
  border-color: rgba(120, 225, 212, 0.45);
  box-shadow: 0 0 0 2px rgba(120, 225, 212, 0.08);
}

.t-domain-dot {
  flex: 0 0 4px;
  width: 4px;
  height: 4px;
  background: rgba(255, 255, 255, 0.28);
  border-radius: 50%;
}

.t-domain.is-hit .t-domain-dot {
  background: #7fe3d8;
  box-shadow: 0 0 0 3px rgba(127, 227, 216, 0.16);
}

.t-web-card {
  opacity: 0;
  transform: translateY(8px);
}

.t-web-card.is-locked {
  opacity: 1;
  transform: translateY(0);
}

.scene-swap-enter-active,
.scene-swap-leave-active {
  transition:
    opacity 0.26s var(--ease),
    transform 0.26s var(--ease);
}

.scene-swap-enter-from {
  opacity: 0;
  transform: translateY(6px);
}

.scene-swap-leave-to {
  opacity: 0;
  transform: translateY(-5px);
}

@keyframes identity-in {
  from {
    opacity: 0;
    transform: translateY(3px);
  }
  to {
    opacity: 1;
    transform: none;
  }
}

@keyframes domain-scan {
  0%,
  100% {
    color: rgba(255, 255, 255, 0.5);
    background: rgba(255, 255, 255, 0.045);
    border-color: rgba(255, 255, 255, 0.1);
  }
  45% {
    color: #d9faf6;
    background: rgba(15, 118, 110, 0.24);
    border-color: rgba(120, 225, 212, 0.5);
  }
}

@media (prefers-reduced-motion: reduce) {
  .ask-identity,
  .t-old,
  .t-stamp,
  .t-old-name::after,
  .t-current,
  .t-cite,
  .t-current-foot,
  .t-domain,
  .scene-swap-enter-active,
  .scene-swap-leave-active {
    transition: none !important;
    animation: none !important;
  }
}
</style>
