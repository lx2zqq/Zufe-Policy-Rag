<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, reactive, ref } from 'vue'

import {
  fetchAdminUsers,
  resetAdminUserPassword,
  updateAdminUser,
} from '@/api/admin'
import type { AdminUserItem, AdminUserUpdate } from '@/api/admin'
import type { UserRole } from '@/api/types'
import PaginationBar from '@/components/common/PaginationBar.vue'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { errorMessage, formatDate } from '@/utils/display'
import {
  buildGradeOptions,
  buildStudentTypeOptions,
  normalizeGradeInput,
  validateGradeInput,
} from '@/utils/grades'
import { PASSWORD_RULE_HINT, validateNewPassword } from '@/utils/validation'

const emit = defineEmits<{
  changed: []
}>()

const ROLE_LABELS: Record<UserRole, string> = {
  student: '学生',
  admin: '管理员',
}

const roleOptions: Array<{ value: UserRole | ''; label: string }> = [
  { value: '', label: '全部角色' },
  { value: 'student', label: ROLE_LABELS.student },
  { value: 'admin', label: ROLE_LABELS.admin },
]

const auth = useAuthStore()
const result = ref({
  items: [] as AdminUserItem[],
  page: 1,
  page_size: 10,
  total: 0,
  pages: 0,
})
const loading = ref(false)
const loadError = ref('')
const busyId = ref<number | null>(null)
const filters = reactive<{ keyword: string; role: UserRole | '' }>({
  keyword: '',
  role: '',
})

const editVisible = ref(false)
const editSaving = ref(false)
const editError = ref('')
const editTarget = ref<AdminUserItem | null>(null)
const editForm = reactive<{ role: UserRole; grade: string; student_type: string }>({
  role: 'student',
  grade: '',
  student_type: '本科生',
})

const resetVisible = ref(false)
const resetSaving = ref(false)
const resetError = ref('')
const resetTarget = ref<AdminUserItem | null>(null)
const resetForm = reactive({ newPassword: '', confirmPassword: '' })

const editGradeOptions = computed(() =>
  buildGradeOptions([editTarget.value?.grade, editForm.grade]),
)

const editStudentTypeOptions = computed(() =>
  buildStudentTypeOptions(editTarget.value?.student_type),
)

onMounted(() => {
  void loadUsers()
})

async function loadUsers(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    result.value = await fetchAdminUsers({
      page: result.value.page,
      page_size: result.value.page_size,
      q: filters.keyword.trim() || undefined,
      role: filters.role || undefined,
    })
  } catch (error) {
    loadError.value = errorMessage(error, '用户列表加载失败')
  } finally {
    loading.value = false
  }
}

function applyFilters(): void {
  result.value.page = 1
  void loadUsers()
}

function resetFilters(): void {
  filters.keyword = ''
  filters.role = ''
  applyFilters()
}

function goToPage(page: number): void {
  if (page < 1 || page > result.value.pages || page === result.value.page) {
    return
  }
  result.value.page = page
  void loadUsers()
}

function isSelf(user: AdminUserItem): boolean {
  return user.id === auth.user?.id
}

function replaceUser(user: AdminUserItem): void {
  result.value.items = result.value.items.map((item) =>
    item.id === user.id ? user : item,
  )
}

function openEdit(user: AdminUserItem): void {
  editTarget.value = user
  editForm.role = user.role
  editForm.grade = user.grade ?? ''
  editForm.student_type = user.student_type
  editError.value = ''
  editVisible.value = true
}

function handleEditGradeChange(value: string | null | undefined): void {
  const normalized = normalizeGradeInput(value)
  if (!normalized) {
    editForm.grade = ''
    editError.value = ''
    return
  }
  const error = validateGradeInput(normalized)
  editForm.grade = normalized
  editError.value = error ?? ''
}

async function saveEdit(): Promise<void> {
  const target = editTarget.value
  if (!target || editSaving.value) {
    return
  }
  editError.value = ''
  const nextGrade = normalizeGradeInput(editForm.grade)
  const gradeError = validateGradeInput(nextGrade)
  if (gradeError) {
    editError.value = gradeError
    return
  }
  editForm.grade = nextGrade

  const payload: AdminUserUpdate = {}
  if (editForm.role !== target.role) {
    payload.role = editForm.role
  }
  if (nextGrade !== (target.grade ?? '')) {
    payload.grade = nextGrade || null
  }
  if (editForm.student_type !== target.student_type) {
    payload.student_type = editForm.student_type
  }
  if (!Object.keys(payload).length) {
    ElMessage.info('用户资料没有变化')
    return
  }
  if (payload.role && isSelf(target)) {
    editError.value = '不能修改自己的管理员角色'
    return
  }

  editSaving.value = true
  try {
    const response = await updateAdminUser(target.id, payload)
    ElMessage.success(response.message)
    editVisible.value = false
    if (response.user.id === auth.user?.id) {
      // 管理员编辑自己的年级/类别时同步导航栏与已缓存的问答槽位。
      auth.user = response.user
      useChatStore().syncProfileSlots(
        response.user.grade,
        response.user.student_type,
      )
    }
    if (filters.role && response.user.role !== filters.role) {
      // 角色已不满足当前筛选，重新拉取列表并保持分页边界正确。
      if (result.value.items.length === 1 && result.value.page > 1) {
        result.value.page -= 1
      }
      await loadUsers()
    } else {
      replaceUser(response.user)
    }
    emit('changed')
  } catch (error) {
    editError.value = errorMessage(error, '用户资料更新失败')
  } finally {
    editSaving.value = false
  }
}

function openReset(user: AdminUserItem): void {
  resetTarget.value = user
  resetForm.newPassword = ''
  resetForm.confirmPassword = ''
  resetError.value = ''
  resetVisible.value = true
}

async function submitReset(): Promise<void> {
  const target = resetTarget.value
  if (!target || resetSaving.value) {
    return
  }
  resetError.value = ''
  if (!resetForm.newPassword) {
    resetError.value = '请输入新密码'
    return
  }
  const lengthError = validateNewPassword(resetForm.newPassword)
  if (lengthError) {
    resetError.value = lengthError
    return
  }
  if (resetForm.confirmPassword !== resetForm.newPassword) {
    resetError.value = '两次输入的新密码不一致'
    return
  }
  resetSaving.value = true
  try {
    const response = await resetAdminUserPassword(target.id, resetForm.newPassword)
    ElMessage.success(response.message)
    resetVisible.value = false
    resetForm.newPassword = ''
    resetForm.confirmPassword = ''
  } catch (error) {
    resetError.value = errorMessage(error, '密码重置失败')
  } finally {
    resetSaving.value = false
  }
}

async function toggleActive(user: AdminUserItem): Promise<void> {
  if (busyId.value !== null || isSelf(user)) {
    return
  }
  const nextActive = !user.is_active
  const action = nextActive ? '启用' : '停用'
  try {
    await ElMessageBox.confirm(
      nextActive
        ? `启用后「${user.username}」可以重新登录并使用系统。`
        : `停用后「${user.username}」将无法登录，已登录请求会在后续校验时失效。`,
      `${action}用户`,
      {
        confirmButtonText: action,
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  busyId.value = user.id
  try {
    const response = await updateAdminUser(user.id, { is_active: nextActive })
    replaceUser(response.user)
    ElMessage.success(response.message)
    emit('changed')
  } catch (error) {
    ElMessage.error(errorMessage(error, `${action}用户失败`))
  } finally {
    busyId.value = null
  }
}
</script>

<template>
  <section class="user-admin surface">
    <div class="panel-heading">
      <h2>用户管理</h2>
      <span class="panel-kicker">共 {{ result.total }} 名</span>
    </div>

    <div class="list-toolbar">
      <el-input
        v-model="filters.keyword"
        class="keyword-input"
        clearable
        maxlength="50"
        placeholder="搜索用户名"
        @keydown.enter="applyFilters"
        @clear="applyFilters"
      />
      <el-select
        v-model="filters.role"
        class="role-select"
        placeholder="全部角色"
        aria-label="角色筛选"
        @change="applyFilters"
      >
        <el-option
          v-for="option in roleOptions"
          :key="option.value"
          :label="option.label"
          :value="option.value"
        />
      </el-select>
      <el-button size="small" @click="applyFilters">搜索</el-button>
      <el-button size="small" @click="resetFilters">重置</el-button>
    </div>

    <div v-if="loading" class="list-loading">
      <span v-for="index in 4" :key="index" class="skeleton-line"></span>
    </div>

    <p v-else-if="loadError" class="list-error">{{ loadError }}</p>

    <div v-else-if="!result.items.length" class="empty">
      <div>
        <div class="empty-mark" aria-hidden="true">户</div>
        <strong>没有匹配的用户</strong>
        <p>调整搜索关键词或角色筛选后再试。</p>
      </div>
    </div>

    <div v-else class="user-table">
      <div class="user-table-head" aria-hidden="true">
        <span>用户</span>
        <span>操作</span>
      </div>
      <article v-for="user in result.items" :key="user.id" class="user-row">
        <div class="user-main">
          <div class="user-title-row">
            <strong class="user-name">{{ user.username }}</strong>
            <span
              class="status-tag role-tag"
              :class="user.role === 'admin' ? 'is-admin' : 'is-student'"
            >
              {{ ROLE_LABELS[user.role] ?? user.role }}
            </span>
            <span
              class="status-tag"
              :class="user.is_active ? 'is-active' : 'is-disabled'"
            >
              {{ user.is_active ? '正常' : '已禁用' }}
            </span>
            <span v-if="isSelf(user)" class="self-badge">当前账号</span>
          </div>
          <p class="user-meta">
            <span>{{ user.grade ? `${user.grade}级` : '年级未填' }}</span>
            <span>{{ user.student_type }}</span>
            <span>会话 {{ user.session_count }}</span>
            <span>问答 {{ user.qa_count }}</span>
            <span>注册 {{ formatDate(user.created_at) }}</span>
          </p>
        </div>
        <div class="user-row-actions">
          <span v-if="isSelf(user)" class="self-lock-hint">当前账号不可停用</span>
          <el-button size="small" @click="openEdit(user)">编辑</el-button>
          <el-button size="small" @click="openReset(user)">重置密码</el-button>
          <el-button
            size="small"
            :type="user.is_active ? 'danger' : 'primary'"
            plain
            :loading="busyId === user.id"
            :disabled="busyId !== null || isSelf(user)"
            :title="isSelf(user) ? '不能停用当前登录账号' : ''"
            @click="toggleActive(user)"
          >
            {{ user.is_active ? '停用' : '启用' }}
          </el-button>
        </div>
      </article>
    </div>

    <PaginationBar
      :page="result.page"
      :pages="result.pages"
      prev-label="上一页"
      next-label="下一页"
      @change="goToPage"
    />
  </section>

  <el-dialog
    v-model="editVisible"
    title="编辑用户"
    width="min(520px, 94vw)"
    append-to-body
    class="admin-dialog"
    destroy-on-close
  >
    <div class="edit-form">
      <div class="edit-summary">
        <strong>{{ editTarget?.username ?? '' }}</strong>
        <span v-if="editTarget">用户 #{{ editTarget.id }}</span>
      </div>

      <div class="form-field">
        <span class="field-label">角色</span>
        <el-select
          v-model="editForm.role"
          placeholder="请选择角色"
          aria-label="用户角色"
          :disabled="editTarget ? isSelf(editTarget) : false"
        >
          <el-option label="学生" value="student" />
          <el-option label="管理员" value="admin" />
        </el-select>
        <span v-if="editTarget && isSelf(editTarget)" class="field-hint">
          当前登录管理员不能修改自己的角色。
        </span>
      </div>

      <div class="form-field">
        <span class="field-label">年级</span>
        <el-select
          v-model="editForm.grade"
          clearable
          value-on-clear=""
          filterable
          allow-create
          default-first-option
          placeholder="选择或输入年份"
          aria-label="年级"
          @change="handleEditGradeChange"
        >
          <el-option
            v-for="option in editGradeOptions"
            :key="option"
            :label="`${option}级`"
            :value="option"
          />
        </el-select>
      </div>

      <div class="form-field">
        <span class="field-label">学生类别</span>
        <el-select
          v-model="editForm.student_type"
          placeholder="请选择学生类别"
          aria-label="学生类别"
        >
          <el-option
            v-for="option in editStudentTypeOptions"
            :key="option"
            :label="option"
            :value="option"
          />
        </el-select>
      </div>

      <p v-if="editError" class="submit-error">{{ editError }}</p>
    </div>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="editSaving" @click="editVisible = false">取消</el-button>
        <el-button type="primary" :loading="editSaving" @click="saveEdit">
          保存修改
        </el-button>
      </div>
    </template>
  </el-dialog>

  <el-dialog
    v-model="resetVisible"
    title="重置密码"
    width="min(440px, 94vw)"
    append-to-body
    class="admin-dialog"
    destroy-on-close
  >
    <div class="reset-form">
      <p class="reset-hint">
        将为「{{ resetTarget?.username ?? '' }}」设置新的登录密码，旧密码立即失效。
      </p>
      <div class="form-field">
        <span class="field-label">新密码</span>
        <el-input
          v-model="resetForm.newPassword"
          type="password"
          show-password
          autocomplete="new-password"
          placeholder="至少 8 位"
        />
        <span class="field-hint">{{ PASSWORD_RULE_HINT }}</span>
      </div>
      <div class="form-field">
        <span class="field-label">确认新密码</span>
        <el-input
          v-model="resetForm.confirmPassword"
          type="password"
          show-password
          autocomplete="new-password"
          placeholder="再次输入新密码"
          @keydown.enter="submitReset"
        />
      </div>
      <p v-if="resetError" class="submit-error">{{ resetError }}</p>
    </div>

    <template #footer>
      <div class="dialog-footer">
        <el-button :disabled="resetSaving" @click="resetVisible = false">取消</el-button>
        <el-button type="primary" :loading="resetSaving" @click="submitReset">
          重置密码
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.user-admin {
  overflow: hidden;
}

.list-toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  align-items: center;
  padding: 11px 16px;
  border-bottom: 1px solid var(--line);
}

.keyword-input {
  width: 210px;
}

.role-select {
  width: 130px;
}

.list-loading {
  display: flex;
  flex-direction: column;
  gap: 13px;
  padding: 20px;
}

.list-error {
  padding: 20px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 13px;
}

.user-table {
  display: flex;
  flex-direction: column;
}

.user-table-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 18px;
  color: var(--ink-muted);
  background: #f7f5f0;
  border-bottom: 1px solid var(--line);
  font-family: var(--font-mono);
  font-size: 12px;
  letter-spacing: 0.04em;
}

.user-row {
  display: flex;
  gap: 12px;
  align-items: flex-start;
  justify-content: space-between;
  padding: 12px 18px;
  border-bottom: 1px solid var(--line);
  transition: background-color var(--dur-fast) var(--ease);
}

.user-row:last-child {
  border-bottom: 0;
}

.user-row:hover {
  background: #fbfaf6;
}

.user-main {
  min-width: 0;
}

.user-title-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.user-name {
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.55;
}

.status-tag.is-disabled {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-color: rgba(184, 59, 42, 0.16);
}

.role-tag.is-admin {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.14);
}

.role-tag.is-student {
  color: var(--ink-faint);
  background: var(--surface-muted);
}

.self-badge {
  padding: 1px 7px;
  color: #8a4b0f;
  background: var(--amber-faint);
  border: 1px solid rgba(180, 83, 9, 0.14);
  border-radius: 999px;
  font-size: 11.5px;
  white-space: nowrap;
}

.user-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 3px 0;
  margin: 5px 0 0;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.user-meta span + span::before {
  margin-right: 9px;
  content: '·';
}

.user-row-actions {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.self-lock-hint {
  color: var(--ink-muted);
  font-size: 11.5px;
  white-space: nowrap;
}

.edit-form,
.reset-form {
  display: flex;
  flex-direction: column;
  gap: 15px;
}

.edit-summary {
  display: flex;
  gap: 9px;
  align-items: baseline;
  padding: 9px 12px;
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.edit-summary strong {
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 14px;
  font-weight: 600;
}

.edit-summary span {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
}

.reset-hint {
  margin: 0;
  color: var(--ink-faint);
  font-size: 13px;
  line-height: 1.7;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.form-field :deep(.el-select) {
  width: 100%;
}

.field-label {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 500;
}

.field-hint {
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.submit-error {
  margin: 0;
  color: var(--cinnabar);
  font-size: 13px;
  line-height: 1.6;
}

.dialog-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

@media (max-width: 820px) {
  .user-row {
    flex-direction: column;
    align-items: stretch;
  }

  .user-row-actions {
    justify-content: flex-end;
  }
}

@media (max-width: 620px) {
  .keyword-input,
  .role-select {
    width: 100%;
  }
}
</style>
