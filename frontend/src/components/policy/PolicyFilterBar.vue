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

withDefaults(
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
    canReset: boolean
    comparePairCount?: number
    isAdmin?: boolean
  }>(),
  {
    comparePairCount: 0,
    isAdmin: false,
  },
)

const emit = defineEmits<{
  'keyword-change': [value: string]
  input: []
  search: []
  clear: []
  'status-change': [value: string]
  'source-portal-change': [value: string]
  'category-change': [value: string]
  reset: []
  'open-compare': []
  upload: []
}>()
</script>

<template>
  <div class="toolbar">
    <SearchInput
      :model-value="filters.keyword"
      placeholder="搜索政策标题或文号"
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

    <button
      type="button"
      class="reset-button"
      :disabled="!canReset"
      @click="emit('reset')"
    >
      重置
    </button>

    <div class="toolbar-trailing">
      <span class="toolbar-count">{{ total }} 份</span>
      <button
        v-if="isAdmin"
        type="button"
        class="upload-entry-button"
        @click="emit('upload')"
      >
        上传政策
      </button>
      <button
        type="button"
        class="compare-entry-button"
        @click="emit('open-compare')"
      >
        <span>版本对比</span>
        <span v-if="comparePairCount > 0" class="compare-entry-count">
          {{ comparePairCount }}
        </span>
      </button>
    </div>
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

.reset-button:not(:disabled):hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.reset-button:disabled {
  opacity: 0.42;
  cursor: not-allowed;
}

.toolbar-trailing {
  display: inline-flex;
  gap: 10px;
  align-items: center;
  margin-left: auto;
}

.toolbar-count {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.upload-entry-button {
  display: inline-flex;
  align-items: center;
  height: 34px;
  padding: 0 13px;
  color: #fff;
  background: var(--indigo);
  border: 1px solid var(--indigo);
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.upload-entry-button:hover {
  background: var(--indigo-deep);
  border-color: var(--indigo-deep);
}

.compare-entry-button {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  height: 34px;
  padding: 0 12px;
  color: var(--indigo);
  background: var(--surface);
  border: 1px solid rgba(30, 58, 95, 0.16);
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.compare-entry-button:hover {
  color: var(--indigo-deep);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.28);
}

.compare-entry-count {
  padding: 0 6px;
  color: var(--indigo);
  background: var(--indigo-soft);
  border-radius: 999px;
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  line-height: 1.5;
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

  .toolbar-trailing {
    order: 3;
    width: 100%;
    justify-content: space-between;
  }
}
</style>
