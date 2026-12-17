<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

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

function centerActiveTab(): void {
  const el = tabsRef.value
  if (!el || el.scrollWidth <= el.clientWidth + 2) {
    return
  }
  const activeBtn = el.querySelector<HTMLElement>('button.active')
  if (!activeBtn) {
    return
  }
  const targetLeft =
    activeBtn.offsetLeft - (el.clientWidth - activeBtn.offsetWidth) / 2
  el.scrollTo({
    left: Math.max(0, targetLeft),
    behavior: 'smooth',
  })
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
  () => [props.modelValue, props.options.length] as const,
  () => {
    void nextTick(() => {
      centerActiveTab()
      updateScrollEdges()
    })
  },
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
  display: flex;
  gap: 2px;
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
  transition:
    color var(--dur) var(--ease),
    background-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.pill-tabs button:hover {
  color: var(--ink-soft);
}

.pill-tabs button.active {
  color: var(--ink);
  background: var(--surface);
  box-shadow:
    inset 0 1px 0 #fff,
    0 1px 2px rgba(15, 23, 42, 0.06),
    0 4px 9px -5px rgba(30, 58, 95, 0.24);
  font-weight: 500;
}

.pill-tabs button > span {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.pill-tabs.is-compact {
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
