<script setup lang="ts">
export interface PillTabOption {
  value: string
  label: string
  count?: number
}

withDefaults(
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
</script>

<template>
  <div
    class="pill-tabs"
    :class="{ 'is-compact': compact }"
    role="group"
    :aria-label="ariaLabel || undefined"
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
  padding: 3px;
  background: rgba(16, 24, 40, 0.045);
  border-radius: 999px;
  box-shadow:
    inset 0 1px 2px rgba(16, 24, 40, 0.06),
    inset 0 0 0 1px rgba(16, 24, 40, 0.03);
}

.pill-tabs button {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  padding: 5px 12px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 13px;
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

@media (max-width: 760px) {
  .pill-tabs {
    max-width: 100%;
    overflow-x: auto;
    scrollbar-width: none;
  }

  .pill-tabs::-webkit-scrollbar {
    display: none;
  }

  .pill-tabs button {
    flex: 0 0 auto;
  }
}
</style>
