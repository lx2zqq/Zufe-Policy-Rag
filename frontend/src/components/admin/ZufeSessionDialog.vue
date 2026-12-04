<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import { updateZufeAuthSession } from '@/api/admin'
import { errorMessage } from '@/utils/display'

const JWC_NOTICE_URL =
  'https://jwc.zufe.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1026'
const MAX_SESSION_FILE_BYTES = 1_000_000

const props = defineProps<{
  modelValue: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [visible: boolean]
  updated: []
}>()

type ImportMode = 'cookie' | 'file'

const mode = ref<ImportMode>('cookie')
const cookieHeader = ref('')
const fileContent = ref('')
const fileName = ref('')
const saving = ref(false)
const sessionError = ref('')
const fileInput = ref<HTMLInputElement | null>(null)

const canSubmit = computed(() => {
  if (mode.value === 'cookie') {
    return Boolean(cookieHeader.value.trim())
  }
  return Boolean(fileContent.value.trim())
})

watch(
  () => props.modelValue,
  (visible) => {
    if (!visible) {
      return
    }
    mode.value = 'cookie'
    cookieHeader.value = ''
    fileContent.value = ''
    fileName.value = ''
    sessionError.value = ''
  },
)

function handleVisibleChange(visible: boolean): void {
  if (!visible && saving.value) {
    return
  }
  emit('update:modelValue', visible)
}

function close(): void {
  handleVisibleChange(false)
}

function chooseFile(): void {
  fileInput.value?.click()
}

async function handleFileChange(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) {
    return
  }
  sessionError.value = ''
  if (file.size > MAX_SESSION_FILE_BYTES) {
    sessionError.value = '会话文件不得超过 1 MB'
    return
  }
  try {
    fileContent.value = await file.text()
    fileName.value = file.name
  } catch {
    sessionError.value = '会话文件读取失败，请重新选择'
  }
}

function parseStorageState(): Record<string, unknown> | null {
  try {
    const parsed: unknown = JSON.parse(fileContent.value)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      sessionError.value = '会话文件内容不是有效的 JSON 对象'
      return null
    }
    return parsed as Record<string, unknown>
  } catch {
    sessionError.value = '会话文件不是有效的 JSON，请确认选择了 zufe_state.json'
    return null
  }
}

async function submit(): Promise<void> {
  if (saving.value) {
    return
  }
  sessionError.value = ''
  if (mode.value === 'cookie') {
    const cookie = cookieHeader.value.trim()
    if (!cookie) {
      sessionError.value = '请粘贴教务处请求头中的 Cookie'
      return
    }
    await saveSession({ cookie_header: cookie })
    return
  }

  if (!fileContent.value.trim()) {
    sessionError.value = '请选择 zufe_state.json 会话文件'
    return
  }
  const storageState = parseStorageState()
  if (!storageState) {
    return
  }
  await saveSession({ storage_state: storageState })
}

async function saveSession(
  payload: Parameters<typeof updateZufeAuthSession>[0],
): Promise<void> {
  saving.value = true
  try {
    const response = await updateZufeAuthSession(payload)
    ElMessage.success(response.message || '教务处登录会话已更新')
    emit('updated')
    emit('update:modelValue', false)
  } catch (error) {
    sessionError.value = errorMessage(error, '登录会话验证或保存失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="更新教务处登录会话"
    width="min(560px, 94vw)"
    append-to-body
    class="admin-dialog"
    :close-on-click-modal="!saving"
    :close-on-press-escape="!saving"
    :show-close="!saving"
    @update:model-value="handleVisibleChange"
  >
    <div class="session-dialog">
      <p class="session-intro">
        校内通知栏目需要教务处登录态。可先在浏览器完成登录，再把会话导入这里；公开栏目同步不受影响。
      </p>

      <a
        class="portal-link"
        :href="JWC_NOTICE_URL"
        target="_blank"
        rel="noopener noreferrer"
      >
        前往教务处校内通知页 ↗
      </a>

      <div class="method-switch" role="tablist" aria-label="会话导入方式">
        <button
          type="button"
          role="tab"
          :aria-selected="mode === 'cookie'"
          :class="{ active: mode === 'cookie' }"
          @click="mode = 'cookie'"
        >
          粘贴 Cookie
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="mode === 'file'"
          :class="{ active: mode === 'file' }"
          @click="mode = 'file'"
        >
          上传会话文件
        </button>
      </div>

      <div v-if="mode === 'cookie'" class="session-field">
        <span class="field-label">Cookie 请求头</span>
        <el-input
          v-model="cookieHeader"
          type="textarea"
          :rows="6"
          resize="none"
          placeholder="JSESSIONID=...; route=..."
        />
        <p class="field-hint">
          在浏览器开发者工具 Network 面板打开任一 jwc.zufe.edu.cn 请求，复制
          Request Headers 中的 Cookie 整行粘贴到此处。
        </p>
      </div>

      <div v-else class="session-field">
        <span class="field-label">会话文件</span>
        <div class="file-picker">
          <input
            ref="fileInput"
            class="sr-only"
            type="file"
            accept=".json,application/json"
            @change="handleFileChange"
          />
          <el-button size="small" @click="chooseFile">选择会话文件</el-button>
          <span class="file-name" :class="{ 'is-empty': !fileName }">
            {{ fileName || '未选择文件' }}
          </span>
        </div>
        <p class="field-hint">
          选择通过本地登录流程生成的 <code>zufe_state.json</code>，文件内容仅在验证时提交给后端。
        </p>
      </div>

      <p v-if="sessionError" class="submit-error">{{ sessionError }}</p>

      <details class="cli-details">
        <summary>本地开发命令行方式</summary>
        <p>在项目根目录执行以下命令，按提示完成网页登录：</p>
        <code>python -m app.cli login-zufe</code>
      </details>
    </div>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="saving" @click="close">取消</el-button>
        <el-button
          type="primary"
          :loading="saving"
          :disabled="!canSubmit"
          @click="submit"
        >
          验证并保存
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.session-dialog {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.session-intro {
  margin: 0;
  color: var(--ink-faint);
  font-size: 13px;
  line-height: 1.7;
}

.portal-link {
  align-self: flex-start;
  padding: 5px 12px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.12);
  border-radius: 999px;
  font-size: 12.5px;
  font-weight: 500;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.portal-link:hover {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
}

.method-switch {
  display: flex;
  gap: 2px;
  width: fit-content;
  padding: 3px;
  background: rgba(16, 24, 40, 0.045);
  border-radius: 999px;
  box-shadow:
    inset 0 1px 2px rgba(16, 24, 40, 0.06),
    inset 0 0 0 1px rgba(16, 24, 40, 0.03);
}

.method-switch button {
  padding: 5px 14px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.method-switch button:hover {
  color: var(--ink-soft);
}

.method-switch button.active {
  color: var(--ink);
  background: var(--surface);
  box-shadow:
    inset 0 1px 0 #fff,
    0 1px 2px rgba(15, 23, 42, 0.06),
    0 4px 9px -5px rgba(30, 58, 95, 0.24);
  font-weight: 600;
}

.session-field {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.field-label {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 500;
}

.field-hint {
  margin: 0;
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.65;
}

.field-hint code {
  padding: 1px 5px;
  color: var(--ink-soft);
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 5px;
  font-family: var(--font-mono);
  font-size: 11.5px;
}

.file-picker {
  display: flex;
  flex-wrap: wrap;
  gap: 9px;
  align-items: center;
}

.file-name {
  min-width: 0;
  overflow: hidden;
  color: var(--ink-soft);
  font-family: var(--font-mono);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-name.is-empty {
  color: var(--ink-muted);
}

.submit-error {
  margin: 0;
  color: var(--cinnabar);
  font-size: 13px;
  line-height: 1.6;
}

.cli-details {
  padding-top: 10px;
  border-top: 1px dashed var(--line);
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.7;
}

.cli-details summary {
  width: fit-content;
  color: var(--ink-faint);
  cursor: pointer;
  user-select: none;
}

.cli-details p {
  margin: 6px 0;
}

.cli-details code {
  display: inline-block;
  padding: 3px 8px;
  color: var(--ink-soft);
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 7px;
  font-family: var(--font-mono);
  font-size: 12px;
}

.dialog-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
