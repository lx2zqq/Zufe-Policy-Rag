<script setup lang="ts">
import { nextTick, onMounted, ref, watch } from 'vue'

import type { QaMode } from '@/api/qa'

const props = defineProps<{
  modelValue: string
  grade: string
  studentType: string
  mode: QaMode
  streaming: boolean
  grades: string[]
  studentTypes: string[]
  large?: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: string]
  'update:grade': [value: string]
  'update:studentType': [value: string]
  'update:mode': [value: QaMode]
  send: []
  stop: []
}>()

const modeOptions: QaMode[] = ['G3', 'G2', 'G1', 'G0']
const textareaRef = ref<HTMLTextAreaElement | null>(null)
const modeOpen = ref(false)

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

function handleInput(event: Event): void {
  const target = event.target as HTMLTextAreaElement
  emit('update:modelValue', target.value)
  resizeTextarea()
}

function handleKeydown(event: KeyboardEvent): void {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    if (!props.streaming) {
      emit('send')
    }
  }
}

function handleGradeChange(event: Event): void {
  emit('update:grade', (event.target as HTMLSelectElement).value)
}

function handleStudentTypeChange(event: Event): void {
  emit('update:studentType', (event.target as HTMLSelectElement).value)
}

function selectMode(mode: QaMode): void {
  emit('update:mode', mode)
  modeOpen.value = false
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
        <label class="pill-select">
          <span class="sr-only">年级</span>
          <select :value="grade" aria-label="年级" @change="handleGradeChange">
            <option value="">年级</option>
            <option v-for="item in grades" :key="item" :value="item">
              {{ item }}级
            </option>
          </select>
          <svg viewBox="0 0 12 12" aria-hidden="true">
            <path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.2" />
          </svg>
        </label>

        <label class="pill-select">
          <span class="sr-only">学生类别</span>
          <select
            :value="studentType"
            aria-label="学生类别"
            @change="handleStudentTypeChange"
          >
            <option v-for="item in studentTypes" :key="item" :value="item">
              {{ item }}
            </option>
          </select>
          <svg viewBox="0 0 12 12" aria-hidden="true">
            <path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.2" />
          </svg>
        </label>
      </div>

      <div class="toolbar-right">
        <el-popover
          v-model:visible="modeOpen"
          placement="top-end"
          :width="168"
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
              <span v-if="mode !== 'G3'" class="mode-badge">{{ mode }}</span>
            </button>
          </template>
          <div class="mode-menu">
            <button
              v-for="option in modeOptions"
              :key="option"
              type="button"
              :class="{ active: mode === option }"
              @click="selectMode(option)"
            >
              {{ option }}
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
  padding: 10px 10px 8px 14px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 18px;
  box-shadow: 0 10px 30px rgba(15, 23, 42, 0.05);
  transition:
    border-color 0.2s ease,
    box-shadow 0.2s ease;
}

.composer:focus-within {
  border-color: rgba(30, 58, 95, 0.28);
  box-shadow: 0 12px 36px rgba(15, 23, 42, 0.08);
}

.composer.is-large {
  padding: 16px 14px 12px 18px;
  border-radius: 22px;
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
  font-size: 15px;
  line-height: 1.7;
  resize: none;
}

.composer.is-large .composer-input {
  min-height: 68px;
  font-size: 16px;
  line-height: 1.75;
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
  padding-top: 8px;
}

.toolbar-left,
.toolbar-right {
  display: flex;
  gap: 6px;
  align-items: center;
}

.pill-select {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.pill-select select {
  height: 28px;
  padding: 0 22px 0 10px;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border: 0;
  border-radius: 999px;
  outline: none;
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
  appearance: none;
}

.pill-select select:hover {
  color: var(--ink-soft);
  background: var(--surface-hover);
}

.pill-select svg {
  position: absolute;
  right: 8px;
  width: 10px;
  height: 10px;
  color: var(--ink-muted);
  pointer-events: none;
}

.mode-trigger {
  position: relative;
  display: grid;
  width: 30px;
  height: 30px;
  padding: 0;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 8px;
  cursor: pointer;
  place-items: center;
  transition:
    color 0.18s ease,
    background-color 0.18s ease;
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
  right: -8px;
  padding: 0 4px;
  color: var(--indigo);
  background: var(--indigo-soft);
  border-radius: 999px;
  font-size: 8px;
  font-weight: 700;
  line-height: 13px;
}

.send-button {
  display: grid;
  width: 34px;
  height: 34px;
  padding: 0;
  color: #fff;
  background: var(--indigo);
  border: 0;
  border-radius: 50%;
  cursor: pointer;
  place-items: center;
  transition:
    background-color 0.18s ease,
    opacity 0.18s ease;
}

.send-button:hover:not(:disabled) {
  background: var(--indigo-deep);
}

.send-button:disabled {
  cursor: not-allowed;
  opacity: 0.3;
}

.send-button svg {
  width: 18px;
  height: 18px;
}

.send-button.is-stop {
  background: var(--ink-soft);
}

.stop-icon {
  width: 9px;
  height: 9px;
  background: #fff;
  border-radius: 2px;
}

@media (max-width: 520px) {
  .composer.is-large {
    padding: 12px 10px 10px 14px;
  }

  .composer.is-large .composer-input {
    min-height: 52px;
    font-size: 15px;
  }

  .pill-select select {
    padding: 0 20px 0 8px;
    font-size: 10.5px;
  }
}
</style>

<style>
.mode-popover {
  padding: 6px !important;
}

.mode-menu {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 4px;
}

.mode-menu button {
  height: 32px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 8px;
  font-family: Georgia, serif;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition:
    color 0.18s ease,
    background-color 0.18s ease;
}

.mode-menu button:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.mode-menu button.active {
  color: #fff;
  background: var(--indigo);
}
</style>
