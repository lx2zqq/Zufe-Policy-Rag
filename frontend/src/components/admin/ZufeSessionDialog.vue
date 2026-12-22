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

const cookieHeader = ref('')
const fileContent = ref('')
const fileName = ref('')
const saving = ref(false)
const cookieError = ref('')
const fileError = ref('')
const fileInput = ref<HTMLInputElement | null>(null)

const canSubmit = computed(() => Boolean(cookieHeader.value.trim()))

watch(
  () => props.modelValue,
  (visible) => {
    if (!visible) {
      return
    }
    cookieHeader.value = ''
    fileContent.value = ''
    fileName.value = ''
    cookieError.value = ''
    fileError.value = ''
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
  fileError.value = ''
  if (file.size > MAX_SESSION_FILE_BYTES) {
    fileContent.value = ''
    fileName.value = ''
    fileError.value = '文件不得超过 1 MB'
    return
  }
  try {
    fileContent.value = await file.text()
    fileName.value = file.name
  } catch {
    fileContent.value = ''
    fileName.value = ''
    fileError.value = '文件读取失败，请重新选择'
  }
}

function parseStorageState(): Record<string, unknown> | null {
  try {
    const parsed: unknown = JSON.parse(fileContent.value)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      fileError.value = '文件内容格式不正确，请确认选择了正确的登录状态文件'
      return null
    }
    return parsed as Record<string, unknown>
  } catch {
    fileError.value = '文件内容不是有效的登录状态文件，请重新选择'
    return null
  }
}

async function submitCookie(): Promise<void> {
  if (saving.value) {
    return
  }
  cookieError.value = ''
  const credential = cookieHeader.value.trim()
  if (!credential) {
    cookieError.value = '请粘贴从浏览器复制的教务处登录凭证'
    return
  }
  await saveSession({ cookie_header: credential }, 'cookie')
}

async function submitFile(): Promise<void> {
  if (saving.value) {
    return
  }
  fileError.value = ''
  if (!fileContent.value.trim()) {
    fileError.value = '请先选择需要导入的文件'
    return
  }
  const storageState = parseStorageState()
  if (!storageState) {
    return
  }
  await saveSession({ storage_state: storageState }, 'file')
}

async function saveSession(
  payload: Parameters<typeof updateZufeAuthSession>[0],
  source: 'cookie' | 'file',
): Promise<void> {
  saving.value = true
  try {
    const response = await updateZufeAuthSession(payload)
    ElMessage.success(response.message || '教务处登录凭证已保存')
    emit('updated')
    emit('update:modelValue', false)
  } catch (error) {
    const message = errorMessage(error, '登录凭证验证或保存失败，请稍后重试')
    if (source === 'file') {
      fileError.value = message
    } else {
      cookieError.value = message
    }
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="登录教务处以同步校内通知"
    width="min(600px, 94vw)"
    append-to-body
    class="admin-dialog"
    :close-on-click-modal="!saving"
    :close-on-press-escape="!saving"
    :show-close="!saving"
    @update:model-value="handleVisibleChange"
  >
    <div class="session-dialog">
      <p class="session-intro">
        校内通知需要登录教务处账号后才能同步，公开栏目同步不受影响。
      </p>

      <ol class="session-steps">
        <li>
          <span class="step-index" aria-hidden="true">1</span>
          <p>点击下方按钮前往教务处网页完成登录。</p>
        </li>
        <li>
          <span class="step-index" aria-hidden="true">2</span>
          <p>按下方展开指引复制浏览器中的登录凭证。</p>
        </li>
        <li>
          <span class="step-index" aria-hidden="true">3</span>
          <p>粘贴到输入框并点击验证保存。</p>
        </li>
      </ol>

      <a
        class="portal-link"
        :href="JWC_NOTICE_URL"
        target="_blank"
        rel="noopener noreferrer"
      >
        前往教务处网页登录 ↗
      </a>

      <div class="session-field">
        <span class="field-label">教务处登录凭证</span>
        <el-input
          v-model="cookieHeader"
          type="textarea"
          :rows="5"
          resize="none"
          placeholder="粘贴从浏览器复制的教务处登录凭证"
        />
        <p v-if="cookieError" class="submit-error">{{ cookieError }}</p>
      </div>

      <details class="guide-details">
        <summary>如何获取登录凭证？</summary>
        <ol class="guide-steps">
          <li>先在上方打开教务处网页并完成登录，停留在任意一条校内通知页面。</li>
          <li>按键盘上的 F12 键打开浏览器开发者工具（部分笔记本需同时按 Fn + F12）。</li>
          <li>在工具顶部找到并点击「网络」（Network）标签；如果没看到，可在「更多工具」中打开。</li>
          <li>刷新当前网页，或重新点击一条校内通知，左侧会出现多条请求记录。</li>
          <li>点击其中任意一条请求，在右侧找到「标头」（Headers）→「请求标头」（Request Headers）。</li>
          <li>找到名为 Cookie 的一行，完整复制它后面的全部内容，再粘贴到上方输入框。</li>
        </ol>
        <p class="guide-tip">
          登录凭证相当于临时通行证，请勿转发给他人；复制完成后可以关闭浏览器开发者工具。
        </p>
      </details>

      <details class="tech-details">
        <summary>技术人员导入方式</summary>
        <p class="tech-note">
          以下方式仅供技术人员使用，普通管理员优先按上方 3 步操作。
        </p>

        <div class="tech-block">
          <span class="field-label">上传登录状态文件（zufe_state.json）</span>
          <div class="file-picker">
            <input
              ref="fileInput"
              class="sr-only"
              type="file"
              accept=".json,application/json"
              @change="handleFileChange"
            />
            <el-button size="small" @click="chooseFile">选择文件</el-button>
            <span class="file-name" :class="{ 'is-empty': !fileName }">
              {{ fileName || '未选择文件' }}
            </span>
            <el-button
              size="small"
              type="primary"
              plain
              :loading="saving"
              :disabled="!fileContent.trim() || saving"
              @click="submitFile"
            >
              验证并导入
            </el-button>
          </div>
          <p class="field-hint">
            选择通过本地命令生成的 zufe_state.json，文件内容仅用于验证并保存登录状态。
          </p>
          <p v-if="fileError" class="submit-error">{{ fileError }}</p>
        </div>

        <div class="tech-block">
          <span class="field-label">本地命令行登录</span>
          <p class="field-hint">在项目根目录执行以下命令，按提示完成网页登录后会自动生成登录状态文件：</p>
          <code>python -m app.cli login-zufe</code>
        </div>
      </details>
    </div>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="saving" @click="close">取消</el-button>
        <el-button
          type="primary"
          :loading="saving"
          :disabled="!canSubmit"
          @click="submitCookie"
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

.session-steps {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 0;
  margin: 0;
  list-style: none;
}

.session-steps li {
  display: flex;
  gap: 9px;
  align-items: flex-start;
  padding: 9px 11px;
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.session-steps p {
  margin: 0;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.65;
}

.step-index {
  display: grid;
  flex: 0 0 auto;
  width: 21px;
  height: 21px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.12);
  border-radius: 50%;
  font-family: var(--font-mono);
  font-size: 11.5px;
  font-weight: 600;
  place-items: center;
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

.session-field {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.field-label {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 600;
}

.field-hint {
  margin: 0;
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.65;
}

.guide-details,
.tech-details {
  padding: 10px 12px;
  color: var(--ink-muted);
  background: rgba(15, 23, 42, 0.02);
  border: 1px solid var(--line);
  border-radius: 10px;
  font-size: 12px;
  line-height: 1.7;
}

.tech-details {
  padding-top: 9px;
  border-style: dashed;
}

.guide-details summary,
.tech-details summary {
  width: fit-content;
  color: var(--indigo);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  user-select: none;
}

.tech-details summary {
  color: var(--ink-faint);
}

.guide-steps {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding-left: 18px;
  margin: 9px 0 0;
}

.guide-tip {
  padding-top: 7px;
  margin: 8px 0 0;
  border-top: 1px dashed var(--line);
  color: var(--ink-muted);
  font-size: 12px;
}

.tech-note {
  margin: 8px 0 0;
  color: var(--ink-faint);
  font-size: 12px;
}

.tech-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-top: 10px;
  margin-top: 10px;
  border-top: 1px dashed var(--line);
}

.tech-block .field-label {
  font-size: 12.5px;
  font-weight: 500;
}

.file-picker {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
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

.tech-block code {
  align-self: flex-start;
  display: inline-block;
  padding: 3px 8px;
  color: var(--ink-soft);
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 7px;
  font-family: var(--font-mono);
  font-size: 12px;
}

.submit-error {
  margin: 0;
  color: var(--cinnabar);
  font-size: 12.5px;
  line-height: 1.6;
}

.dialog-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
