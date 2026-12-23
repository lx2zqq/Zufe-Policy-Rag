<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { useSlidingIndicator } from '@/composables/useSlidingIndicator'

export interface PillTabOption {
  value: string
  label: string
  count?: number
}

const props = withDefaults(
  defineProps<{
    modelValue: string
    options: PillTabOption[]
    ariaLabel?: string
    compact?: boolean
  }>(),
  {
    ariaLabel: '',
    compact: false,
  },
)

const emit = defineEmits<{
  change: [value: string]
}>()

const tabsRef = ref<HTMLElement | null>(null)
const fadeLeft = ref(false)
const fadeRight = ref(false)
let resizeObserver: ResizeObserver | undefined

const { indicatorStyle } = useSlidingIndicator(
  tabsRef,
  () =>
    [
      props.modelValue,
      props.options
        .map((option) => `${option.value}:${option.label}:${option.count ?? ''}`)
        .join('|'),
    ] as const,
  { scrollIntoView: true },
)

const edgeMaskStyle = computed(() => {
  if (!fadeLeft.value && !fadeRight.value) {
    return undefined
  }
  const leftStop = fadeLeft.value ? 'transparent 0%, #000 20px' : '#000 0%'
  const rightStop = fadeRight.value
    ? '#000 calc(100% - 20px), transparent 100%'
    : '#000 100%'
  const mask = `linear-gradient(90deg, ${leftStop}, ${rightStop})`
  return {
    maskImage: mask,
    WebkitMaskImage: mask,
  }
})

function updateScrollEdges(): void {
  const el = tabsRef.value
  if (!el) {
    fadeLeft.value = false
    fadeRight.value = false
    return
  }
  const overflow = el.scrollWidth - el.clientWidth
  if (overflow <= 2) {
    fadeLeft.value = false
    fadeRight.value = false
    return
  }
  fadeLeft.value = el.scrollLeft > 2
  fadeRight.value = el.scrollLeft < overflow - 2
}

onMounted(() => {
  updateScrollEdges()
  if (typeof ResizeObserver !== 'undefined' && tabsRef.value) {
    resizeObserver = new ResizeObserver(() => {
      updateScrollEdges()
    })
    resizeObserver.observe(tabsRef.value)
  }
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
})

watch(
  () => [
    props.modelValue,
    props.options
      .map((option) => `${option.value}:${option.label}:${option.count ?? ''}`)
      .join('|'),
  ],
  () => {
    updateScrollEdges()
  },
  { flush: 'post' },
)
</script>

<template>
  <div
    ref="tabsRef"
    class="pill-tabs"
    :class="{ 'is-compact': compact }"
    :style="edgeMaskStyle"
    role="group"
    :aria-label="ariaLabel || undefined"
    @scroll="updateScrollEdges"
  >
    <span
      class="sliding-indicator pill-tabs-indicator"
      :style="indicatorStyle"
      aria-hidden="true"
    ></span>
    <button
      v-for="option in options"
      :key="option.value"
      type="button"
      :class="{ active: modelValue === option.value }"
      @click="emit('change', option.value)"
    >
      {{ option.label }}
      <span v-if="option.count !== undefined">{{ option.count }}</span>
    </button>
  </div>
</template>

<style scoped>
.pill-tabs {
  position: relative;
  display: flex;
  flex: 0 1 auto;
  gap: 2px;
  min-width: 0;
  max-width: 100%;
  padding: 3px;
  overflow-x: auto;
  background: rgba(16, 24, 40, 0.045);
  border-radius: 999px;
  box-shadow:
    inset 0 1px 2px rgba(16, 24, 40, 0.06),
    inset 0 0 0 1px rgba(16, 24, 40, 0.03);
  scrollbar-width: none;
}

.pill-tabs::-webkit-scrollbar {
  display: none;
}

.pill-tabs button {
  position: relative;
  z-index: 1;
  display: inline-flex;
  flex: 0 0 auto;
  gap: 5px;
  align-items: center;
  padding: 5px 12px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 13px;
  white-space: nowrap;
  cursor: pointer;
  transition: color var(--dur) var(--ease);
}

.pill-tabs button:hover {
  color: var(--ink-soft);
}

.pill-tabs button.active {
  color: var(--ink);
  background: transparent;
  box-shadow: none;
  font-weight: 500;
}

.pill-tabs button > span {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.pill-tabs.is-compact {
  --sliding-indicator-inset: 2px;
  padding: 2px;
  box-shadow: inset 0 1px 2px rgba(16, 24, 40, 0.06);
}

.pill-tabs.is-compact button {
  padding: 4px 12px;
}

.pill-tabs.is-compact button.active {
  font-weight: 600;
}
</style>
