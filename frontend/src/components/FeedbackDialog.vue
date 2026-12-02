<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { ref, watch } from 'vue'

import { createFeedback } from '@/api/feedback'
import type { IssueTag } from '@/api/feedback'
import { ISSUE_TAG_LABELS, errorMessage } from '@/utils/display'

const props = defineProps<{
  modelValue: boolean
  recordId: number | null
}>()

const emit = defineEmits<{
  'update:modelValue': [visible: boolean]
  submitted: []
}>()

const issueTag = ref<IssueTag>('other')
const comment = ref('')
const submitting = ref(false)
const submitError = ref('')

const issueTags: IssueTag[] = [
  'wrong_version',
  'missing_citation',
  'outdated_notice',
  'hallucination',
  'other',
]

watch(
  () => props.modelValue,
  (visible) => {
    if (visible) {
      issueTag.value = 'other'
      comment.value = ''
      submitError.value = ''
    }
  },
)

function close(): void {
  if (submitting.value) {
    return
  }
  emit('update:modelValue', false)
}

function handleVisibleChange(visible: boolean): void {
  if (!visible && submitting.value) {
    return
  }
  emit('update:modelValue', visible)
}

async function submit(): Promise<void> {
  if (!props.recordId || submitting.value) {
    return
  }
  submitting.value = true
  submitError.value = ''
  try {
    await createFeedback({
      qa_record_id: props.recordId,
      rating: 'unhelpful',
      issue_tag: issueTag.value,
      comment: comment.value.trim() || null,
    })
    ElMessage.success('反馈已提交')
    emit('submitted')
    // 提交成功时 submitting 仍为 true，直接关闭而不走带锁的 close()。
    emit('update:modelValue', false)
  } catch (error) {
    submitError.value = errorMessage(error, '反馈提交失败，请稍后重试')
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="反馈"
    width="440px"
    append-to-body
    class="feedback-dialog"
    :close-on-click-modal="!submitting"
    :close-on-press-escape="!submitting"
    :show-close="!submitting"
    @update:model-value="handleVisibleChange"
  >
    <div class="feedback-form">
      <div class="form-field">
        <span class="field-label">问题类型</span>
        <div class="tag-options">
          <button
            v-for="tag in issueTags"
            :key="tag"
            type="button"
            class="tag-option"
            :class="{ active: issueTag === tag }"
            @click="issueTag = tag"
          >
            {{ ISSUE_TAG_LABELS[tag] ?? tag }}
          </button>
        </div>
      </div>

      <div class="form-field">
        <span class="field-label">补充说明</span>
        <el-input
          v-model="comment"
          type="textarea"
          :rows="4"
          maxlength="2000"
          show-word-limit
          resize="none"
          placeholder="具体问题，可留空"
        />
      </div>

      <p v-if="submitError" class="submit-error">{{ submitError }}</p>
    </div>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="submitting" @click="close">取消</el-button>
        <el-button
          type="primary"
          :loading="submitting"
          :disabled="!recordId"
          @click="submit"
        >
          提交
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.feedback-form {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.field-label {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 500;
}

.tag-options {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.tag-option {
  padding: 5px 10px;
  color: var(--ink-soft);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.tag-option:hover {
  border-color: var(--line-strong);
}

.tag-option.active {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
}

.submit-error {
  margin: 0;
  color: var(--cinnabar);
  font-size: 13px;
}

.dialog-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
