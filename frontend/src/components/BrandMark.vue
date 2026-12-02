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
        <stop stop-color="#31577f" />
        <stop offset="1" stop-color="#152b47" />
      </linearGradient>
    </defs>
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
    <rect
      class="seal-ring"
      x="4.6"
      y="4.6"
      width="30.8"
      height="30.8"
      rx="8"
      fill="none"
      stroke="rgba(255, 255, 255, 0.3)"
      stroke-width="0.9"
    />
    <circle class="seal-gem" cx="20" cy="9.4" r="1.15" fill="#d6b27a" />
    <path
      class="seal-line"
      d="M10.6 17.2c3.1-1.5 6.3-1.5 9.4 0 3.1-1.5 6.3-1.5 9.4 0v9.3c-3.1-1.5-6.3-1.5-9.4 0-3.1-1.5-6.3-1.5-9.4 0v-9.3Z"
      fill="none"
      stroke="#f7f4ec"
      stroke-width="1.35"
      stroke-linejoin="round"
    />
    <path
      class="seal-line"
      d="M20 17.2v9.3"
      stroke="#f7f4ec"
      stroke-width="1.05"
      stroke-linecap="round"
      opacity="0.8"
    />
    <path
      class="seal-line seal-detail"
      d="M13.4 20.1c1.7-.5 3.4-.5 5.1 0M13.4 22.8c1.7-.5 3.4-.5 5.1 0M21.5 20.1c1.7-.5 3.4-.5 5.1 0M21.5 22.8c1.7-.5 3.4-.5 5.1 0"
      stroke="#f7f4ec"
      stroke-width="0.85"
      stroke-linecap="round"
      opacity="0.55"
    />
  </svg>
</template>

<style scoped>
.brand-seal {
  display: block;
  flex: 0 0 auto;
  filter: drop-shadow(0 3px 7px rgba(20, 43, 72, 0.28));
}

.brand-seal.is-inverse {
  filter: drop-shadow(0 4px 12px rgba(0, 0, 0, 0.22));
}

.brand-seal.is-inverse .seal-bg {
  fill: rgba(255, 255, 255, 0.16);
  stroke: rgba(255, 255, 255, 0.42);
}

.brand-seal.is-inverse .seal-ring {
  stroke: rgba(255, 255, 255, 0.58);
}

.brand-seal.is-inverse .seal-line {
  stroke: #ffffff;
}

.brand-seal.is-inverse .seal-detail {
  opacity: 0.68;
}
</style>
