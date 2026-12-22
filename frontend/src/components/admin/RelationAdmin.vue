<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import {
  createPolicyRelation,
  deletePolicyRelation,
  listPolicyRelations,
} from '@/api/admin'
import type { PolicyRelationAdminItem, PolicyRelationResponse } from '@/api/admin'
import { listPolicies } from '@/api/policies'
import type { PolicyListItem, PolicyStatus, RelationType } from '@/api/policies'
import PaginationBar from '@/components/common/PaginationBar.vue'
import {
  POLICY_STATUS_LABELS,
  errorMessage,
  statusToneClass,
  truncate,
} from '@/utils/display'

const emit = defineEmits<{
  changed: []
}>()

const router = useRouter()

interface RelationOption {
  value: RelationType
  label: string
  hint: string
}

const relationOptions: RelationOption[] = [
  {
    value: 'repeals',
    label: '废止替代',
    hint: '新版废止或替代旧版，旧版自动标记为已废止',
  },
  {
    value: 'amends',
    label: '局部修订',
    hint: '新版对旧版局部修订或补充，保留旧版现行状态',
  },
]

const RELATION_TYPE_TEXT: Record<RelationType, string> = {
  repeals: '废止替代',
  amends: '局部修订',
  supersedes: '替代',
}

const newPolicyOptions = ref<PolicyListItem[]>([])
const oldPolicyOptions = ref<PolicyListItem[]>([])
const newOptionsLoading = ref(false)
const oldOptionsLoading = ref(false)
const loadError = ref('')
// 选定新版后自动带入的核心词，仅用于提示旧版候选已按其筛选。
const oldAutoKeyword = ref('')
const policyCache = reactive<Record<number, PolicyListItem>>({})
let newSearchTimer: number | undefined
let oldSearchTimer: number | undefined
let newSearchSeq = 0
let oldSearchSeq = 0

const form = reactive<{
  new_doc_id: number | null
  old_doc_id: number | null
  relation_type: RelationType
  evidence_clause: string
}>({
  new_doc_id: null,
  old_doc_id: null,
  relation_type: 'repeals',
  evidence_clause: '',
})

const submitting = ref(false)
const submitError = ref('')
const result = ref<PolicyRelationResponse | null>(null)

const relations = ref<PolicyRelationAdminItem[]>([])
const relationsLoading = ref(false)
const relationsError = ref('')
const deletingId = ref<number | null>(null)
const relationPage = ref(1)
const relationPageSize = 10
const relationPages = ref(0)
const relationTotal = ref(0)
const relationKeyword = ref('')
const relationKeywordInput = ref('')

const newOptions = computed(() =>
  withSelectedPolicy(newPolicyOptions.value, form.new_doc_id).filter(
    (policy) => policy.id !== form.old_doc_id,
  ),
)
const oldOptions = computed(() =>
  withSelectedPolicy(oldPolicyOptions.value, form.old_doc_id).filter(
    (policy) => policy.id !== form.new_doc_id,
  ),
)

const oldSearchPlaceholder = computed(() =>
  oldAutoKeyword.value
    ? `已按「${oldAutoKeyword.value}」筛选`
    : '搜索并选择旧版政策',
)

onMounted(() => {
  void searchNewPolicies('')
  void searchOldPolicies('')
  void loadRelations()
})

onBeforeUnmount(() => {
  if (newSearchTimer !== undefined) {
    window.clearTimeout(newSearchTimer)
  }
  if (oldSearchTimer !== undefined) {
    window.clearTimeout(oldSearchTimer)
  }
})

watch(
  () => form.new_doc_id,
  (value) => {
    if (!value) {
      oldAutoKeyword.value = ''
      void searchOldPolicies('')
      return
    }
    if (form.old_doc_id === value) {
      form.old_doc_id = null
    }
    const policy = policyCache[value]
    if (!policy) {
      return
    }
    const keyword = corePolicyKeyword(policy.title)
    oldAutoKeyword.value = keyword
    void searchOldPolicies(keyword)
  },
)

function scheduleNewSearch(keyword: string): void {
  if (newSearchTimer !== undefined) {
    window.clearTimeout(newSearchTimer)
  }
  newSearchTimer = window.setTimeout(() => {
    newSearchTimer = undefined
    void searchNewPolicies(keyword)
  }, 250)
}

function scheduleOldSearch(keyword: string): void {
  const query = keyword.trim()
  if (!query && oldAutoKeyword.value) {
    // Element Plus 展开下拉时会以空关键词回调，此时保留自动带入的核心词筛选结果。
    return
  }
  // 用户开始手动输入后不再提示自动带入的核心词。
  oldAutoKeyword.value = ''
  if (oldSearchTimer !== undefined) {
    window.clearTimeout(oldSearchTimer)
  }
  oldSearchTimer = window.setTimeout(() => {
    oldSearchTimer = undefined
    void searchOldPolicies(query)
  }, 250)
}

function showAllOldPolicies(): void {
  if (oldSearchTimer !== undefined) {
    window.clearTimeout(oldSearchTimer)
    oldSearchTimer = undefined
  }
  oldAutoKeyword.value = ''
  void searchOldPolicies('')
}

async function searchNewPolicies(keyword: string): Promise<void> {
  const seq = ++newSearchSeq
  newOptionsLoading.value = true
  loadError.value = ''
  try {
    const response = await listPolicies({
      keyword: keyword.trim() || undefined,
      page_size: 50,
    })
    if (seq !== newSearchSeq) {
      return
    }
    newPolicyOptions.value = response.items
    rememberPolicies(response.items)
  } catch (error) {
    if (seq !== newSearchSeq) {
      return
    }
    loadError.value = errorMessage(error, '政策列表加载失败')
  } finally {
    if (seq === newSearchSeq) {
      newOptionsLoading.value = false
    }
  }
}

async function searchOldPolicies(keyword: string): Promise<void> {
  const seq = ++oldSearchSeq
  oldOptionsLoading.value = true
  loadError.value = ''
  try {
    const response = await listPolicies({
      keyword: keyword.trim() || undefined,
      page_size: 50,
    })
    if (seq !== oldSearchSeq) {
      return
    }
    oldPolicyOptions.value = response.items
    rememberPolicies(response.items)
  } catch (error) {
    if (seq !== oldSearchSeq) {
      return
    }
    loadError.value = errorMessage(error, '政策列表加载失败')
  } finally {
    if (seq === oldSearchSeq) {
      oldOptionsLoading.value = false
    }
  }
}

async function loadRelations(): Promise<void> {
  relationsLoading.value = true
  relationsError.value = ''
  try {
    const response = await listPolicyRelations({
      keyword: relationKeyword.value || undefined,
      page: relationPage.value,
      page_size: relationPageSize,
    })
    relations.value = response.items
    relationTotal.value = response.total
    relationPage.value = response.page
    relationPages.value = response.pages
  } catch (error) {
    relationsError.value = errorMessage(error, '版本关系加载失败')
  } finally {
    relationsLoading.value = false
  }
}

function applyRelationSearch(): void {
  relationKeyword.value = relationKeywordInput.value.trim()
  relationPage.value = 1
  void loadRelations()
}

function resetRelationSearch(): void {
  relationKeywordInput.value = ''
  relationKeyword.value = ''
  relationPage.value = 1
  void loadRelations()
}

function goToRelationPage(page: number): void {
  if (page < 1 || page > relationPages.value || page === relationPage.value) {
    return
  }
  relationPage.value = page
  void loadRelations()
}

function rememberPolicies(policies: PolicyListItem[]): void {
  for (const policy of policies) {
    policyCache[policy.id] = policy
  }
}

function policyStatusLabel(status: string): string {
  return POLICY_STATUS_LABELS[status as PolicyStatus] ?? status
}

function relationTypeLabel(type: RelationType): string {
  return RELATION_TYPE_TEXT[type] ?? type
}

function withSelectedPolicy(
  options: PolicyListItem[],
  selectedId: number | null,
): PolicyListItem[] {
  if (!selectedId || options.some((policy) => policy.id === selectedId)) {
    return options
  }
  const selected = policyCache[selectedId]
  return selected ? [selected, ...options] : options
}

function policyLabel(policy: PolicyListItem): string {
  const number = policy.doc_number ? ` · ${policy.doc_number}` : ''
  return `${policy.title}${number}`
}

/**
 * 从新版标题中提取主干名称，作为旧版搜索的初始关键词。
 * 优先取书名号内的正式文件名，并去掉年份修订等括号说明。
 */
function corePolicyKeyword(title: string): string {
  const text = title.trim()
  if (!text) {
    return ''
  }
  const quoted = text.match(/《([^》]+)》/)
  const core = (quoted ? quoted[1] : text)
    .replace(/[（(][^）)]*[）)]/g, '')
    .replace(/^(关于)?(印发|修订|废止|发布)/, '')
    .replace(/(的)?(通知|决定|公告)$/, '')
    .trim()
  return core.length >= 2 ? core : text
}

function swapDocuments(): void {
  const oldValue = form.old_doc_id
  form.old_doc_id = form.new_doc_id
  form.new_doc_id = oldValue
}

function compareRelation(relation: PolicyRelationAdminItem): void {
  void router.push({
    path: '/versions',
    query: {
      old: String(relation.old_doc_id),
      new: String(relation.new_doc_id),
    },
  })
}

async function removeRelation(relation: PolicyRelationAdminItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除「${relation.new_title} → ${relation.old_title}」的版本关系？仅移除登记关系，不会回滚政策状态。`,
      '删除版本关系',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  deletingId.value = relation.id
  try {
    await deletePolicyRelation(relation.id)
    ElMessage.success('版本关系已删除')
    if (relations.value.length === 1 && relationPage.value > 1) {
      relationPage.value -= 1
    }
    await loadRelations()
    emit('changed')
  } catch (error) {
    ElMessage.error(errorMessage(error, '版本关系删除失败'))
  } finally {
    deletingId.value = null
  }
}

async function submit(): Promise<void> {
  submitError.value = ''
  result.value = null
  if (!form.new_doc_id || !form.old_doc_id) {
    submitError.value = '请选择新版与旧版政策'
    return
  }
  if (form.new_doc_id === form.old_doc_id) {
    submitError.value = '新版与旧版不能是同一份政策'
    return
  }
  submitting.value = true
  try {
    result.value = await createPolicyRelation({
      new_doc_id: form.new_doc_id,
      old_doc_id: form.old_doc_id,
      relation_type: form.relation_type,
      evidence_clause: form.evidence_clause.trim() || null,
    })
    ElMessage.success(result.value.message)
    await loadRelations()
    emit('changed')
  } catch (error) {
    submitError.value = errorMessage(error, '版本关系登记失败')
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="relation-admin">
    <section class="relation-panel surface">
      <div class="panel-heading">
        <h2>版本沿革登记</h2>
        <span class="panel-kicker">废止替代 · 局部修订</span>
      </div>

      <div class="relation-body">
        <div class="rule-strip">
          <span class="rule-mark" aria-hidden="true">链</span>
          <p>
            「废止替代」会将旧版自动标记为已废止；「局部修订」保留旧版现行状态。
          </p>
        </div>

        <p v-if="loadError" class="form-error">{{ loadError }}</p>

        <div class="relation-types">
          <button
            v-for="option in relationOptions"
            :key="option.value"
            type="button"
            class="relation-type"
            :class="{ active: form.relation_type === option.value }"
            @click="form.relation_type = option.value"
          >
            <strong>{{ option.label }}</strong>
            <small>{{ option.hint }}</small>
          </button>
        </div>

        <div class="document-pair">
          <div class="form-field">
            <span>新版政策</span>
            <el-select
              v-model="form.new_doc_id"
              filterable
              remote
              reserve-keyword
              clearable
              popper-class="relation-policy-popper"
              :remote-method="scheduleNewSearch"
              :loading="newOptionsLoading"
              placeholder="搜索并选择新版政策"
            >
              <el-option
                v-for="policy in newOptions"
                :key="policy.id"
                :label="policyLabel(policy)"
                :value="policy.id"
              >
                <div class="policy-option">
                  <span class="policy-option-title">{{ policy.title }}</span>
                  <span class="policy-option-meta">
                    <span class="status-tag" :class="statusToneClass(policy.status)">
                      {{ policyStatusLabel(policy.status) }}
                    </span>
                    <span>{{ policy.doc_number ?? '未标注文号' }}</span>
                    <span v-if="policy.issue_date">{{ policy.issue_date.slice(0, 4) }} 年</span>
                  </span>
                </div>
              </el-option>
            </el-select>
          </div>

          <button type="button" class="swap-button" title="交换新旧版本" @click="swapDocuments">
            ⇄
          </button>

          <div class="form-field">
            <span>旧版政策</span>
            <el-select
              v-model="form.old_doc_id"
              filterable
              remote
              reserve-keyword
              clearable
              popper-class="relation-policy-popper"
              :remote-method="scheduleOldSearch"
              :loading="oldOptionsLoading"
              :placeholder="oldSearchPlaceholder"
            >
              <el-option
                v-for="policy in oldOptions"
                :key="policy.id"
                :label="policyLabel(policy)"
                :value="policy.id"
              >
                <div class="policy-option">
                  <span class="policy-option-title">{{ policy.title }}</span>
                  <span class="policy-option-meta">
                    <span class="status-tag" :class="statusToneClass(policy.status)">
                      {{ policyStatusLabel(policy.status) }}
                    </span>
                    <span>{{ policy.doc_number ?? '未标注文号' }}</span>
                    <span v-if="policy.issue_date">{{ policy.issue_date.slice(0, 4) }} 年</span>
                  </span>
                </div>
              </el-option>
            </el-select>
          </div>
        </div>

        <p v-if="oldAutoKeyword" class="search-hint">
          旧版候选已按新版核心词「{{ oldAutoKeyword }}」筛选，可继续输入调整。
          <button type="button" class="search-hint-action" @click="showAllOldPolicies">
            显示全部
          </button>
        </p>

        <div class="form-field is-wide">
          <span>废止 / 修订依据条款</span>
          <el-input
            v-model="form.evidence_clause"
            type="textarea"
            :rows="4"
            maxlength="5000"
            resize="none"
            placeholder="粘贴附则原文，例如：自本办法施行之日起，原《……》同时废止。"
          />
        </div>

        <p v-if="submitError" class="form-error">{{ submitError }}</p>

        <div class="form-actions">
          <el-button type="primary" :loading="submitting" @click="submit">
            保存版本关系
          </el-button>
        </div>

        <div v-if="result" class="relation-result">
          <div class="result-head">
            <span class="status-tag is-active">已保存</span>
            <strong>{{ result.message }}</strong>
          </div>
          <div class="result-track">
            <div class="result-node is-new">
              <span>新版 · {{ policyStatusLabel(result.new_status) }}</span>
              <strong>{{ result.relation.new_title }}</strong>
              <small>{{ result.relation.new_doc_number ?? '未标注文号' }}</small>
            </div>
            <div class="result-arrow">
              {{ relationTypeLabel(result.relation.relation_type) }} →
            </div>
            <div class="result-node">
              <span>旧版 · {{ policyStatusLabel(result.old_status) }}</span>
              <strong>{{ result.relation.old_title }}</strong>
              <small>{{ result.relation.old_doc_number ?? '未标注文号' }}</small>
            </div>
          </div>
          <p v-if="result.relation.evidence_clause" class="result-evidence">
            依据：{{ result.relation.evidence_clause }}
          </p>
        </div>
      </div>
    </section>

    <section class="relation-panel surface relation-registry">
      <div class="panel-heading">
        <h2>已登记版本关系</h2>
        <span class="panel-kicker">共 {{ relationTotal }} 条</span>
      </div>

      <div class="registry-toolbar">
        <el-input
          v-model="relationKeywordInput"
          class="registry-keyword"
          clearable
          maxlength="200"
          placeholder="搜索政策名称或关系说明"
          @keydown.enter="applyRelationSearch"
          @clear="applyRelationSearch"
        />
        <el-button size="small" @click="applyRelationSearch">搜索</el-button>
        <el-button size="small" @click="resetRelationSearch">重置</el-button>
      </div>

      <div class="registry-body">
        <div v-if="relationsLoading && !relations.length" class="registry-loading">
          <span v-for="index in 3" :key="index" class="skeleton-line"></span>
        </div>

        <div v-else-if="relationsError" class="registry-error">
          <p>{{ relationsError }}</p>
          <el-button size="small" @click="loadRelations">重试</el-button>
        </div>

        <div v-else-if="!relations.length" class="registry-empty">
          <div class="empty-mark" aria-hidden="true">版</div>
          <strong>{{ relationKeyword ? '没有匹配的版本关系' : '尚未登记版本关系' }}</strong>
          <p>
            {{
              relationKeyword
                ? '可调整搜索关键词后重试。'
                : '在上方选择新旧版政策与关系类型后保存。'
            }}
          </p>
        </div>

        <div v-else class="relation-list">
          <article
            v-for="relation in relations"
            :key="relation.id"
            class="relation-row"
          >
            <div class="relation-track">
              <div class="relation-node is-new">
                <span class="node-role">新版</span>
                <strong>{{ relation.new_title }}</strong>
                <div class="node-meta">
                  <span class="status-tag" :class="statusToneClass(relation.new_status)">
                    {{ policyStatusLabel(relation.new_status) }}
                  </span>
                  <span>{{ relation.new_doc_number ?? '未标注文号' }}</span>
                  <span v-if="relation.new_issue_date">
                    {{ relation.new_issue_date.slice(0, 4) }} 年
                  </span>
                </div>
              </div>

              <div class="relation-arrow">
                <span class="relation-kind">{{ relationTypeLabel(relation.relation_type) }}</span>
                <span aria-hidden="true">→</span>
              </div>

              <div class="relation-node">
                <span class="node-role">旧版</span>
                <strong>{{ relation.old_title }}</strong>
                <div class="node-meta">
                  <span class="status-tag" :class="statusToneClass(relation.old_status)">
                    {{ policyStatusLabel(relation.old_status) }}
                  </span>
                  <span>{{ relation.old_doc_number ?? '未标注文号' }}</span>
                  <span v-if="relation.old_issue_date">
                    {{ relation.old_issue_date.slice(0, 4) }} 年
                  </span>
                </div>
              </div>
            </div>

            <p v-if="relation.evidence_clause" class="relation-evidence">
              依据：{{ truncate(relation.evidence_clause, 120) }}
            </p>
            <p v-else class="relation-evidence is-empty">未登记依据条款</p>

            <div class="relation-row-actions">
              <el-button size="small" @click="compareRelation(relation)">对比</el-button>
              <el-button
                size="small"
                type="danger"
                plain
                :loading="deletingId === relation.id"
                :disabled="deletingId !== null && deletingId !== relation.id"
                @click="removeRelation(relation)"
              >
                删除
              </el-button>
            </div>
          </article>
        </div>
      </div>

      <PaginationBar
        v-if="relationTotal > 0"
        :page="relationPage"
        :pages="relationPages"
        prev-label="上一页"
        next-label="下一页"
        @change="goToRelationPage"
      />
    </section>
  </div>
</template>

<style scoped>
.relation-admin {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.relation-panel {
  overflow: hidden;
}

.panel-heading > h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.4;
}

.relation-body {
  padding: 16px;
}

.rule-strip {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 12px;
  background: var(--indigo-faint);
  border-left: 2px solid var(--indigo);
}

.rule-mark {
  display: grid;
  flex: 0 0 auto;
  width: 23px;
  height: 23px;
  color: #fff;
  background: var(--indigo);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 12px;
  place-items: center;
}

.rule-strip p {
  margin: 0;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.8;
}

.relation-types {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  margin-top: 14px;
}

.relation-type {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 11px 12px;
  text-align: left;
  background: var(--surface);
  border: 1px solid var(--line);
  border-left: 2px solid var(--line-strong);
  cursor: pointer;
  transition:
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.relation-type:hover {
  border-color: var(--line-strong);
}

.relation-type.active {
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.22);
  border-left-color: var(--indigo);
}

.relation-type strong {
  font-family: var(--font-display);
  font-size: 13px;
  font-weight: 600;
}

.relation-type small {
  color: var(--ink-faint);
  font-size: 13px;
  line-height: 1.65;
}

.document-pair {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 34px minmax(0, 1fr);
  gap: 8px;
  align-items: end;
  margin-top: 16px;
}

.swap-button {
  height: 33px;
  color: var(--indigo);
  background: transparent;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  font-size: 16px;
  cursor: pointer;
}

.swap-button:hover {
  background: rgba(184, 59, 42, 0.04);
  border-color: var(--cinnabar-soft);
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin-top: 12px;
}

.document-pair .form-field {
  margin-top: 0;
}

.form-field > span {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
}

.form-field.is-wide {
  margin-top: 14px;
}

.search-hint {
  margin: 7px 0 0;
  color: var(--ink-faint);
  font-size: 12px;
  line-height: 1.65;
}

.search-hint-action {
  padding: 0;
  margin-left: 5px;
  color: var(--indigo);
  background: none;
  border: 0;
  font-family: inherit;
  font-size: 12px;
  text-decoration: underline;
  text-underline-offset: 2px;
  cursor: pointer;
}

.search-hint-action:hover {
  color: var(--indigo-deep);
}

.form-error {
  padding: 9px 11px;
  margin: 12px 0 0;
  color: var(--cinnabar);
  background: rgba(184, 59, 42, 0.04);
  border-left: 2px solid var(--cinnabar);
  font-size: 13px;
}

.form-actions {
  display: flex;
  justify-content: flex-end;
  padding-top: 13px;
  margin-top: 13px;
  border-top: 1px solid var(--line);
}

.relation-result {
  padding: 13px;
  margin-top: 15px;
  background: rgba(30, 58, 95, 0.045);
  border: 1px solid rgba(30, 58, 95, 0.22);
}

.result-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.result-head strong {
  font-family: var(--font-display);
  font-size: 13px;
  font-weight: 600;
}

.result-track {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 70px minmax(0, 1fr);
  gap: 8px;
  align-items: center;
}

.result-node {
  padding: 8px 9px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-left: 2px solid var(--line-strong);
}

.result-node.is-new {
  border-left-color: var(--indigo);
}

.result-node span {
  display: block;
  margin-bottom: 2px;
  color: var(--ink-faint);
  font-size: 12px;
}

.result-node strong {
  display: block;
  font-family: var(--font-display);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.5;
}

.result-node small {
  color: var(--ink-faint);
  font-size: 12px;
}

.result-arrow {
  color: var(--indigo);
  font-size: 12px;
  text-align: center;
}

.result-evidence {
  padding-top: 9px;
  margin: 10px 0 0;
  color: var(--ink-faint);
  border-top: 1px dashed var(--line);
  font-size: 13px;
  line-height: 1.75;
}

.registry-toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  align-items: center;
  padding: 11px 16px;
  border-bottom: 1px solid var(--line);
}

.registry-keyword {
  width: 240px;
}

.registry-body {
  padding: 0 16px 6px;
}

.registry-loading {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 18px 0;
}

.registry-error,
.registry-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 28px 12px;
  color: var(--ink-faint);
  text-align: center;
}

.registry-error p {
  margin: 0 0 4px;
  color: var(--cinnabar);
  font-size: 13px;
}

.registry-empty strong {
  color: var(--ink-soft);
  font-family: var(--font-display);
  font-size: 14px;
  font-weight: 600;
}

.registry-empty p {
  margin: 0;
  font-size: 13px;
}

.registry-empty .empty-mark {
  display: grid;
  width: 34px;
  height: 34px;
  margin-bottom: 4px;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 14px;
  place-items: center;
}

.relation-list {
  display: flex;
  flex-direction: column;
}

.relation-row {
  padding: 14px 0;
  border-top: 1px solid var(--line);
}

.relation-row:first-child {
  border-top: 0;
}

.relation-track {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 76px minmax(0, 1fr);
  gap: 8px;
  align-items: center;
}

.relation-node {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  padding: 9px 11px;
  background: var(--surface-strong);
  border: 1px solid var(--line);
  border-left: 2px solid var(--line-strong);
}

.relation-node.is-new {
  border-left-color: var(--indigo);
}

.node-role {
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 11px;
  letter-spacing: 0.04em;
}

.relation-node strong {
  font-family: var(--font-display);
  font-size: 13.5px;
  font-weight: 600;
  line-height: 1.5;
}

.node-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 8px;
  align-items: center;
  color: var(--ink-faint);
  font-size: 11.5px;
}

.node-meta .status-tag {
  padding: 1px 7px;
  font-size: 11px;
}

.relation-arrow {
  display: flex;
  flex-direction: column;
  gap: 2px;
  align-items: center;
  color: var(--indigo);
  font-size: 15px;
}

.relation-kind {
  color: var(--ink-faint);
  font-size: 11px;
  white-space: nowrap;
}

.relation-evidence {
  margin: 8px 0 0;
  color: var(--ink-faint);
  font-size: 12.5px;
  line-height: 1.7;
}

.relation-evidence.is-empty {
  opacity: 0.75;
}

.relation-row-actions {
  display: flex;
  justify-content: flex-end;
  gap: 6px;
  margin-top: 8px;
}

.policy-option {
  display: flex;
  flex-direction: column;
  gap: 2px;
  line-height: 1.45;
}

.policy-option-title {
  overflow: hidden;
  color: var(--ink-soft);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.policy-option-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 8px;
  align-items: center;
  color: var(--ink-faint);
  font-size: 11.5px;
}

.policy-option-meta .status-tag {
  padding: 1px 7px;
  font-size: 10.5px;
}

@media (max-width: 760px) {
  .relation-types,
  .document-pair {
    grid-template-columns: 1fr;
  }

  .registry-keyword {
    width: 100%;
  }

  .swap-button {
    justify-self: end;
    width: 36px;
  }

  .result-track,
  .relation-track {
    grid-template-columns: 1fr;
  }

  .result-arrow,
  .relation-arrow {
    flex-direction: row;
    justify-content: flex-start;
    text-align: left;
  }
}
</style>

<style>
/* 下拉弹层被 teleport 到 body，需用 popper-class 限定作用域放开两行选项高度。 */
.relation-policy-popper .el-select-dropdown__item {
  height: auto;
  min-height: 34px;
  padding: 6px 12px;
  line-height: 1.45;
}
</style>
