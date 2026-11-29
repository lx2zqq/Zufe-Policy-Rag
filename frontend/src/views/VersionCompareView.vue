<script setup lang="ts">
import { nextTick, onMounted, reactive, ref, computed } from 'vue'

import {
  comparePolicies,
  getPolicy,
  listPolicies,
} from '@/api/policies'
import type {
  ClauseDiffItem,
  PolicyCompareResponse,
  PolicyDetailResponse,
  PolicyListItem,
  PolicyRelationLink,
  PolicySourcePortal,
  PolicyStatus,
} from '@/api/policies'
import {
  POLICY_STATUS_LABELS,
  RELATION_TYPE_LABELS,
  SOURCE_PORTAL_LABELS,
  errorMessage,
  formatDate,
  statusToneClass,
} from '@/utils/display'

interface DiffRow {
  key: string
  kind: 'changed' | 'added' | 'removed'
  oldItem?: ClauseDiffItem
  newItem?: ClauseDiffItem
}

const filters = reactive<{
  status: PolicyStatus | ''
  source_portal: PolicySourcePortal | ''
  category: string
  keyword: string
}>({
  status: '',
  source_portal: '',
  category: '',
  keyword: '',
})

const result = ref({
  items: [] as PolicyListItem[],
  page: 1,
  page_size: 10,
  total: 0,
  pages: 0,
})
const loading = ref(false)
const listError = ref('')

const allPolicies = ref<PolicyListItem[]>([])
const allLoading = ref(false)

const detailVisible = ref(false)
const detailLoading = ref(false)
const detailError = ref('')
const detail = ref<PolicyDetailResponse | null>(null)

const compareOldId = ref<number | null>(null)
const compareNewId = ref<number | null>(null)
const comparison = ref<PolicyCompareResponse | null>(null)
const compareLoading = ref(false)
const compareError = ref('')
const diffAnchor = ref<HTMLElement | null>(null)

const statusOptions: Array<{ value: PolicyStatus | ''; label: string }> = [
  { value: '', label: '全部效力' },
  { value: 'effective', label: POLICY_STATUS_LABELS.effective },
  { value: 'repealed', label: POLICY_STATUS_LABELS.repealed },
  { value: 'pending_review', label: POLICY_STATUS_LABELS.pending_review },
]

const sourceOptions: Array<{ value: PolicySourcePortal | ''; label: string }> = [
  { value: '', label: '全部来源' },
  { value: 'open', label: SOURCE_PORTAL_LABELS.open },
  { value: 'xsgl', label: SOURCE_PORTAL_LABELS.xsgl },
  { value: 'jwc', label: SOURCE_PORTAL_LABELS.jwc },
]

const categoryOptions = computed(() =>
  Array.from(
    new Set(
      allPolicies.value
        .map((policy) => policy.category)
        .filter((category): category is string => Boolean(category)),
    ),
  ).sort(),
)

const pageNumbers = computed(() => {
  const total = result.value.pages
  if (!total) {
    return []
  }
  const current = result.value.page
  const start = Math.max(1, Math.min(current - 2, total - 4))
  const end = Math.min(total, start + 4)
  const pages: number[] = []
  for (let page = start; page <= end; page += 1) {
    pages.push(page)
  }
  return pages
})

const diffRows = computed<DiffRow[]>(() => {
  if (!comparison.value) {
    return []
  }
  const rows: DiffRow[] = []
  comparison.value.changed.forEach((item, index) => {
    rows.push({
      key: `changed-${index}`,
      kind: 'changed',
      oldItem: item,
      newItem: item,
    })
  })
  comparison.value.removed.forEach((item, index) => {
    rows.push({ key: `removed-${index}`, kind: 'removed', oldItem: item })
  })
  comparison.value.added.forEach((item, index) => {
    rows.push({ key: `added-${index}`, kind: 'added', newItem: item })
  })
  return rows
})

onMounted(() => {
  void loadAllPolicies()
  void loadPolicies()
})

async function loadAllPolicies(): Promise<void> {
  allLoading.value = true
  try {
    const response = await listPolicies({ page: 1, page_size: 100 })
    allPolicies.value = response.items
  } catch {
    allPolicies.value = []
  } finally {
    allLoading.value = false
  }
}

async function loadPolicies(): Promise<void> {
  loading.value = true
  listError.value = ''
  try {
    const response = await listPolicies({
      page: result.value.page,
      page_size: result.value.page_size,
      status: filters.status || undefined,
      source_portal: filters.source_portal || undefined,
      category: filters.category || undefined,
      keyword: filters.keyword.trim() || undefined,
    })
    result.value = response
  } catch (error) {
    listError.value = errorMessage(error, '政策列表加载失败')
  } finally {
    loading.value = false
  }
}

function applyFilters(): void {
  result.value.page = 1
  void loadPolicies()
}

function resetFilters(): void {
  filters.status = ''
  filters.source_portal = ''
  filters.category = ''
  filters.keyword = ''
  result.value.page = 1
  void loadPolicies()
}

function goToPage(page: number): void {
  if (page < 1 || page > result.value.pages || page === result.value.page) {
    return
  }
  result.value.page = page
  void loadPolicies()
}

function policyLabel(policy: PolicyListItem): string {
  return policy.doc_number ? `${policy.title} · ${policy.doc_number}` : policy.title
}

function setAsOld(policy: PolicyListItem): void {
  compareOldId.value = policy.id
}

function setAsNew(policy: PolicyListItem): void {
  compareNewId.value = policy.id
}

async function openDetail(docId: number): Promise<void> {
  detailVisible.value = true
  detailLoading.value = true
  detailError.value = ''
  detail.value = null
  try {
    detail.value = await getPolicy(docId)
  } catch (error) {
    detailError.value = errorMessage(error, '政策详情加载失败')
  } finally {
    detailLoading.value = false
  }
}

async function runCompare(): Promise<void> {
  if (!compareOldId.value || !compareNewId.value) {
    compareError.value = '请先选择旧版与新版政策'
    return
  }
  if (compareOldId.value === compareNewId.value) {
    compareError.value = '旧版与新版不能是同一份政策'
    return
  }
  compareLoading.value = true
  compareError.value = ''
  comparison.value = null
  try {
    comparison.value = await comparePolicies(compareOldId.value, compareNewId.value)
    await nextTick()
    diffAnchor.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch (error) {
    compareError.value = errorMessage(error, '版本对比失败')
  } finally {
    compareLoading.value = false
  }
}

function compareFromRelation(relation: PolicyRelationLink): void {
  compareOldId.value = relation.old_doc_id
  compareNewId.value = relation.new_doc_id
  detailVisible.value = false
  void runCompare()
}

function relationPartner(relation: PolicyRelationLink, side: 'old' | 'new'): string {
  return side === 'old'
    ? `${relation.old_title}${relation.old_doc_number ? ` · ${relation.old_doc_number}` : ''}`
    : `${relation.new_title}${relation.new_doc_number ? ` · ${relation.new_doc_number}` : ''}`
}

function rowKindLabel(row: DiffRow): string {
  if (row.kind === 'added') {
    return '新增'
  }
  if (row.kind === 'removed') {
    return '删除'
  }
  return '修改'
}

function similarityLabel(item?: ClauseDiffItem): string {
  if (!item || item.similarity === null || item.similarity === undefined) {
    return ''
  }
  return `${Math.round(item.similarity * 100)}%`
}
</script>

<template>
  <section class="page version-page">
    <header class="page-head">
      <div>
        <span class="folio">02 / 政策版本</span>
        <h1>版本更替，条款有迹。</h1>
        <p class="page-subtitle">
          沿废止关系链对照新旧版本，逐条定位新增、删除与修改。
        </p>
      </div>
      <span class="phase-chip">Phase 5 · 条款级 Diff</span>
    </header>

    <section class="version-toolbar surface">
      <div class="toolbar-filters">
        <el-select
          v-model="filters.status"
          class="toolbar-select"
          placeholder="全部效力"
          @change="applyFilters"
        >
          <el-option
            v-for="option in statusOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>

        <el-select
          v-model="filters.source_portal"
          class="toolbar-select"
          placeholder="全部来源"
          @change="applyFilters"
        >
          <el-option
            v-for="option in sourceOptions"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>

        <el-select
          v-model="filters.category"
          class="toolbar-select"
          clearable
          placeholder="全部分类"
          :loading="allLoading"
          @change="applyFilters"
        >
          <el-option
            v-for="category in categoryOptions"
            :key="category"
            :label="category"
            :value="category"
          />
        </el-select>

        <el-input
          v-model="filters.keyword"
          class="toolbar-keyword"
          clearable
          placeholder="标题、文号或分类关键词"
          @keydown.enter="applyFilters"
        />
        <el-button type="primary" @click="applyFilters">检索</el-button>
        <el-button @click="resetFilters">重置</el-button>
      </div>
      <span class="toolbar-note">
        共 {{ result.total }} 份 · 第 {{ result.page }} / {{ result.pages || 1 }} 页
      </span>
    </section>

    <div class="catalog-layout">
      <section class="policy-catalog surface">
        <div class="panel-heading">
          <h2>政策目录</h2>
          <span class="panel-kicker">按效力与发文时间排序</span>
        </div>

        <div v-if="loading" class="catalog-loading">
          <div v-for="index in 5" :key="index" class="loading-row">
            <span class="skeleton-line short"></span>
            <span class="skeleton-line"></span>
          </div>
        </div>

        <p v-else-if="listError" class="catalog-error">{{ listError }}</p>

        <div v-else-if="!result.items.length" class="empty">
          <div>
            <div class="empty-mark" aria-hidden="true">档</div>
            <strong>没有匹配的政策</strong>
            <p>调整筛选条件或关键词后重试。</p>
          </div>
        </div>

        <div v-else class="policy-list">
          <article
            v-for="policy in result.items"
            :key="policy.id"
            class="policy-row"
          >
            <div class="policy-main">
              <div class="policy-title-row">
                <span class="status-tag" :class="statusToneClass(policy.status)">
                  {{ POLICY_STATUS_LABELS[policy.status] }}
                </span>
                <button
                  type="button"
                  class="policy-title"
                  @click="openDetail(policy.id)"
                >
                  {{ policy.title }}
                </button>
              </div>
              <p class="policy-number">{{ policy.doc_number ?? '未标注文号' }}</p>
              <div class="policy-meta">
                <span>{{ SOURCE_PORTAL_LABELS[policy.source_portal] }}</span>
                <span v-if="policy.category">{{ policy.category }}</span>
                <span>发文 {{ formatDate(policy.issue_date) }}</span>
                <span>适用 {{ policy.applicable_grades.join('、') || '未标注' }}</span>
              </div>
            </div>
            <div class="policy-actions">
              <button type="button" @click="setAsOld(policy)">设为旧版</button>
              <button type="button" @click="setAsNew(policy)">设为新版</button>
              <button type="button" class="is-detail" @click="openDetail(policy.id)">
                详情
              </button>
            </div>
          </article>
        </div>

        <footer v-if="result.pages > 1" class="catalog-foot">
          <button type="button" :disabled="result.page <= 1" @click="goToPage(result.page - 1)">
            上一页
          </button>
          <button
            v-for="page in pageNumbers"
            :key="page"
            type="button"
            :class="{ active: page === result.page }"
            @click="goToPage(page)"
          >
            {{ page }}
          </button>
          <button
            type="button"
            :disabled="result.page >= result.pages"
            @click="goToPage(result.page + 1)"
          >
            下一页
          </button>
        </footer>
      </section>

      <section class="compare-workbench surface">
        <div class="panel-heading">
          <h2>条款级对比</h2>
          <span class="panel-kicker">新增 / 删除 / 修改</span>
        </div>

        <div class="compare-controls">
          <div class="compare-field">
            <span class="compare-label">旧版</span>
            <el-select
              v-model="compareOldId"
              filterable
              clearable
              placeholder="选择旧版政策"
              :loading="allLoading"
            >
              <el-option
                v-for="policy in allPolicies"
                :key="policy.id"
                :label="policyLabel(policy)"
                :value="policy.id"
              />
            </el-select>
          </div>

          <span class="compare-arrow" aria-hidden="true">→</span>

          <div class="compare-field">
            <span class="compare-label">新版</span>
            <el-select
              v-model="compareNewId"
              filterable
              clearable
              placeholder="选择新版政策"
              :loading="allLoading"
            >
              <el-option
                v-for="policy in allPolicies"
                :key="policy.id"
                :label="policyLabel(policy)"
                :value="policy.id"
              />
            </el-select>
          </div>

          <el-button type="primary" :loading="compareLoading" @click="runCompare">
            开始对比
          </el-button>
        </div>

        <p v-if="compareError" class="compare-error">{{ compareError }}</p>

        <div v-if="!comparison" class="compare-empty">
          <span class="compare-glyph" aria-hidden="true">版</span>
          <div>
            <strong>选择两份政策开始条款对照</strong>
            <p>也可以打开政策详情，从废止关系链一键对比新旧版本。</p>
          </div>
        </div>

        <div v-else ref="diffAnchor" class="compare-result">
          <div class="compare-summary">
            <article class="summary-card is-old">
              <span class="summary-kicker">旧版 · 已废止或历史版本</span>
              <h3>{{ comparison.old_document.title }}</h3>
              <p>{{ comparison.old_document.doc_number ?? '未标注文号' }}</p>
              <span>{{ comparison.old_clause_count }} 条条款</span>
            </article>
            <article class="summary-card is-new">
              <span class="summary-kicker">新版 · 当前对照版本</span>
              <h3>{{ comparison.new_document.title }}</h3>
              <p>{{ comparison.new_document.doc_number ?? '未标注文号' }}</p>
              <span>{{ comparison.new_clause_count }} 条条款</span>
            </article>
          </div>

          <div class="compare-stats">
            <span class="is-changed">修改 {{ comparison.changed.length }}</span>
            <span class="is-added">新增 {{ comparison.added.length }}</span>
            <span class="is-removed">删除 {{ comparison.removed.length }}</span>
            <span>未变 {{ comparison.unchanged_count }}</span>
          </div>

          <div v-if="comparison.relations.length" class="relation-note">
            <span aria-hidden="true">链</span>
            <p>
              已识别 {{ comparison.relations.length }} 条版本关系：
              {{ comparison.relations.map((item) => RELATION_TYPE_LABELS[item.relation_type]).join('、') }}
            </p>
          </div>

          <div v-if="!diffRows.length" class="diff-blank">
            两份政策的条款内容未检测到差异。
          </div>

          <div v-else class="diff-board">
            <div class="diff-board-head">
              <span>旧版条款</span>
              <span class="diff-board-mark">变更</span>
              <span>新版条款</span>
            </div>

            <article
              v-for="row in diffRows"
              :key="row.key"
              class="diff-row"
              :class="`is-${row.kind}`"
            >
              <div class="diff-side is-old" :class="{ 'is-empty': !row.oldItem }">
                <template v-if="row.oldItem">
                  <span class="clause-label">
                    {{ row.oldItem.clause_number ?? '未编号' }}
                    <small v-if="row.oldItem.section_title">{{ row.oldItem.section_title }}</small>
                  </span>
                  <p>{{ row.oldItem.old_content ?? '（无旧版内容）' }}</p>
                </template>
                <span v-else class="empty-side">—</span>
              </div>

              <div class="diff-marker">
                <span :class="`is-${row.kind}`">{{ rowKindLabel(row) }}</span>
                <small v-if="row.kind === 'changed'">{{ similarityLabel(row.newItem) }}</small>
              </div>

              <div class="diff-side is-new" :class="{ 'is-empty': !row.newItem }">
                <template v-if="row.newItem">
                  <span class="clause-label">
                    {{ row.newItem.clause_number ?? '未编号' }}
                    <small v-if="row.newItem.section_title">{{ row.newItem.section_title }}</small>
                  </span>
                  <p>{{ row.newItem.new_content ?? '（无新版内容）' }}</p>
                </template>
                <span v-else class="empty-side">—</span>
              </div>
            </article>
          </div>
        </div>
      </section>
    </div>

    <el-dialog
      v-model="detailVisible"
      width="min(900px, 94vw)"
      top="5vh"
      class="policy-dialog"
      destroy-on-close
    >
      <template #header>
        <div class="dialog-heading">
          <span class="folio">政策原文</span>
          <h2>{{ detail?.document.title ?? '政策详情' }}</h2>
          <p v-if="detail">
            {{ detail.document.doc_number ?? '未标注文号' }} ·
            {{ SOURCE_PORTAL_LABELS[detail.document.source_portal] }}
          </p>
        </div>
      </template>

      <div v-if="detailLoading" class="detail-loading">
        <span class="skeleton-line"></span>
        <span class="skeleton-line medium"></span>
        <span class="skeleton-line"></span>
      </div>

      <p v-else-if="detailError" class="detail-error">{{ detailError }}</p>

      <div v-else-if="detail" class="detail-body">
        <div class="detail-meta">
          <div>
            <span>效力状态</span>
            <strong class="status-tag" :class="statusToneClass(detail.document.status)">
              {{ POLICY_STATUS_LABELS[detail.document.status] }}
            </strong>
          </div>
          <div><span>发文日期</span><strong>{{ formatDate(detail.document.issue_date) }}</strong></div>
          <div><span>生效日期</span><strong>{{ formatDate(detail.document.effective_date) }}</strong></div>
          <div><span>分类</span><strong>{{ detail.document.category ?? '未标注' }}</strong></div>
          <div><span>适用年级</span><strong>{{ detail.document.applicable_grades.join('、') || '未标注' }}</strong></div>
          <div><span>适用类别</span><strong>{{ detail.document.applicable_student_types.join('、') || '未标注' }}</strong></div>
        </div>

        <a
          v-if="detail.document.source_url"
          class="detail-link"
          :href="detail.document.source_url"
          target="_blank"
          rel="noopener noreferrer"
        >
          查看官方原文 ↗
        </a>

        <section v-if="detail.relations.length" class="relation-section">
          <div class="section-label"><span>废止与修订关系</span><i></i></div>
          <article
            v-for="relation in detail.relations"
            :key="relation.id"
            class="relation-card"
          >
            <div class="relation-track">
              <div class="relation-node">
                <span>旧版</span>
                <strong>{{ relationPartner(relation, 'old') }}</strong>
              </div>
              <div class="relation-link">
                <span>{{ RELATION_TYPE_LABELS[relation.relation_type] }}</span>
                <i aria-hidden="true"></i>
              </div>
              <div class="relation-node is-new">
                <span>新版</span>
                <strong>{{ relationPartner(relation, 'new') }}</strong>
              </div>
            </div>
            <p v-if="relation.evidence_clause" class="relation-evidence">
              依据：{{ relation.evidence_clause }}
            </p>
            <button
              type="button"
              class="relation-compare"
              @click="compareFromRelation(relation)"
            >
              一键对比新旧版本
            </button>
          </article>
        </section>

        <section class="clause-section">
          <div class="section-label">
            <span>完整条款 · {{ detail.chunks.length }} 条</span>
            <i></i>
          </div>
          <article
            v-for="chunk in detail.chunks"
            :key="chunk.id"
            class="clause-row"
          >
            <span class="clause-index">{{ chunk.clause_number ?? '未编号' }}</span>
            <div>
              <h4 v-if="chunk.section_title">{{ chunk.section_title }}</h4>
              <p>{{ chunk.content }}</p>
            </div>
          </article>
        </section>

        <section v-if="detail.version_chain.length > 1" class="chain-section">
          <div class="section-label"><span>版本链路</span><i></i></div>
          <div class="chain-list">
            <button
              v-for="item in detail.version_chain"
              :key="item.id"
              type="button"
              class="chain-item"
              :class="{ active: item.id === detail.document.id }"
              @click="openDetail(item.id)"
            >
              <span class="status-tag" :class="statusToneClass(item.status)">
                {{ POLICY_STATUS_LABELS[item.status] }}
              </span>
              <strong>{{ item.title }}</strong>
              <small>{{ item.doc_number ?? '未标注文号' }}</small>
            </button>
          </div>
        </section>
      </div>
    </el-dialog>
  </section>
</template>

<style scoped>
.version-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px 18px;
  padding: 12px 16px;
  margin-bottom: 14px;
  box-shadow: none;
}

.toolbar-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.toolbar-select {
  width: 130px;
}

.toolbar-keyword {
  width: 220px;
}

.toolbar-note {
  color: var(--ink-faint);
  font-size: 10px;
  letter-spacing: 0.03em;
  white-space: nowrap;
}

.catalog-layout {
  display: grid;
  grid-template-columns: minmax(0, 0.9fr) minmax(0, 1.1fr);
  gap: 14px;
  align-items: start;
}

.policy-catalog,
.compare-workbench {
  overflow: hidden;
}

.catalog-loading {
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding: 24px 20px;
}

.loading-row {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.loading-row .short {
  width: 42%;
}

.catalog-error {
  padding: 26px 20px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 11px;
}

.policy-list {
  display: flex;
  flex-direction: column;
}

.policy-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 13px 16px;
  border-bottom: 1px solid var(--line);
  transition: background-color 0.18s ease;
}

.policy-row:last-child {
  border-bottom: 0;
}

.policy-row:hover {
  background: rgba(25, 36, 31, 0.025);
}

.policy-main {
  min-width: 0;
}

.policy-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 7px;
}

.policy-title {
  padding: 0;
  color: var(--ink);
  font-family: var(--font-display);
  font-size: 14px;
  font-weight: 600;
  text-align: left;
  background: transparent;
  border: 0;
  cursor: pointer;
}

.policy-title:hover {
  color: var(--cinnabar);
  text-decoration: underline;
  text-underline-offset: 3px;
}

.policy-number {
  margin: 3px 0 0;
  color: var(--ink-faint);
  font-size: 9px;
  letter-spacing: 0.03em;
}

.policy-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  margin-top: 6px;
  color: var(--ink-faint);
  font-size: 9px;
}

.policy-meta span {
  position: relative;
}

.policy-meta span + span::before {
  margin-right: 10px;
  content: '·';
}

.policy-actions {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 4px;
  justify-content: flex-end;
}

.policy-actions button {
  padding: 3px 7px;
  color: var(--ink-faint);
  background: transparent;
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 8px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    border-color 0.18s ease;
}

.policy-actions button:hover {
  color: var(--cinnabar);
  border-color: var(--cinnabar-soft);
}

.policy-actions button.is-detail {
  color: var(--ink-soft);
  border-color: var(--line-strong);
}

.catalog-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 4px;
  padding: 12px;
  border-top: 1px solid var(--line);
}

.catalog-foot button {
  min-width: 26px;
  padding: 4px 7px;
  color: var(--ink-faint);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 2px;
  font-size: 9px;
  cursor: pointer;
}

.catalog-foot button:hover:not(:disabled) {
  color: var(--ink);
  border-color: var(--line);
}

.catalog-foot button.active {
  color: var(--surface-strong);
  background: var(--ink);
}

.catalog-foot button:disabled {
  cursor: not-allowed;
  opacity: 0.35;
}

.compare-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 9px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--line);
}

.compare-field {
  display: flex;
  flex: 1 1 180px;
  flex-direction: column;
  gap: 5px;
  min-width: 150px;
}

.compare-label {
  color: var(--ink-faint);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.1em;
}

.compare-arrow {
  padding-bottom: 8px;
  color: var(--cinnabar);
  font-family: Georgia, serif;
  font-size: 17px;
}

.compare-error {
  padding: 9px 16px;
  margin: 0;
  color: var(--cinnabar);
  background: rgba(159, 49, 40, 0.04);
  border-bottom: 1px solid rgba(159, 49, 40, 0.14);
  font-size: 10px;
}

.compare-empty {
  display: flex;
  align-items: center;
  gap: 14px;
  min-height: 260px;
  padding: 30px;
}

.compare-glyph {
  display: grid;
  flex: 0 0 auto;
  width: 52px;
  height: 52px;
  color: var(--cinnabar);
  border: 1px solid rgba(159, 49, 40, 0.28);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 21px;
  place-items: center;
}

.compare-empty strong {
  display: block;
  font-family: var(--font-display);
  font-size: 17px;
  font-weight: 600;
}

.compare-empty p {
  margin: 5px 0 0;
  color: var(--ink-faint);
  font-size: 10px;
  line-height: 1.8;
}

.compare-result {
  padding-bottom: 6px;
}

.compare-summary {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  padding: 14px 16px 10px;
}

.summary-card {
  padding: 12px 13px;
  background: rgba(25, 36, 31, 0.025);
  border: 1px solid var(--line);
  border-top: 2px solid var(--line-strong);
}

.summary-card.is-new {
  border-top-color: var(--cinnabar);
}

.summary-kicker {
  display: block;
  margin-bottom: 5px;
  color: var(--ink-faint);
  font-size: 8px;
  font-weight: 600;
  letter-spacing: 0.08em;
}

.summary-card h3 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.45;
}

.summary-card p {
  margin: 3px 0 5px;
  color: var(--ink-faint);
  font-size: 9px;
}

.summary-card > span:last-child {
  color: var(--ink-soft);
  font-size: 9px;
}

.compare-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 0 16px 12px;
}

.compare-stats span {
  padding: 3px 8px;
  color: var(--ink-faint);
  background: rgba(25, 36, 31, 0.04);
  border-radius: 999px;
  font-size: 9px;
}

.compare-stats .is-changed {
  color: #8a5a1c;
  background: rgba(170, 134, 82, 0.12);
}

.compare-stats .is-added {
  color: var(--moss);
  background: rgba(81, 107, 89, 0.1);
}

.compare-stats .is-removed {
  color: var(--cinnabar);
  background: rgba(159, 49, 40, 0.07);
}

.relation-note {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  padding: 9px 12px;
  margin: 0 16px 12px;
  color: var(--ink-soft);
  background: rgba(170, 134, 82, 0.07);
  border-left: 2px solid var(--gold);
  font-size: 9px;
  line-height: 1.7;
}

.relation-note span {
  display: grid;
  flex: 0 0 auto;
  width: 19px;
  height: 19px;
  color: var(--surface-strong);
  background: var(--gold);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 9px;
  place-items: center;
}

.relation-note p {
  margin: 0;
}

.diff-blank {
  padding: 30px 16px;
  color: var(--ink-faint);
  font-size: 10px;
  text-align: center;
}

.diff-board {
  border-top: 1px solid var(--line);
}

.diff-board-head {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 58px minmax(0, 1fr);
  gap: 8px;
  padding: 8px 16px;
  color: var(--ink-faint);
  background: rgba(25, 36, 31, 0.03);
  font-size: 8px;
  font-weight: 600;
  letter-spacing: 0.1em;
}

.diff-board-head span:last-child {
  text-align: right;
}

.diff-board-mark {
  text-align: center;
}

.diff-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 58px minmax(0, 1fr);
  gap: 8px;
  padding: 10px 16px;
  border-top: 1px solid var(--line);
}

.diff-side {
  min-width: 0;
  padding: 9px 10px;
  border: 1px solid var(--line);
  border-left: 2px solid var(--line);
}

.diff-row.is-removed .diff-side.is-old {
  background: rgba(159, 49, 40, 0.045);
  border-left-color: var(--cinnabar);
}

.diff-row.is-added .diff-side.is-new {
  background: rgba(81, 107, 89, 0.055);
  border-left-color: var(--moss);
}

.diff-row.is-changed .diff-side {
  background: rgba(170, 134, 82, 0.055);
  border-left-color: var(--gold);
}

.diff-side.is-empty {
  display: grid;
  min-height: 48px;
  background: transparent;
  border-style: dashed;
  place-items: center;
}

.empty-side {
  color: var(--ink-faint);
  font-family: Georgia, serif;
  font-size: 13px;
}

.clause-label {
  display: block;
  margin-bottom: 5px;
  color: var(--ink-faint);
  font-family: var(--font-display);
  font-size: 9px;
  letter-spacing: 0.06em;
}

.clause-label small {
  margin-left: 5px;
  color: var(--ink-faint);
  font-family: var(--font-sans);
  font-size: 8px;
}

.diff-side p {
  max-height: 240px;
  padding-right: 2px;
  margin: 0;
  overflow: auto;
  color: var(--ink-soft);
  font-size: 10px;
  line-height: 1.75;
  overflow-wrap: anywhere;
}

.diff-marker {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 3px;
  padding-top: 8px;
}

.diff-marker span {
  padding: 2px 5px;
  border-radius: 999px;
  font-size: 8px;
  font-weight: 600;
}

.diff-marker span.is-changed {
  color: #8a5a1c;
  background: rgba(170, 134, 82, 0.14);
}

.diff-marker span.is-added {
  color: var(--moss);
  background: rgba(81, 107, 89, 0.12);
}

.diff-marker span.is-removed {
  color: var(--cinnabar);
  background: rgba(159, 49, 40, 0.09);
}

.diff-marker small {
  color: var(--ink-faint);
  font-size: 8px;
}

.dialog-heading {
  padding-right: 20px;
}

.dialog-heading .folio {
  margin-bottom: 5px;
  font-size: 9px;
}

.dialog-heading h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 22px;
  font-weight: 600;
  line-height: 1.35;
}

.dialog-heading p {
  margin: 4px 0 0;
  color: var(--ink-faint);
  font-size: 10px;
}

.detail-loading {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 20px 0;
}

.detail-loading .medium {
  width: 72%;
}

.detail-error {
  color: var(--cinnabar);
  font-size: 11px;
}

.detail-meta {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 9px;
  padding: 12px;
  background: rgba(25, 36, 31, 0.025);
  border: 1px solid var(--line);
}

.detail-meta > div {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.detail-meta span {
  color: var(--ink-faint);
  font-size: 9px;
}

.detail-meta strong {
  color: var(--ink-soft);
  font-size: 10px;
  font-weight: 600;
}

.detail-link {
  display: inline-block;
  margin-top: 10px;
  color: var(--cinnabar);
  font-size: 10px;
  font-weight: 600;
}

.detail-link:hover {
  text-decoration: underline;
}

.section-label {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 22px 0 10px;
  color: var(--ink-faint);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.1em;
}

.section-label i {
  flex: 1;
  height: 1px;
  background: var(--line);
}

.relation-card {
  padding: 12px;
  margin-bottom: 9px;
  background: rgba(251, 248, 241, 0.7);
  border: 1px solid var(--line);
}

.relation-track {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 74px minmax(0, 1fr);
  gap: 8px;
  align-items: center;
}

.relation-node {
  min-width: 0;
  padding: 8px 9px;
  background: rgba(25, 36, 31, 0.025);
  border-left: 2px solid var(--line-strong);
}

.relation-node.is-new {
  border-left-color: var(--cinnabar);
}

.relation-node span {
  display: block;
  margin-bottom: 3px;
  color: var(--ink-faint);
  font-size: 8px;
}

.relation-node strong {
  font-family: var(--font-display);
  font-size: 12px;
  font-weight: 600;
  line-height: 1.45;
}

.relation-link {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 5px;
  color: var(--cinnabar);
  font-size: 8px;
  letter-spacing: 0.08em;
}

.relation-link i {
  width: 100%;
  height: 1px;
  background: linear-gradient(90deg, transparent, var(--cinnabar-soft), transparent);
}

.relation-evidence {
  padding-top: 8px;
  margin: 9px 0 0;
  color: var(--ink-faint);
  border-top: 1px dashed var(--line);
  font-size: 9px;
  line-height: 1.7;
}

.relation-compare {
  padding: 5px 9px;
  margin-top: 9px;
  color: var(--surface-strong);
  background: var(--cinnabar);
  border: 0;
  border-radius: 2px;
  font-size: 9px;
  cursor: pointer;
}

.relation-compare:hover {
  background: var(--cinnabar-deep);
}

.clause-row {
  display: grid;
  grid-template-columns: 64px minmax(0, 1fr);
  gap: 10px;
  padding: 10px 2px;
  border-bottom: 1px solid var(--line);
}

.clause-index {
  color: var(--cinnabar);
  font-family: var(--font-display);
  font-size: 10px;
  letter-spacing: 0.04em;
}

.clause-row h4 {
  margin: 0 0 3px;
  color: var(--ink-faint);
  font-size: 9px;
  font-weight: 600;
}

.clause-row p {
  margin: 0;
  color: var(--ink-soft);
  font-size: 11px;
  line-height: 1.8;
  white-space: pre-wrap;
}

.chain-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.chain-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 150px;
  padding: 8px 10px;
  text-align: left;
  background: rgba(25, 36, 31, 0.025);
  border: 1px solid var(--line);
  border-radius: 2px;
  cursor: pointer;
}

.chain-item.active {
  border-color: rgba(159, 49, 40, 0.35);
  background: rgba(159, 49, 40, 0.04);
}

.chain-item .status-tag {
  align-self: flex-start;
  margin-bottom: 2px;
  font-size: 8px;
}

.chain-item strong {
  font-size: 10px;
  font-weight: 600;
}

.chain-item small {
  color: var(--ink-faint);
  font-size: 8px;
}

:deep(.policy-dialog) {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 3px;
}

:deep(.policy-dialog .el-dialog__header) {
  padding: 18px 20px 12px;
  margin-right: 0;
  border-bottom: 1px solid var(--line);
}

:deep(.policy-dialog .el-dialog__body) {
  max-height: 72vh;
  padding: 16px 20px 22px;
  overflow: auto;
}

@media (max-width: 1100px) {
  .catalog-layout {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 760px) {
  .toolbar-filters {
    width: 100%;
  }

  .toolbar-select,
  .toolbar-keyword {
    flex: 1 1 130px;
    width: auto;
  }

  .policy-row {
    align-items: flex-start;
    flex-direction: column;
  }

  .policy-actions {
    justify-content: flex-start;
  }

  .compare-controls {
    align-items: stretch;
    flex-direction: column;
  }

  .compare-arrow {
    display: none;
  }

  .compare-summary,
  .detail-meta {
    grid-template-columns: 1fr;
  }

  .diff-board-head,
  .diff-row {
    grid-template-columns: 1fr;
  }

  .diff-board-head {
    display: none;
  }

  .diff-marker {
    align-items: flex-start;
    flex-direction: row;
    padding-top: 0;
  }

  .relation-track {
    grid-template-columns: 1fr;
  }

  .relation-link {
    flex-direction: row;
  }

  .relation-link i {
    display: none;
  }

  .clause-row {
    grid-template-columns: 1fr;
    gap: 4px;
  }
}
</style>
