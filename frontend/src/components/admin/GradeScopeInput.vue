<script setup lang="ts">
import { computed, ref } from 'vue'

import { formatGradeLabel } from '@/utils/display'

const props = withDefaults(
  defineProps<{
    modelValue: string[]
    placeholder?: string
  }>(),
  {
    placeholder: '留空则自动识别',
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string[]]
}>()

type GradeRange = 'only' | 'after' | 'before'

const yearOptions = Array.from({ length: 9 }, (_, index) => String(2020 + index))
const rangeOptions: Array<{ value: GradeRange; label: string }> = [
  { value: 'only', label: '仅该年级' },
  { value: 'after', label: '及以后' },
  { value: 'before', label: '及以前' },
]

const defaultYear = Math.min(Math.max(new Date().getFullYear(), 2020), 2028)
const yearInput = ref(String(defaultYear))
const rangeInput = ref<GradeRange>('only')
const inputError = ref('')

const selectedGrades = computed(() => props.modelValue ?? [])
const hasGrades = computed(() => selectedGrades.value.length > 0)
const allSelected = computed(
  () => selectedGrades.value.length === 1 && selectedGrades.value[0] === 'all',
)

function removeGrade(grade: string): void {
  emit(
    'update:modelValue',
    selectedGrades.value.filter((item) => item !== grade),
  )
}

function selectAllGrades(): void {
  inputError.value = ''
  if (allSelected.value) {
    return
  }
  emit('update:modelValue', ['all'])
}

function normalizeYear(raw: string): string | null {
  const text = raw.trim()
  if (/^\d{2}$/.test(text)) {
    return `20${text}`
  }
  if (/^\d{4}$/.test(text)) {
    return text
  }
  return null
}

function addGrade(): void {
  const year = normalizeYear(yearInput.value)
  if (!year) {
    inputError.value = '请输入 2 位或 4 位年份'
    return
  }
  const yearNumber = Number(year)
  if (yearNumber < 2000 || yearNumber > 2099) {
    inputError.value = '年份需在 2000–2099 之间'
    return
  }
  inputError.value = ''
  yearInput.value = year
  const token =
    rangeInput.value === 'after'
      ? `${year}+`
      : rangeInput.value === 'before'
        ? `${year}-`
        : year
  if (selectedGrades.value.includes(token)) {
    return
  }
  // 具体年级与“全体年级”互斥：添加具体年级时自动移除 all。
  emit('update:modelValue', [
    ...selectedGrades.value.filter((grade) => grade !== 'all'),
    token,
  ])
}
</script>

<template>
  <div class="grade-scope">
    <div v-if="hasGrades" class="grade-tags">
      <span
        v-for="grade in selectedGrades"
        :key="grade"
        class="grade-chip"
        :class="{ 'is-all': grade === 'all' }"
      >
        <span>{{ formatGradeLabel(grade) }}</span>
        <button
          type="button"
          class="chip-remove"
          :aria-label="`移除${formatGradeLabel(grade)}`"
          @click="removeGrade(grade)"
        >
          ×
        </button>
      </span>
    </div>
    <p v-else class="grade-empty">{{ placeholder }}</p>

    <div class="grade-add">
      <el-select
        v-model="yearInput"
        class="year-select"
        filterable
        allow-create
        default-first-option
        placeholder="年份"
        aria-label="年级年份"
      >
        <el-option
          v-for="year in yearOptions"
          :key="year"
          :label="`${year}级`"
          :value="year"
        />
      </el-select>
      <el-select
        v-model="rangeInput"
        class="range-select"
        aria-label="年级范围"
      >
        <el-option
          v-for="option in rangeOptions"
          :key="option.value"
          :label="option.label"
          :value="option.value"
        />
      </el-select>
      <el-button size="small" class="add-button" @click="addGrade">添加</el-button>
      <el-button
        size="small"
        text
        class="all-button"
        :class="{ 'is-active': allSelected }"
        @click="selectAllGrades"
      >
        全体年级
      </el-button>
    </div>

    <p v-if="inputError" class="grade-error">{{ inputError }}</p>
  </div>
</template>

<style scoped>
.grade-scope {
  display: flex;
  flex-direction: column;
  gap: 7px;
  width: 100%;
}

.grade-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  min-height: 24px;
}

.grade-chip {
  display: inline-flex;
  gap: 3px;
  align-items: center;
  padding: 2px 4px 2px 8px;
  color: var(--ink-soft);
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 12px;
  line-height: 1.5;
}

.grade-chip.is-all {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.16);
}

.chip-remove {
  display: grid;
  width: 16px;
  height: 16px;
  padding: 0;
  color: inherit;
  background: transparent;
  border: 0;
  border-radius: 50%;
  font-size: 13px;
  line-height: 1;
  cursor: pointer;
  opacity: 0.7;
  place-items: center;
  transition:
    background-color var(--dur-fast) var(--ease),
    opacity var(--dur-fast) var(--ease);
}

.chip-remove:hover {
  background: rgba(15, 23, 42, 0.08);
  opacity: 1;
}

.grade-empty {
  margin: 0;
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.6;
}

.grade-add {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.year-select {
  width: 118px;
}

.range-select {
  width: 106px;
}

.grade-add :deep(.el-select__wrapper) {
  min-height: 32px;
  height: 32px;
  border-radius: var(--radius-sm);
  font-size: 13px;
}

.grade-add :deep(.el-button) {
  height: 32px;
}

.add-button {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.16);
}

.add-button:hover {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
}

.all-button {
  color: var(--ink-muted);
}

.all-button.is-active {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.grade-error {
  margin: 0;
  color: var(--cinnabar);
  font-size: 12px;
  line-height: 1.5;
}

@media (max-width: 620px) {
  .year-select,
  .range-select {
    flex: 1 1 100px;
    width: auto;
  }
}
</style>
