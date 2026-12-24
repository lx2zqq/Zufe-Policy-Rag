<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { nextTick, onMounted, ref, watch } from 'vue'

import type { RequestQaMode } from '@/api/qa'
import { normalizeGradeInput, validateGradeInput } from '@/utils/grades'

const props = defineProps<{
  modelValue: string
  grade: string
  studentType: string
  mode: RequestQaMode
  streaming: boolean
  grades: string[]
  studentTypes: string[]
  isAdmin: boolean
  large?: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: string]
  'update:grade': [value: string]
  'update:studentType': [value: string]
  'update:mode': [value: RequestQaMode]
  send: []
  stop: []
}>()

const modeOptions: RequestQaMode[] = ['AUTO', 'G3', 'G2', 'G1', 'G0']
const textareaRef = ref<HTMLTextAreaElement | null>(null)
const modeOpen = ref(false)
const gradeSelectKey = ref(0)

onMounted(() => {
  void nextTick(() => resizeTextarea())
})

watch(
  () => props.modelValue,
  () => {
    void nextTick(() => resizeTextarea())
  },
)

function resizeTextarea(): void {
  const element = textareaRef.value
  if (!element) {
    return
  }
  element.style.height = 'auto'
  const maxHeight = props.large ? 220 : 140
  element.style.height = `${Math.min(element.scrollHeight, maxHeight)}px`
}

function focus(): void {
  const element = textareaRef.value
  if (!element) {
    return
  }
  element.focus()
  const end = element.value.length
  element.setSelectionRange(end, end)
}

defineExpose({ focus })

function handleInput(event: Event): void {
  const target = event.target as HTMLTextAreaElement
  emit('update:modelValue', target.value)
  resizeTextarea()
}

function handleKeydown(event: KeyboardEvent): void {
  if (
    event.key === 'Enter' &&
    !event.shiftKey &&
    !event.isComposing &&
    event.keyCode !== 229 &&
    Boolean(props.modelValue.trim())
  ) {
    event.preventDefault()
    if (!props.streaming) {
      emit('send')
    }
  }
}

function handleGradeChange(value: string | null | undefined): void {
  const normalized = normalizeGradeInput(value)
  if (!normalized) {
    emit('update:grade', '')
    return
  }
  const error = validateGradeInput(normalized)
  if (error) {
    ElMessage.warning(error)
    // 重置选择器内部输入文本，避免非法年份滞留在筛选框中。
    gradeSelectKey.value += 1
    return
  }
  emit('update:grade', normalized)
}

function handleStudentTypeChange(value: string | null | undefined): void {
  emit('update:studentType', value ?? '')
}

function selectMode(mode: RequestQaMode): void {
  emit('update:mode', mode)
  modeOpen.value = false
}

function modeLabel(mode: RequestQaMode): string {
  return mode === 'AUTO' ? '智能路由 (AUTO)' : mode
}

function handlePrimaryAction(): void {
  if (props.streaming) {
    emit('stop')
    return
  }
  emit('send')
}
</script>

<template>
  <div class="composer" :class="{ 'is-large': large, 'is-streaming': streaming }">
    <textarea
      ref="textareaRef"
      class="composer-input"
      :value="modelValue"
      :placeholder="streaming ? '正在生成回答…' : '问点什么…'"
      rows="1"
      maxlength="2000"
      @input="handleInput"
      @keydown="handleKeydown"
    ></textarea>

    <div class="composer-toolbar">
      <div class="toolbar-left">
        <el-select
          :key="gradeSelectKey"
          class="composer-select is-grade"
          :model-value="grade"
          placeholder="年级"
          clearable
          value-on-clear=""
          filterable
          allow-create
          default-first-option
          aria-label="年级"
          @change="handleGradeChange"
        >
          <el-option
            v-for="item in grades"
            :key="item"
            :label="`${item}级`"
            :value="item"
          />
        </el-select>

        <el-select
          class="composer-select"
          :model-value="studentType"
          placeholder="学生类别"
          clearable
          value-on-clear=""
          aria-label="学生类别"
          @change="handleStudentTypeChange"
        >
          <el-option
            v-for="item in studentTypes"
            :key="item"
            :label="item"
            :value="item"
          />
        </el-select>
      </div>

      <div class="toolbar-right">
        <el-popover
          v-if="isAdmin"
          v-model:visible="modeOpen"
          placement="top-end"
          :width="200"
          trigger="click"
          popper-class="mode-popover"
        >
          <template #reference>
            <button class="mode-trigger" type="button" aria-label="实验模式">
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <path
                  d="M12 8.2a3.8 3.8 0 1 0 0 7.6 3.8 3.8 0 0 0 0-7.6Zm8 3.8-2.1-.7a6.3 6.3 0 0 0-.6-1.5l1-2-1.9-1.9-2 1a6.3 6.3 0 0 0-1.5-.6L12.2 4h-2.7l-.7 2.1a6.3 6.3 0 0 0-1.5.6l-2-1L3.4 7.6l1 2a6.3 6.3 0 0 0-.6 1.5L1.7 12v2.7l2.1.7c.1.5.3 1 .6 1.5l-1 2 1.9 1.9 2-1c.5.3 1 .5 1.5.6l.7 2.1h2.7l.7-2.1c.5-.1 1-.3 1.5-.6l2 1 1.9-1.9-1-2c.3-.5.5-1 .6-1.5l2.1-.7V12Z"
                  fill="none"
                  stroke="currentColor"
                  stroke-linejoin="round"
                  stroke-width="1.2"
                />
              </svg>
              <span v-if="mode !== 'AUTO'" class="mode-badge">{{ mode }}</span>
            </button>
          </template>
          <div class="mode-menu">
            <button
              v-for="option in modeOptions"
              :key="option"
              type="button"
              :class="{ active: mode === option, 'is-auto': option === 'AUTO' }"
              @click="selectMode(option)"
            >
              {{ modeLabel(option) }}
            </button>
          </div>
        </el-popover>

        <button
          class="send-button"
          :class="{ 'is-stop': streaming }"
          type="button"
          :disabled="!streaming && !modelValue.trim()"
          :aria-label="streaming ? '停止生成' : '发送'"
          @click="handlePrimaryAction"
        >
          <span v-if="streaming" class="stop-icon" aria-hidden="true"></span>
          <svg v-else viewBox="0 0 20 20" aria-hidden="true">
            <path
              d="M10 15.5v-11M5.8 8.6 10 4.4l4.2 4.2"
              fill="none"
              stroke="currentColor"
              stroke-linecap="round"
              stroke-linejoin="round"
              stroke-width="1.7"
            />
          </svg>
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.composer {
  width: 100%;
  padding: 12px 12px 10px 16px;
  background: var(--surface);
  border: 1px solid rgba(16, 24, 40, 0.09);
  border-radius: 20px;
  box-shadow: var(--shadow-card);
  transition:
    border-color var(--dur) var(--ease),
    box-shadow var(--dur-slow) var(--ease);
}

.composer:focus-within {
  border-color: rgba(30, 58, 95, 0.34);
  box-shadow:
    0 0 0 3px rgba(30, 58, 95, 0.075),
    0 0 0 7px rgba(30, 58, 95, 0.035),
    0 0 22px -10px rgba(30, 58, 95, 0.24),
    var(--shadow-float);
}

.composer.is-large {
  padding: 20px 18px 14px 22px;
  border-radius: 24px;
  box-shadow:
    0 1px 2px rgba(15, 23, 42, 0.04),
    0 20px 46px -20px rgba(30, 58, 95, 0.22);
}

.composer.is-large:focus-within {
  box-shadow:
    0 0 0 3px rgba(30, 58, 95, 0.075),
    0 0 0 8px rgba(30, 58, 95, 0.04),
    0 0 26px -10px rgba(30, 58, 95, 0.24),
    0 1px 2px rgba(15, 23, 42, 0.04),
    0 24px 54px -22px rgba(30, 58, 95, 0.3);
}

.composer-input {
  display: block;
  width: 100%;
  max-height: 220px;
  padding: 2px 2px 4px;
  overflow-y: auto;
  color: var(--ink);
  background: transparent;
  border: 0;
  outline: none;
  font-family: var(--font-sans);
  font-size: 15.5px;
  line-height: 1.78;
  resize: none;
}

.composer.is-large .composer-input {
  min-height: 72px;
  font-size: 17px;
  line-height: 1.8;
}

.composer-input::placeholder {
  color: var(--ink-muted);
}

.composer-toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  justify-content: space-between;
  padding-top: 10px;
}

.toolbar-left,
.toolbar-right {
  display: flex;
  gap: 6px;
  align-items: center;
}

.composer-select {
  flex: 0 0 auto;
  width: 130px;
}

.composer-select.is-grade {
  width: 118px;
}

.composer-select :deep(.el-select__wrapper) {
  min-height: 32px;
  height: 32px;
  padding: 0 10px 0 12px;
  color: var(--ink-faint);
  background: #f4f2ec;
  border: 1px solid transparent;
  border-radius: 999px;
  box-shadow: none;
  font-size: 13px;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.composer-select :deep(.el-select__wrapper:hover) {
  color: var(--ink-soft);
  background: #efece5;
  border-color: rgba(16, 24, 40, 0.06);
}

.composer-select :deep(.el-select__wrapper.is-focused) {
  border-color: rgba(30, 58, 95, 0.32);
  box-shadow: 0 0 0 3px rgba(30, 58, 95, 0.07);
}

.composer-select :deep(.el-select__selection) {
  min-width: 0;
}

.composer-select :deep(.el-select__placeholder),
.composer-select :deep(.el-select__selected-item) {
  min-width: 0;
  padding-right: 2px;
  overflow: hidden;
  color: var(--ink-faint);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.composer-select :deep(.el-select__caret) {
  color: var(--ink-muted);
  font-size: 12px;
}

.mode-trigger {
  position: relative;
  display: grid;
  width: 32px;
  height: 32px;
  padding: 0;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 9px;
  cursor: pointer;
  place-items: center;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.mode-trigger:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.mode-trigger svg {
  width: 17px;
  height: 17px;
}

.mode-badge {
  position: absolute;
  top: -3px;
  right: -7px;
  padding: 0 4px;
  color: var(--indigo);
  background: var(--indigo-soft);
  border: 1px solid rgba(30, 58, 95, 0.1);
  border-radius: 999px;
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 600;
  line-height: 13px;
}

.send-button {
  display: grid;
  width: 37px;
  height: 37px;
  padding: 0;
  color: #fff;
  background: linear-gradient(160deg, #31577f 0%, var(--indigo) 52%, #17304d 100%);
  border: 0;
  border-radius: 50%;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.18),
    0 5px 14px -6px rgba(30, 58, 95, 0.55);
  cursor: pointer;
  place-items: center;
  transition:
    box-shadow var(--dur) var(--ease),
    transform 280ms cubic-bezier(0.34, 1.56, 0.64, 1),
    opacity var(--dur) var(--ease),
    filter var(--dur) var(--ease);
}

.composer.is-large .send-button {
  width: 41px;
  height: 41px;
}

.send-button:hover:not(:disabled) {
  filter: saturate(1.08) brightness(1.04);
  transform: translateY(-2px) scale(1.04);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.22),
    0 10px 22px -8px rgba(30, 58, 95, 0.62);
}

.send-button:active:not(:disabled) {
  transition-duration: 90ms;
  transform: scale(0.93);
}

.send-button:disabled {
  cursor: not-allowed;
  box-shadow: none;
  filter: saturate(0.6);
  opacity: 0.32;
  transform: scale(0.92);
}

.send-button svg {
  width: 18px;
  height: 18px;
}

.send-button.is-stop {
  background: linear-gradient(160deg, #516274, #344256);
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.16),
    0 5px 14px -6px rgba(16, 24, 40, 0.4);
}

.stop-icon {
  width: 9px;
  height: 9px;
  background: #fff;
  border-radius: 2px;
}

@media (max-width: 520px) {
  .composer.is-large {
    padding: 14px 12px 11px 16px;
    border-radius: 20px;
  }

  .composer.is-large .composer-input {
    min-height: 54px;
    font-size: 15.5px;
  }

  .composer-select {
    width: 122px;
  }

  .composer-select.is-grade {
    width: 110px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .send-button,
  .send-button:disabled {
    transform: none;
  }

  .send-button:hover:not(:disabled) {
    transform: none;
  }
}
</style>

<style>
.mode-popover {
  padding: 6px !important;
  border-radius: 14px !important;
  box-shadow: var(--shadow-pop) !important;
}

.mode-menu {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 4px;
}

.mode-menu button {
  height: 34px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 9px;
  font-family: var(--font-mono);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.mode-menu button:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.mode-menu button.is-auto {
  grid-column: 1 / -1;
  font-family: var(--font-sans);
  font-size: 12.5px;
}

.mode-menu button.active {
  color: #fff;
  background: linear-gradient(160deg, #31577f, var(--indigo-deep));
  box-shadow: 0 4px 10px -6px rgba(30, 58, 95, 0.5);
}
</style>
