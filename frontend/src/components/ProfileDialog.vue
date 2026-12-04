<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import { changePasswordApi } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'
import { errorMessage, formatDateTime } from '@/utils/display'
import { validateNewPassword } from '@/utils/validation'

const props = defineProps<{
  modelValue: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [visible: boolean]
}>()

const STUDENT_TYPE_OPTIONS = ['本科生', '硕士研究生', '博士研究生']
const GRADE_PATTERN = /^\d{4}$/

const auth = useAuthStore()
const activeTab = ref<'profile' | 'password'>('profile')

const grade = ref('')
const studentType = ref('本科生')
const savingProfile = ref(false)
const profileError = ref('')

const currentPassword = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
const changingPassword = ref(false)
const passwordError = ref('')

const roleLabel = computed(() => (auth.user?.role === 'admin' ? '管理员' : '学生'))

const studentTypeOptions = computed(() => {
  const current = auth.user?.student_type
  // 兼容历史账号中非预设的学生类别，避免打开弹窗后显示成空值。
  if (current && !STUDENT_TYPE_OPTIONS.includes(current)) {
    return [current, ...STUDENT_TYPE_OPTIONS]
  }
  return STUDENT_TYPE_OPTIONS
})

watch(
  () => props.modelValue,
  (visible) => {
    if (!visible) {
      return
    }
    activeTab.value = 'profile'
    grade.value = auth.user?.grade ?? ''
    studentType.value = auth.user?.student_type ?? '本科生'
    profileError.value = ''
    resetPasswordForm()
  },
)

function resetPasswordForm(): void {
  currentPassword.value = ''
  newPassword.value = ''
  confirmPassword.value = ''
  passwordError.value = ''
}

function handleVisibleChange(visible: boolean): void {
  if (!visible && (savingProfile.value || changingPassword.value)) {
    return
  }
  emit('update:modelValue', visible)
}

function close(): void {
  handleVisibleChange(false)
}

async function saveProfile(): Promise<void> {
  if (!auth.user || savingProfile.value) {
    return
  }
  profileError.value = ''
  const nextGrade = grade.value.trim()
  if (nextGrade && !GRADE_PATTERN.test(nextGrade)) {
    profileError.value = '年级需为 4 位数字，可留空'
    return
  }
  if (!studentType.value) {
    profileError.value = '请选择学生类别'
    return
  }
  savingProfile.value = true
  try {
    await auth.updateProfile({
      grade: nextGrade || null,
      student_type: studentType.value,
    })
    ElMessage.success('个人资料已更新')
    emit('update:modelValue', false)
  } catch (error) {
    profileError.value = errorMessage(error, '资料保存失败，请稍后重试')
  } finally {
    savingProfile.value = false
  }
}

async function submitPassword(): Promise<void> {
  if (changingPassword.value) {
    return
  }
  passwordError.value = ''
  if (!currentPassword.value) {
    passwordError.value = '请输入当前密码'
    return
  }
  if (!newPassword.value) {
    passwordError.value = '请输入新密码'
    return
  }
  const lengthError = validateNewPassword(newPassword.value)
  if (lengthError) {
    passwordError.value = lengthError
    return
  }
  if (newPassword.value === currentPassword.value) {
    passwordError.value = '新密码不能与当前密码相同'
    return
  }
  if (confirmPassword.value !== newPassword.value) {
    passwordError.value = '两次输入的新密码不一致'
    return
  }
  changingPassword.value = true
  try {
    const response = await changePasswordApi({
      current_password: currentPassword.value,
      new_password: newPassword.value,
    })
    ElMessage.success(response.message || '密码修改成功')
    resetPasswordForm()
  } catch (error) {
    passwordError.value = errorMessage(error, '密码修改失败，请稍后重试')
  } finally {
    changingPassword.value = false
  }
}
</script>

<template>
  <el-dialog
    :model-value="modelValue"
    title="个人设置"
    width="min(500px, 94vw)"
    append-to-body
    class="admin-dialog"
    :close-on-click-modal="!savingProfile && !changingPassword"
    :close-on-press-escape="!savingProfile && !changingPassword"
    :show-close="!savingProfile && !changingPassword"
    @update:model-value="handleVisibleChange"
  >
    <div class="profile-tabs" role="tablist" aria-label="个人设置分类">
      <button
        type="button"
        role="tab"
        :aria-selected="activeTab === 'profile'"
        :class="{ active: activeTab === 'profile' }"
        @click="activeTab = 'profile'"
      >
        基本资料
      </button>
      <button
        type="button"
        role="tab"
        :aria-selected="activeTab === 'password'"
        :class="{ active: activeTab === 'password' }"
        @click="activeTab = 'password'"
      >
        修改密码
      </button>
    </div>

    <div v-if="activeTab === 'profile'" class="profile-panel">
      <div class="info-grid">
        <div class="info-item">
          <span>用户名</span>
          <strong>{{ auth.user?.username ?? '未登录' }}</strong>
        </div>
        <div class="info-item">
          <span>角色</span>
          <strong>{{ roleLabel }}</strong>
        </div>
        <div class="info-item">
          <span>注册时间</span>
          <strong>{{ formatDateTime(auth.user?.created_at) }}</strong>
        </div>
      </div>

      <div class="profile-form">
        <label class="form-field">
          <span class="field-label">年级</span>
          <el-input
            v-model="grade"
            maxlength="4"
            inputmode="numeric"
            placeholder="如 2024，可留空"
          />
          <span class="field-hint">4 位数字，可留空</span>
        </label>
        <label class="form-field">
          <span class="field-label">学生类别</span>
          <el-select v-model="studentType" placeholder="请选择学生类别">
            <el-option
              v-for="option in studentTypeOptions"
              :key="option"
              :label="option"
              :value="option"
            />
          </el-select>
        </label>
      </div>

      <p v-if="profileError" class="submit-error">{{ profileError }}</p>
    </div>

    <div v-else class="password-panel">
      <label class="form-field">
        <span class="field-label">当前密码</span>
        <el-input
          v-model="currentPassword"
          type="password"
          show-password
          autocomplete="current-password"
          placeholder="请输入当前密码"
        />
      </label>
      <label class="form-field">
        <span class="field-label">新密码</span>
        <el-input
          v-model="newPassword"
          type="password"
          show-password
          autocomplete="new-password"
          placeholder="至少 8 位"
        />
        <span class="field-hint">至少 8 位，UTF-8 编码后不超过 72 字节</span>
      </label>
      <label class="form-field">
        <span class="field-label">确认新密码</span>
        <el-input
          v-model="confirmPassword"
          type="password"
          show-password
          autocomplete="new-password"
          placeholder="再次输入新密码"
          @keydown.enter="submitPassword"
        />
      </label>

      <p v-if="passwordError" class="submit-error">{{ passwordError }}</p>
    </div>

    <template #footer>
      <div class="dialog-footer">
        <el-button
          :disabled="savingProfile || changingPassword"
          @click="close"
        >
          取消
        </el-button>
        <el-button
          v-if="activeTab === 'profile'"
          type="primary"
          :loading="savingProfile"
          @click="saveProfile"
        >
          保存资料
        </el-button>
        <el-button
          v-else
          type="primary"
          :loading="changingPassword"
          @click="submitPassword"
        >
          修改密码
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.profile-tabs {
  display: flex;
  gap: 2px;
  width: fit-content;
  padding: 3px;
  margin-bottom: 18px;
  background: rgba(16, 24, 40, 0.045);
  border-radius: 999px;
  box-shadow:
    inset 0 1px 2px rgba(16, 24, 40, 0.06),
    inset 0 0 0 1px rgba(16, 24, 40, 0.03);
}

.profile-tabs button {
  padding: 5px 16px;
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

.profile-tabs button:hover {
  color: var(--ink-soft);
}

.profile-tabs button.active {
  color: var(--ink);
  background: var(--surface);
  box-shadow:
    inset 0 1px 0 #fff,
    0 1px 2px rgba(15, 23, 42, 0.06),
    0 4px 9px -5px rgba(30, 58, 95, 0.24);
  font-weight: 600;
}

.profile-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.info-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 1px;
  overflow: hidden;
  background: var(--line);
  border: 1px solid var(--line);
  border-radius: 12px;
}

.info-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  padding: 10px 12px;
  background: var(--surface);
}

.info-item span {
  color: var(--ink-faint);
  font-size: 12px;
}

.info-item strong {
  overflow: hidden;
  color: var(--ink);
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.profile-form {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}

.password-panel {
  display: flex;
  flex-direction: column;
  gap: 15px;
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

@media (max-width: 560px) {
  .info-grid,
  .profile-form {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
