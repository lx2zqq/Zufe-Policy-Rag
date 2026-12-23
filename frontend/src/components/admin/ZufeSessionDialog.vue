<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { updateZufeAuthSession } from '@/api/admin'
import { errorMessage } from '@/utils/display'

const JWC_NOTICE_URL =
  'https://jwc.zufe.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1026'
const MAX_SESSION_FILE_BYTES = 1_000_000
const EXTENSION_CHANNEL = 'zufe-auth-helper'
const EXTENSION_PING_TIMEOUT_MS = 300
const EXTENSION_FETCH_TIMEOUT_MS = 5000

interface ExtensionMessage {
  channel?: unknown
  type?: unknown
  requestId?: unknown
  ok?: unknown
  storageState?: unknown
  error?: unknown
}

interface PendingExtensionRequest {
  resolve: (message: ExtensionMessage | null) => void
  timer: number
}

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
const extensionError = ref('')
const extensionDetected = ref<boolean | null>(null)
const fetchingFromExtension = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
const pendingExtensionRequests = new Map<string, PendingExtensionRequest>()
let detectSequence = 0

const canSubmit = computed(() => Boolean(cookieHeader.value.trim()))
const busy = computed(() => saving.value || fetchingFromExtension.value)

function createRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(36).slice(2)}`
}

function settlePendingRequest(
  requestId: string,
  message: ExtensionMessage | null,
): void {
  const pending = pendingExtensionRequests.get(requestId)
  if (!pending) {
    return
  }
  pendingExtensionRequests.delete(requestId)
  window.clearTimeout(pending.timer)
  pending.resolve(message)
}

function handleExtensionMessage(event: MessageEvent): void {
  if (event.source !== window || event.origin !== window.location.origin) {
    return
  }
  const data = event.data as ExtensionMessage | null
  if (!data || typeof data !== 'object') {
    return
  }
  if (data.channel !== EXTENSION_CHANNEL || typeof data.requestId !== 'string') {
    return
  }
  // 页面自身发出的请求消息同样会命中 window message 事件，仅扩展响应才结算。
  if (data.type !== 'PONG' && data.type !== 'ZUFE_COOKIES_RESULT') {
    return
  }
  settlePendingRequest(data.requestId, data)
}

function requestExtension(
  type: 'PING' | 'REQUEST_ZUFE_COOKIES',
  timeoutMs: number,
): Promise<ExtensionMessage | null> {
  return new Promise((resolve) => {
    const requestId = createRequestId()
    const timer = window.setTimeout(() => {
      pendingExtensionRequests.delete(requestId)
      resolve(null)
    }, timeoutMs)
    pendingExtensionRequests.set(requestId, { resolve, timer })
    window.postMessage(
      { channel: EXTENSION_CHANNEL, type, requestId },
      window.location.origin,
    )
  })
}

async function detectExtension(): Promise<void> {
  if (!props.modelValue) {
    return
  }
  const sequence = ++detectSequence
  extensionDetected.value = null
  extensionError.value = ''
  const response = await requestExtension('PING', EXTENSION_PING_TIMEOUT_MS)
  if (sequence !== detectSequence) {
    return
  }
  extensionDetected.value = response?.type === 'PONG'
}

async function retryDetect(): Promise<void> {
  await detectExtension()
}

onMounted(() => {
  window.addEventListener('message', handleExtensionMessage)
})

onBeforeUnmount(() => {
  window.removeEventListener('message', handleExtensionMessage)
  for (const requestId of [...pendingExtensionRequests.keys()]) {
    settlePendingRequest(requestId, null)
  }
})

watch(
  () => props.modelValue,
  (visible) => {
    if (!visible) {
      detectSequence += 1
      return
    }
    cookieHeader.value = ''
    fileContent.value = ''
    fileName.value = ''
    cookieError.value = ''
    fileError.value = ''
    extensionError.value = ''
    extensionDetected.value = null
    fetchingFromExtension.value = false
    void detectExtension()
  },
)

function handleVisibleChange(visible: boolean): void {
  if (!visible && busy.value) {
    return
  }
  emit('update:modelValue', visible)
}

function close(): void {
  handleVisibleChange(false)
}

function chooseFile(): void {
  if (busy.value) {
    return
  }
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
  if (busy.value) {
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
  if (busy.value) {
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

async function fetchAndSaveFromExtension(): Promise<void> {
  if (busy.value) {
    return
  }
  extensionError.value = ''
  fetchingFromExtension.value = true
  try {
    const response = await requestExtension(
      'REQUEST_ZUFE_COOKIES',
      EXTENSION_FETCH_TIMEOUT_MS,
    )
    if (!response) {
      extensionError.value = '扩展未响应，请确认已刷新当前页面后重试'
      extensionDetected.value = false
      return
    }
    if (response.type !== 'ZUFE_COOKIES_RESULT') {
      extensionError.value = '扩展返回了未知响应，请刷新页面后重试'
      return
    }
    if (response.ok !== true) {
      extensionError.value =
        typeof response.error === 'string' && response.error.trim()
          ? response.error
          : '请先在浏览器中登录教务处网页'
      return
    }
    const storageState = response.storageState
    if (
      !storageState ||
      typeof storageState !== 'object' ||
      Array.isArray(storageState)
    ) {
      extensionError.value = '扩展返回的登录凭证格式不正确，请刷新页面后重试'
      return
    }
    await saveSession(
      { storage_state: storageState as Record<string, unknown> },
      'extension',
    )
  } finally {
    fetchingFromExtension.value = false
  }
}

async function saveSession(
  payload: Parameters<typeof updateZufeAuthSession>[0],
  source: 'extension' | 'cookie' | 'file',
): Promise<void> {
  if (saving.value) {
    return
  }
  saving.value = true
  try {
    const response = await updateZufeAuthSession(payload)
    ElMessage.success(response.message || '教务处登录凭证已保存')
    emit('updated')
    emit('update:modelValue', false)
  } catch (error) {
    const message = errorMessage(error, '登录凭证验证或保存失败，请稍后重试')
    if (source === 'extension') {
      extensionError.value = message
    } else if (source === 'file') {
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
    width="min(620px, 94vw)"
    append-to-body
    class="admin-dialog"
    :close-on-click-modal="!busy"
    :close-on-press-escape="!busy"
    :show-close="!busy"
    @update:model-value="handleVisibleChange"
  >
    <div class="session-dialog">
      <p class="session-intro">
        校内通知需要登录教务处账号后才能同步，公开栏目同步不受影响。
      </p>

      <ol class="session-steps">
        <li>
          <span class="step-index" aria-hidden="true">1</span>
          <div class="step-body">
            <p>点击下方按钮前往教务处网页，完成统一身份认证并停留在任意校内通知页面。</p>
            <a
              class="portal-link"
              :href="JWC_NOTICE_URL"
              target="_blank"
              rel="noopener noreferrer"
            >
              前往教务处网页登录 ↗
            </a>
          </div>
        </li>
        <li>
          <span class="step-index" aria-hidden="true">2</span>
          <div class="step-body">
            <p>回到本弹窗，一键获取浏览器中的登录凭证并自动保存。</p>

            <div v-if="extensionDetected === null" class="extension-state">
              正在检测本地登录助手…
            </div>
            <template v-else-if="extensionDetected">
              <el-button
                type="primary"
                class="extension-action"
                :loading="fetchingFromExtension"
                :disabled="busy"
                @click="fetchAndSaveFromExtension"
              >
                {{
                  fetchingFromExtension ? '正在获取并保存…' : '一键获取并保存登录凭证'
                }}
              </el-button>
              <p v-if="extensionError" class="submit-error">{{ extensionError }}</p>
            </template>
            <template v-else>
              <div class="extension-guide">
                <p class="extension-guide-title">未检测到本地登录助手，请先加载浏览器扩展：</p>
                <ol class="extension-guide-steps">
                  <li>
                    打开 <code>chrome://extensions</code>（Edge 为
                    <code>edge://extensions</code>），开启右上角「开发者模式」。
                  </li>
                  <li>
                    点击「加载已解压的扩展程序」，选择项目中的
                    <code>browser-extension/zufe-auth-helper</code> 文件夹。
                  </li>
                  <li>刷新本页面后回到弹窗，点击下方「重新检测扩展」。</li>
                </ol>
                <el-button size="small" plain @click="retryDetect">
                  重新检测扩展
                </el-button>
              </div>
              <p v-if="extensionError" class="submit-error">{{ extensionError }}</p>
            </template>
          </div>
        </li>
      </ol>

      <details class="manual-details">
        <summary>未安装扩展？手动导入</summary>
        <div class="manual-body">
          <div class="session-field">
            <span class="field-label">教务处登录凭证（Cookie 或「复制为 cURL」内容）</span>
            <el-input
              v-model="cookieHeader"
              type="textarea"
              :rows="4"
              resize="none"
              placeholder="粘贴 Cookie 请求头，或浏览器 Network 中「复制为 cURL (bash)」的完整内容"
            />
            <div class="manual-actions">
              <el-button
                size="small"
                type="primary"
                plain
                :loading="saving"
                :disabled="!canSubmit || busy"
                @click="submitCookie"
              >
                验证并保存
              </el-button>
            </div>
            <p v-if="cookieError" class="submit-error">{{ cookieError }}</p>
          </div>

          <details class="guide-details">
            <summary>如何手动获取登录凭证？</summary>
            <ol class="guide-steps">
              <li>先在上方打开教务处网页并完成登录，停留在任意一条校内通知页面。</li>
              <li>
                按键盘上的 F12 键打开浏览器开发者工具（部分笔记本需同时按 Fn + F12），切换到「网络」（Network）标签。
              </li>
              <li>刷新当前网页，或重新点击一条校内通知，左侧会出现多条请求记录。</li>
              <li>
                右键其中任意一条请求，选择「复制」→「复制为 cURL (bash)」；也可在「标头」→「请求标头」中找到 Cookie 一行并完整复制内容。
              </li>
              <li>将复制内容粘贴到上方输入框，再点击「验证并保存」。</li>
            </ol>
            <p class="guide-tip">
              登录凭证相当于临时通行证，请勿转发给他人；复制完成后可以关闭浏览器开发者工具。
            </p>
          </details>

          <details class="tech-details">
            <summary>技术人员：上传登录状态文件 / 本地命令行</summary>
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
                <el-button size="small" :disabled="busy" @click="chooseFile">
                  选择文件
                </el-button>
                <span class="file-name" :class="{ 'is-empty': !fileName }">
                  {{ fileName || '未选择文件' }}
                </span>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  :loading="saving"
                  :disabled="!fileContent.trim() || busy"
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
              <p class="field-hint">
                在项目根目录执行以下命令，按提示完成网页登录后会自动生成登录状态文件：
              </p>
              <code>python -m app.cli login-zufe</code>
            </div>
          </details>
        </div>
      </details>
    </div>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="busy" @click="close">关闭</el-button>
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

.step-body {
  display: flex;
  flex: 1 1 auto;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
  min-width: 0;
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

.extension-state {
  color: var(--ink-muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.extension-action {
  min-height: 34px;
  padding: 0 16px;
  font-size: 13px;
}

.extension-guide {
  display: flex;
  flex-direction: column;
  gap: 8px;
  align-items: flex-start;
  width: 100%;
  padding: 10px 12px;
  background: rgba(255, 255, 255, 0.55);
  border: 1px dashed var(--line);
  border-radius: 10px;
}

.extension-guide-title {
  margin: 0;
  color: var(--ink-soft);
  font-size: 12.5px;
  font-weight: 500;
}

.extension-guide-steps {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-left: 18px;
  margin: 0;
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.65;
}

.extension-guide-steps code {
  padding: 1px 5px;
  color: var(--ink-soft);
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 5px;
  font-family: var(--font-mono);
  font-size: 11px;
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

.manual-details {
  padding: 10px 12px;
  color: var(--ink-muted);
  background: rgba(15, 23, 42, 0.02);
  border: 1px dashed var(--line);
  border-radius: 10px;
  font-size: 12px;
  line-height: 1.7;
}

.manual-details > summary {
  width: fit-content;
  color: var(--indigo);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  user-select: none;
}

.manual-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding-top: 10px;
  margin-top: 9px;
  border-top: 1px dashed var(--line);
}

.manual-actions {
  display: flex;
  justify-content: flex-end;
}

.guide-details,
.tech-details {
  padding: 10px 12px;
  color: var(--ink-muted);
  background: rgba(255, 255, 255, 0.5);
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
  color: var(--ink-muted);
  border-top: 1px dashed var(--line);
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
