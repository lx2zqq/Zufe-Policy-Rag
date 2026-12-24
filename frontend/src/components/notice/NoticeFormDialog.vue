<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import {
  createNotice,
  patchNotice,
  previewImportFile,
  previewImportUrl,
} from '@/api/admin'
import type { NoticeCreateRequest, NoticeUpdateRequest } from '@/api/admin'
import type {
  NoticeAttachmentLink,
  NoticeListItem,
  NoticeSourcePortal,
  NoticeType,
} from '@/api/notices'
import PillTabs from '@/components/common/PillTabs.vue'
import {
  NOTICE_SOURCE_PORTAL_LABELS,
  NOTICE_TYPE_LABELS,
  errorMessage,
  sanitizeAdminWarning,
} from '@/utils/display'

const props = defineProps<{
  modelValue: boolean
  notice: NoticeListItem | null
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  saved: [notice: NoticeListItem, mode: 'create' | 'edit']
}>()

type CreateMode = 'url' | 'file' | 'manual'
type EditableNoticeType = Exclude<NoticeType, 'guide'>
type EditablePortal = Exclude<NoticeSourcePortal, 'open' | 'zufe'>

const CREATE_MODE_OPTIONS: Array<{ value: CreateMode; label: string }> = [
  { value: 'url', label: '网址导入' },
  { value: 'file', label: '上传文件' },
  { value: 'manual', label: '手动录入' },
]

const typeOptions: Array<{ value: EditableNoticeType; label: string }> = [
  { value: 'notice', label: NOTICE_TYPE_LABELS.notice },
  { value: 'calendar', label: NOTICE_TYPE_LABELS.calendar },
]

const portalOptions: Array<{ value: EditablePortal; label: string }> = [
  { value: 'jwc', label: NOTICE_SOURCE_PORTAL_LABELS.jwc },
  { value: 'xsgl', label: NOTICE_SOURCE_PORTAL_LABELS.xsgl },
]

const createMode = ref<CreateMode>('url')
const importUrl = ref('')
const selectedFile = ref<File | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const previewLoading = ref(false)
const importWarnings = ref<string[]>([])
const saving = ref(false)
const formError = ref('')
let previewSeq = 0

const form = reactive<{
  title: string
  notice_type: EditableNoticeType
  source_portal: EditablePortal
  source_url: string
  publish_date: string
  content: string
  attachment_text: string
  is_expired: boolean
  is_pinned: boolean
  keep_forever: boolean
}>({
  title: '',
  notice_type: 'notice',
  source_portal: 'jwc',
  source_url: '',
  publish_date: '',
  content: '',
  attachment_text: '',
  is_expired: false,
  is_pinned: false,
  keep_forever: false,
})

const isEdit = computed(() => Boolean(props.notice))
const busy = computed(() => saving.value || previewLoading.value)

const selectedFileSize = computed(() => {
  if (!selectedFile.value) {
    return ''
  }
  return `${(selectedFile.value.size / 1024 / 1024).toFixed(2)} MB`
})

watch(
  () => [props.modelValue, props.notice?.id] as const,
  ([visible]) => {
    if (!visible) {
      return
    }
    previewSeq += 1
    createMode.value = 'url'
    importUrl.value = ''
    selectedFile.value = null
    importWarnings.value = []
    previewLoading.value = false
    if (fileInput.value) {
      fileInput.value.value = ''
    }
    hydrateForm()
    formError.value = ''
  },
)

function normalizedTargetPortal(notice: NoticeListItem): EditablePortal {
  // 历史 open/zufe 通知不再出现在来源选项中；表单回退展示为教务处，
  // 未修改来源时 buildPatch 不会提交 source_portal，避免误改历史数据。
  return notice.source_portal === 'xsgl' ? 'xsgl' : 'jwc'
}

function hydrateForm(): void {
  const notice = props.notice
  if (!notice) {
    form.title = ''
    form.notice_type = 'notice'
    form.source_portal = 'jwc'
    form.source_url = ''
    form.publish_date = ''
    form.content = ''
    form.attachment_text = ''
    form.is_expired = false
    form.is_pinned = false
    form.keep_forever = false
    return
  }
  form.title = notice.title
  form.notice_type = notice.notice_type === 'calendar' ? 'calendar' : 'notice'
  form.source_portal = normalizedTargetPortal(notice)
  form.source_url = notice.source_url
  form.publish_date = notice.publish_date ?? ''
  form.content = notice.content ?? ''
  form.attachment_text = notice.attachment_links.map(attachmentLine).join('\n')
  form.is_expired = notice.is_expired
  form.is_pinned = notice.is_pinned
  form.keep_forever = notice.keep_forever
}

function handleCreateModeChange(next: string): void {
  if (busy.value) {
    return
  }
  createMode.value = next as CreateMode
  formError.value = ''
  importWarnings.value = []
}

async function handleRecognizeUrl(): Promise<void> {
  if (busy.value) {
    return
  }
  const url = importUrl.value.trim()
  if (!url) {
    formError.value = '请先粘贴要导入的官方通知链接'
    return
  }
  formError.value = ''
  importWarnings.value = []
  const seq = ++previewSeq
  previewLoading.value = true
  try {
    const preview = await previewImportUrl(url, 'notice')
    if (seq !== previewSeq) {
      return
    }
    form.title = preview.title ?? form.title
    form.notice_type = preview.notice_type === 'calendar' ? 'calendar' : 'notice'
    form.source_portal = preview.source_portal === 'xsgl' ? 'xsgl' : 'jwc'
    form.source_url = preview.source_url || url
    form.publish_date = preview.publish_date ?? ''
    form.content = preview.content ?? ''
    form.attachment_text = (preview.attachment_links ?? []).map(attachmentLine).join('\n')
    importWarnings.value = preview.warnings ?? []
    ElMessage.success('已识别网页内容，请核对后保存')
  } catch (error) {
    if (seq === previewSeq) {
      formError.value = errorMessage(error, '网页识别失败，请检查链接是否可正常访问')
    }
  } finally {
    if (seq === previewSeq) {
      previewLoading.value = false
    }
  }
}

async function handleFileChange(event: Event): Promise<void> {
  const target = event.target as HTMLInputElement
  const file = target.files?.[0] ?? null
  formError.value = ''
  importWarnings.value = []
  if (!file) {
    selectedFile.value = null
    return
  }
  if (file.size > 20 * 1024 * 1024) {
    formError.value = '上传文件不得超过 20MB'
    selectedFile.value = null
    target.value = ''
    return
  }
  selectedFile.value = file

  const seq = ++previewSeq
  previewLoading.value = true
  try {
    const preview = await previewImportFile(file, 'notice')
    if (seq !== previewSeq) {
      return
    }
    form.title = preview.title ?? form.title
    form.notice_type = preview.notice_type === 'calendar' ? 'calendar' : 'notice'
    form.publish_date = preview.publish_date ?? form.publish_date
    form.content = preview.content ?? ''
    importWarnings.value = preview.warnings ?? []
    ElMessage.success('已提取文件内容，请核对并补充来源网址后保存')
  } catch (error) {
    if (seq === previewSeq) {
      formError.value = errorMessage(error, '文件识别失败，请检查文件格式')
    }
  } finally {
    if (seq === previewSeq) {
      previewLoading.value = false
    }
  }
}

function attachmentLine(link: NoticeAttachmentLink): string {
  if (typeof link === 'string') {
    return link
  }
  return link.name.trim() ? `${link.name.trim()} | ${link.url}` : link.url
}

function parseAttachmentLine(line: string): NoticeAttachmentLink {
  const separator = line.indexOf('|')
  if (separator < 0) {
    return line
  }
  const name = line.slice(0, separator).trim()
  const url = line.slice(separator + 1).trim()
  return url ? { name, url } : line
}

function arraysEqual(left: string[], right: string[]): boolean {
  return left.length === right.length && left.every((value, index) => value === right[index])
}

function normalizedTargetType(notice: NoticeListItem): EditableNoticeType {
  return notice.notice_type === 'calendar' ? 'calendar' : 'notice'
}

function buildPatch(target: NoticeListItem): NoticeUpdateRequest {
  const patch: NoticeUpdateRequest = {}
  const title = form.title.trim()
  const sourceUrl = form.source_url.trim()
  const content = form.content.trim()
  const attachmentLines = form.attachment_text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
  const targetAttachmentLines = target.attachment_links.map(attachmentLine)

  if (title && title !== target.title) {
    patch.title = title
  }
  if (form.notice_type !== normalizedTargetType(target)) {
    patch.notice_type = form.notice_type
  }
  if (form.source_portal !== normalizedTargetPortal(target)) {
    patch.source_portal = form.source_portal
  }
  if (sourceUrl !== target.source_url) {
    if (!sourceUrl) {
      formError.value = '来源网址不能为空'
      return {}
    }
    if (!/^https?:\/\//i.test(sourceUrl)) {
      formError.value = '来源网址需以 http:// 或 https:// 开头'
      return {}
    }
    patch.source_url = sourceUrl
  }
  if (form.publish_date !== (target.publish_date ?? '')) {
    patch.publish_date = form.publish_date || null
  }
  if ((content || null) !== (target.content?.trim() || null)) {
    patch.content = content || null
  }
  if (!arraysEqual(attachmentLines, targetAttachmentLines)) {
    patch.attachment_links = attachmentLines.map(parseAttachmentLine)
  }
  if (form.is_expired !== target.is_expired) {
    patch.is_expired = form.is_expired
  }
  if (form.is_pinned !== target.is_pinned) {
    patch.is_pinned = form.is_pinned
  }
  if (form.keep_forever !== target.keep_forever) {
    patch.keep_forever = form.keep_forever
  }
  return patch
}

function handleKeepForeverChange(checked: boolean | string | number): void {
  if (checked) {
    form.is_expired = false
  }
}

function handleArchivedChange(checked: boolean | string | number): void {
  if (checked) {
    form.keep_forever = false
  }
}

function closeDialog(): void {
  if (saving.value) {
    return
  }
  emit('update:modelValue', false)
}

async function submitForm(): Promise<void> {
  if (busy.value) {
    return
  }
  formError.value = ''
  if (!form.title.trim()) {
    formError.value = '通知标题不能为空'
    return
  }
  const sourceUrl = form.source_url.trim()
  if (!sourceUrl) {
    formError.value = '来源网址不能为空'
    return
  }
  if (!/^https?:\/\//i.test(sourceUrl)) {
    formError.value = '来源网址需以 http:// 或 https:// 开头'
    return
  }

  const target = props.notice
  let mode: 'create' | 'edit' = 'create'
  let payload: NoticeCreateRequest | NoticeUpdateRequest
  if (target) {
    mode = 'edit'
    const patch = buildPatch(target)
    if (formError.value) {
      return
    }
    if (!Object.keys(patch).length) {
      ElMessage.info('没有需要保存的字段变化')
      return
    }
    payload = patch
  } else {
    const attachmentLines = form.attachment_text
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean)
    payload = {
      title: form.title.trim(),
      notice_type: form.notice_type,
      source_portal: form.source_portal,
      source_url: sourceUrl,
      publish_date: form.publish_date || null,
      content: form.content.trim() || null,
      attachment_links: attachmentLines.map(parseAttachmentLine),
      is_expired: form.is_expired,
      is_pinned: form.is_pinned,
      keep_forever: form.keep_forever,
    }
  }

  saving.value = true
  try {
    const response = target
      ? await patchNotice(target.id, payload as NoticeUpdateRequest)
      : await createNotice(payload as NoticeCreateRequest)
    const warnings = (response.warnings ?? [])
      .map(sanitizeAdminWarning)
      .filter(Boolean)
    if (warnings.length) {
      ElMessage.warning(warnings[0])
    } else {
      ElMessage.success(target ? '通知已更新' : '通知已保存')
    }
    emit('update:modelValue', false)
    emit('saved', response.notice, mode)
  } catch (error) {
    formError.value = errorMessage(error, '通知保存失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    :title="isEdit ? '编辑通知' : '上传通知'"
    width="min(760px, 94vw)"
    class="admin-dialog"
    append-to-body
    destroy-on-close
    :close-on-click-modal="!saving"
    :close-on-press-escape="!saving"
    :show-close="!saving"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div v-if="!isEdit" class="create-mode-bar">
      <PillTabs
        :model-value="createMode"
        :options="CREATE_MODE_OPTIONS"
        aria-label="通知导入方式"
        compact
        @change="handleCreateModeChange"
      />
    </div>

    <div class="notice-form">
      <template v-if="!isEdit && createMode === 'url'">
        <div class="url-import-box is-wide">
          <span class="field-label">官方通知链接</span>
          <div class="url-import-row">
            <el-input
              v-model="importUrl"
              type="url"
              clearable
              placeholder="粘贴校内通知或办事指南链接，如 https://jwc.zufe.edu.cn/..."
              @keydown.enter.prevent="handleRecognizeUrl"
            />
            <el-button
              type="primary"
              plain
              :loading="previewLoading"
              :disabled="saving"
              @click="handleRecognizeUrl"
            >
              {{ previewLoading ? '识别中…' : '识别填充' }}
            </el-button>
          </div>
          <p class="url-import-hint">
            自动识别教务处、学生处等官方页面标题、发布日期、正文与附件，核对后再保存。
          </p>
        </div>
      </template>

      <template v-else-if="!isEdit && createMode === 'file'">
        <label class="file-drop is-wide">
          <input
            ref="fileInput"
            type="file"
            accept=".pdf,.docx,.html,.htm,.txt"
            @change="handleFileChange"
          />
          <span class="file-mark" aria-hidden="true">通</span>
          <span class="file-copy">
            <strong>{{ selectedFile ? selectedFile.name : '选择通知文件' }}</strong>
            <small>
              {{
                previewLoading
                  ? '正在提取文件内容…'
                  : selectedFile
                    ? selectedFileSize
                    : '支持 PDF / DOCX / HTML / TXT，≤ 20MB'
              }}
            </small>
          </span>
          <span class="file-action">{{ selectedFile ? '重新选择' : '浏览文件' }}</span>
        </label>
      </template>

      <div v-if="importWarnings.length" class="warning-box is-wide">
        <p v-for="(warning, index) in importWarnings" :key="index">{{ warning }}</p>
      </div>

      <label class="form-field is-wide">
        <span>通知标题</span>
        <el-input v-model="form.title" maxlength="500" placeholder="请输入通知标题" />
      </label>

      <div class="form-field">
        <span>通知类型</span>
        <el-select v-model="form.notice_type" aria-label="通知类型">
          <el-option
            v-for="option in typeOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
      </div>

      <div class="form-field">
        <span>来源站点</span>
        <el-select v-model="form.source_portal" aria-label="来源站点">
          <el-option
            v-for="option in portalOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
      </div>

      <label class="form-field">
        <span>发布日期</span>
        <el-input v-model="form.publish_date" type="date" />
      </label>

      <label class="form-field is-wide">
        <span>来源网址</span>
        <el-input v-model="form.source_url" type="url" placeholder="https://..." />
      </label>

      <label class="form-field is-wide">
        <span>正文</span>
        <el-input
          v-model="form.content"
          type="textarea"
          :rows="9"
          resize="none"
          placeholder="请输入通知正文；保存后搜索内容会自动更新。"
        />
      </label>

      <label class="form-field is-wide">
        <span>附件链接（每行一个，可写“名称 | URL”）</span>
        <el-input
          v-model="form.attachment_text"
          type="textarea"
          :rows="4"
          resize="none"
          placeholder="https://...&#10;校历原图 | https://..."
        />
      </label>

      <div class="check-row is-wide">
        <el-checkbox v-model="form.is_pinned">列表置顶（排在通知列表最前）</el-checkbox>
        <el-checkbox v-model="form.keep_forever" @change="handleKeepForeverChange">
          设为长期有效（不随学年自动归档）
        </el-checkbox>
        <el-checkbox v-model="form.is_expired" @change="handleArchivedChange">
          归入往期归档（仅作历史参考）
        </el-checkbox>
      </div>
    </div>

    <p v-if="formError" class="form-error">{{ formError }}</p>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="saving" @click="closeDialog">取消</el-button>
        <el-button
          type="primary"
          :loading="saving"
          :disabled="previewLoading"
          @click="submitForm"
        >
          {{ isEdit ? '保存修改' : '保存通知' }}
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.create-mode-bar {
  display: flex;
  margin-bottom: 14px;
}

.notice-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.is-wide {
  grid-column: 1 / -1;
}

.url-import-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px;
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.url-import-row {
  display: flex;
  gap: 8px;
  align-items: center;
}

.url-import-hint {
  margin: 0;
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.file-drop {
  display: flex;
  gap: 11px;
  align-items: center;
  padding: 13px;
  cursor: pointer;
  background: rgba(15, 23, 42, 0.025);
  border: 1px dashed var(--line-strong);
  border-radius: 10px;
  transition:
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.file-drop:hover {
  background: rgba(30, 58, 95, 0.03);
  border-color: rgba(30, 58, 95, 0.35);
}

.file-drop input {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  pointer-events: none;
}

.file-mark {
  display: grid;
  flex: 0 0 auto;
  width: 34px;
  height: 34px;
  color: var(--indigo);
  border: 1px solid rgba(30, 58, 95, 0.22);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 14px;
  place-items: center;
}

.file-copy {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.file-copy strong {
  overflow: hidden;
  font-size: 13px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.file-copy small {
  color: var(--ink-faint);
  font-size: 12px;
  line-height: 1.6;
}

.file-action {
  flex: 0 0 auto;
  color: var(--indigo);
  font-size: 13px;
  font-weight: 600;
}

.warning-box {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 8px 11px;
  color: #8a4b08;
  background: var(--amber-faint);
  border: 1px solid rgba(180, 83, 9, 0.16);
  border-radius: 8px;
  font-size: 12.5px;
  line-height: 1.55;
}

.warning-box p {
  margin: 0;
}

.field-label,
.form-field > span {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.form-field :deep(.el-select) {
  width: 100%;
}

.form-field :deep(.el-input__wrapper),
.form-field :deep(.el-select__wrapper),
.url-import-row :deep(.el-input__wrapper) {
  min-height: 34px;
  border-radius: var(--radius-sm);
  font-size: 13px;
}

.check-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 18px;
  align-items: center;
}

.check-row :deep(.el-checkbox) {
  margin-right: 0;
}

.form-error {
  padding: 9px 11px;
  margin: 12px 0 0;
  color: var(--cinnabar);
  background: rgba(184, 59, 42, 0.04);
  border-left: 2px solid var(--cinnabar);
  font-size: 13px;
}

.dialog-footer {
  display: flex;
  justify-content: flex-end;
  gap: 7px;
}

@media (max-width: 620px) {
  .notice-form {
    grid-template-columns: 1fr;
  }

  .url-import-row {
    flex-direction: column;
    align-items: stretch;
  }
}
</style>
