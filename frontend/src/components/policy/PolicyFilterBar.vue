<script setup lang="ts">
import type { PolicySourcePortal, PolicyStatus } from '@/api/policies'
import PillTabs from '@/components/common/PillTabs.vue'
import SearchInput from '@/components/common/SearchInput.vue'

interface PillOption {
  value: string
  label: string
  count?: number
}

interface SelectOption {
  value: string
  label: string
}

defineProps<{
  filters: {
    status: PolicyStatus | ''
    source_portal: PolicySourcePortal | ''
    category: string
    keyword: string
  }
  statusOptions: PillOption[]
  sourceOptions: SelectOption[]
  categoryOptions: string[]
  total: number
}>()

const emit = defineEmits<{
  'keyword-change': [value: string]
  input: []
  search: []
  clear: []
  'status-change': [value: string]
  'source-portal-change': [value: string]
  'category-change': [value: string]
  reset: []
  compare: []
}>()
</script>

<template>
  <div class="toolbar">
    <SearchInput
      :model-value="filters.keyword"
      placeholder="搜索政策"
      @update:model-value="emit('keyword-change', $event)"
      @input="emit('input')"
      @search="emit('search')"
      @clear="emit('clear')"
    />

    <PillTabs
      :model-value="filters.status"
      :options="statusOptions"
      aria-label="效力筛选"
      @change="emit('status-change', $event)"
    />

    <el-select
      :model-value="filters.source_portal"
      class="toolbar-select"
      placeholder="全部来源"
      aria-label="来源"
      @update:model-value="emit('source-portal-change', $event)"
    >
      <el-option
        v-for="option in sourceOptions"
        :key="option.value"
        :label="option.label"
        :value="option.value"
      />
    </el-select>

    <el-select
      :model-value="filters.category"
      class="toolbar-select"
      placeholder="全部分类"
      aria-label="分类"
      @update:model-value="emit('category-change', $event)"
    >
      <el-option label="全部分类" value="" />
      <el-option
        v-for="category in categoryOptions"
        :key="category"
        :label="category"
        :value="category"
      />
    </el-select>

    <button type="button" class="reset-button" @click="emit('reset')">重置</button>
    <span class="toolbar-count">{{ total }} 份</span>
    <button type="button" class="compare-entry" @click="emit('compare')">
      <svg viewBox="0 0 18 18" aria-hidden="true">
        <path d="M6 4.5h8M6 9h8M6 13.5h8M3 4.5h.01M3 9h.01M3 13.5h.01" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
      </svg>
      版本对比
    </button>
  </div>
</template>

<style scoped>
.toolbar {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  padding: 0 0 14px;
}

.toolbar-select {
  width: 138px;
}

.toolbar-select :deep(.el-select__wrapper) {
  min-height: 36px;
  height: 36px;
  border-radius: 11px;
  font-size: 13px;
}

.toolbar-select :deep(.el-select__placeholder),
.toolbar-select :deep(.el-select__selected-item) {
  color: var(--ink-soft);
  font-size: 13px;
}

.reset-button {
  padding: 5px 8px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 7px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.reset-button:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.toolbar-count {
  margin-left: auto;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.compare-entry {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  padding: 8px 13px;
  color: var(--indigo);
  background: linear-gradient(180deg, #f4f7fa, var(--indigo-faint));
  border: 1px solid rgba(30, 58, 95, 0.08);
  border-radius: 10px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.compare-entry:hover {
  background: var(--indigo-soft);
  border-color: rgba(30, 58, 95, 0.14);
  box-shadow: 0 4px 10px -8px rgba(30, 58, 95, 0.35);
}

.compare-entry svg {
  width: 14px;
  height: 14px;
}

@media (max-width: 760px) {
  .toolbar {
    gap: 6px;
  }

  .toolbar-select {
    flex: 1 1 110px;
    order: 2;
    width: auto;
  }

  .reset-button {
    order: 2;
  }

  .toolbar-count {
    display: none;
  }

  .compare-entry {
    order: 3;
    margin-left: auto;
  }
}
</style>
