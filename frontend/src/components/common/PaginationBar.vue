<script setup lang="ts">
import { computed } from 'vue'

const props = withDefaults(
  defineProps<{
    page: number
    pages: number
    prevLabel?: string
    nextLabel?: string
  }>(),
  {
    prevLabel: '‹',
    nextLabel: '›',
  },
)

const emit = defineEmits<{
  change: [page: number]
}>()

const pageNumbers = computed(() => {
  const total = props.pages
  if (!total) {
    return []
  }
  const current = props.page
  const start = Math.max(1, Math.min(current - 2, total - 4))
  const end = Math.min(total, start + 4)
  const pages: number[] = []
  for (let page = start; page <= end; page += 1) {
    pages.push(page)
  }
  return pages
})
</script>

<template>
  <footer v-if="pages > 1" class="pagination-bar">
    <button
      type="button"
      :disabled="page <= 1"
      @click="emit('change', page - 1)"
    >
      {{ prevLabel }}
    </button>
    <button
      v-for="item in pageNumbers"
      :key="item"
      type="button"
      :class="{ active: item === page }"
      @click="emit('change', item)"
    >
      {{ item }}
    </button>
    <button
      type="button"
      :disabled="page >= pages"
      @click="emit('change', page + 1)"
    >
      {{ nextLabel }}
    </button>
  </footer>
</template>

<style scoped>
.pagination-bar {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 3px;
  align-items: center;
  justify-content: center;
  padding: 10px;
  border-top: 1px solid var(--line);
}

.pagination-bar button {
  min-width: 28px;
  height: 28px;
  padding: 0 7px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 7px;
  font-family: var(--font-mono);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.pagination-bar button:hover:not(:disabled) {
  color: var(--ink);
  background: var(--surface-muted);
}

.pagination-bar button.active {
  color: #fff;
  background: linear-gradient(160deg, #31577f, var(--indigo-deep));
  box-shadow: 0 4px 10px -6px rgba(30, 58, 95, 0.45);
}

.pagination-bar button:disabled {
  cursor: not-allowed;
  opacity: 0.35;
}
</style>
