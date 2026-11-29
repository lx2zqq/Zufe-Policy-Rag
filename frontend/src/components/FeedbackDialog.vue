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
  emit('update:modelValue', false)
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
    ElMessage.success('反馈已提交，管理员会在核验后处理')
    emit('submitted')
    close()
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
    title="反馈回答问题"
    width="470px"
    append-to-body
    class="feedback-dialog"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <p class="dialog-intro">
      反馈会关联到本条问答记录，并进入管理端核验队列。请尽量说明具体问题。
    </p>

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
          {{ ISSUE_TAG_LABELS[tag] }}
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
        placeholder="例如：引用了已废止版本，或漏掉了办事材料"
      />
    </div>

    <p v-if="submitError" class="submit-error">{{ submitError }}</p>

    <template #footer>
      <div class="dialog-footer">
        <el-button @click="close">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="submit">提交反馈</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.dialog-intro {
  margin: 0 0 18px;
  color: var(--ink-faint);
  font-size: 11px;
  line-height: 1.8;
}

.form-field {
  margin-bottom: 18px;
}

.field-label {
  display: block;
  margin-bottom: 8px;
  color: var(--ink-faint);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.1em;
}

.tag-options {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.tag-option {
  padding: 6px 10px;
  color: var(--ink-soft);
  background: var(--surface-strong);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 10px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    border-color 0.18s ease,
    background-color 0.18s ease;
}

.tag-option:hover {
  border-color: var(--cinnabar-soft);
}

.tag-option.active {
  color: var(--surface-strong);
  background: var(--cinnabar);
  border-color: var(--cinnabar);
}

.submit-error {
  margin: 0;
  color: var(--cinnabar);
  font-size: 10px;
}

.dialog-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

:deep(.el-dialog) {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 3px;
}

:deep(.el-dialog__title) {
  font-family: var(--font-display);
  font-size: 19px;
  color: var(--ink);
}
</style>
