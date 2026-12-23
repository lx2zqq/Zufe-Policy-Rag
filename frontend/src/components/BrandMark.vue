<script setup lang="ts">
import { useId } from 'vue'

withDefaults(
  defineProps<{
    size?: number
    inverse?: boolean
  }>(),
  {
    size: 30,
    inverse: false,
  },
)

// 多实例共享页面时，固定渐变 ID 会互相覆盖；useId 生成页内唯一 ID。
const gradientId = `brand-seal-indigo-${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`
const gradientFill = `url(#${gradientId})`
</script>

<template>
  <svg
    class="brand-seal"
    :class="{ 'is-inverse': inverse }"
    :width="size"
    :height="size"
    viewBox="0 0 40 40"
    role="img"
    aria-label="浙财政策"
  >
    <defs>
      <linearGradient
        :id="gradientId"
        x1="8"
        y1="4"
        x2="34"
        y2="38"
        gradientUnits="userSpaceOnUse"
      >
        <stop stop-color="#284b73" />
        <stop offset="1" stop-color="#142b48" />
      </linearGradient>
    </defs>

    <!-- 深靛圆角印底 -->
    <rect
      class="seal-bg"
      x="0.75"
      y="0.75"
      width="38.5"
      height="38.5"
      rx="11"
      :fill="gradientFill"
      stroke="rgba(255, 255, 255, 0.14)"
      stroke-width="1"
    />

    <!-- 暖金双圆角印框 -->
    <rect
      class="seal-frame seal-frame-outer"
      x="4.1"
      y="4.1"
      width="31.8"
      height="31.8"
      rx="8.1"
      fill="none"
      stroke="#d6b27a"
      stroke-width="0.85"
    />
    <rect
      class="seal-frame seal-frame-inner"
      x="6.3"
      y="6.3"
      width="27.4"
      height="27.4"
      rx="5.9"
      fill="none"
      stroke="#d6b27a"
      stroke-width="0.45"
    />

    <!-- 三条竹简立柱与微翘檐口 -->
    <g class="seal-pillars" fill="#f7f4ec">
      <rect x="12.1" y="14.6" width="2.25" height="15.1" rx="1.12" />
      <rect x="18.85" y="14.6" width="2.25" height="15.1" rx="1.12" />
      <rect x="25.6" y="14.6" width="2.25" height="15.1" rx="1.12" />
    </g>
    <path
      class="seal-eave"
      d="M8.8 11.1c2 1.8 4 2.4 6.2 2.4h10c2.2 0 4.2-.6 6.2-2.4"
      fill="none"
      stroke="#f7f4ec"
      stroke-width="1.85"
      stroke-linecap="round"
      stroke-linejoin="round"
    />

    <!-- 斜向卷轴折带：以靛蓝底衬切出穿插层次，路径本身构成隐含的 Z 字 -->
    <path
      class="seal-ribbon-cut"
      d="M14.2 15.6H26.2L15.4 25.4H26.8"
      fill="none"
      stroke="#142b48"
      stroke-width="4.4"
      stroke-linecap="round"
      stroke-linejoin="round"
    />
    <path
      class="seal-ribbon"
      d="M14.2 15.6H26.2L15.4 25.4H26.8"
      fill="none"
      stroke="#f7f4ec"
      stroke-width="2.1"
      stroke-linecap="round"
      stroke-linejoin="round"
    />

    <!-- 右上角朱砂印点：官方原文核验 -->
    <rect
      class="seal-dot"
      x="28.3"
      y="8.1"
      width="2.6"
      height="2.6"
      rx="0.82"
      fill="#b23a2b"
    />
  </svg>
</template>

<style scoped>
.brand-seal {
  display: block;
  flex: 0 0 auto;
  filter: drop-shadow(0 3px 7px rgba(20, 43, 72, 0.28));
}

.seal-frame-outer {
  opacity: 0.88;
}

.seal-frame-inner {
  opacity: 0.46;
}

.brand-seal.is-inverse {
  filter: drop-shadow(0 4px 12px rgba(0, 0, 0, 0.22));
}

.brand-seal.is-inverse .seal-bg {
  fill: rgba(255, 255, 255, 0.14);
  stroke: rgba(255, 255, 255, 0.44);
}

.brand-seal.is-inverse .seal-frame-outer {
  stroke: #e0c08c;
  opacity: 0.9;
}

.brand-seal.is-inverse .seal-frame-inner {
  stroke: #d6b27a;
  opacity: 0.58;
}

.brand-seal.is-inverse .seal-pillars {
  fill: #ffffff;
}

.brand-seal.is-inverse .seal-eave,
.brand-seal.is-inverse .seal-ribbon {
  fill: none;
  stroke: #ffffff;
}

.brand-seal.is-inverse .seal-ribbon-cut {
  stroke: #1b3352;
}

.brand-seal.is-inverse .seal-dot {
  fill: #c74f3d;
  stroke: rgba(255, 255, 255, 0.36);
  stroke-width: 0.35;
}
</style>
