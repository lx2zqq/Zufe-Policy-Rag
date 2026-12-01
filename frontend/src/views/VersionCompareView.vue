<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'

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

type ViewMode = 'reader' | 'compare'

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

const detail = ref<PolicyDetailResponse | null>(null)
const detailLoading = ref(false)
const detailError = ref('')

const viewMode = ref<ViewMode>('reader')
const compareOldId = ref<number | null>(null)
const compareNewId = ref<number | null>(null)
const comparison = ref<PolicyCompareResponse | null>(null)
const compareLoading = ref(false)
const compareError = ref('')
const workspaceRef = ref<HTMLElement | null>(null)

const statusOptions: Array<{ value: PolicyStatus | ''; label: string }> = [
  { value: '', label: '全部' },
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

function setStatus(status: PolicyStatus | ''): void {
  filters.status = status
  applyFilters()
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

function handleSourceChange(event: Event): void {
  filters.source_portal = (event.target as HTMLSelectElement).value as
    | PolicySourcePortal
    | ''
  applyFilters()
}

function handleCategoryChange(event: Event): void {
  filters.category = (event.target as HTMLSelectElement).value
  applyFilters()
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
  viewMode.value = 'compare'
}

function setAsNew(policy: PolicyListItem): void {
  compareNewId.value = policy.id
  viewMode.value = 'compare'
}

async function openDetail(docId: number): Promise<void> {
  viewMode.value = 'reader'
  detailLoading.value = true
  detailError.value = ''
  detail.value = null
  try {
    detail.value = await getPolicy(docId)
    if (window.matchMedia('(max-width: 1100px)').matches) {
      await nextTick()
      workspaceRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  } catch (error) {
    detailError.value = errorMessage(error, '政策详情加载失败')
  } finally {
    detailLoading.value = false
  }
}

async function openCompareMode(): Promise<void> {
  viewMode.value = 'compare'
  await nextTick()
  if (window.matchMedia('(max-width: 1100px)').matches) {
    workspaceRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }
}

async function runCompare(): Promise<void> {
  if (!compareOldId.value || !compareNewId.value) {
    compareError.value = '请选择旧版与新版政策'
    return
  }
  if (compareOldId.value === compareNewId.value) {
    compareError.value = '旧版与新版不能相同'
    return
  }
  compareLoading.value = true
  compareError.value = ''
  comparison.value = null
  try {
    comparison.value = await comparePolicies(compareOldId.value, compareNewId.value)
    await nextTick()
    workspaceRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch (error) {
    compareError.value = errorMessage(error, '版本对比失败')
  } finally {
    compareLoading.value = false
  }
}

function compareFromRelation(relation: PolicyRelationLink): void {
  compareOldId.value = relation.old_doc_id
  compareNewId.value = relation.new_doc_id
  viewMode.value = 'compare'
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
  <section class="page-shell version-page">
    <div class="toolbar">
      <label class="search-box">
        <svg viewBox="0 0 18 18" aria-hidden="true">
          <circle cx="8" cy="8" r="4.6" fill="none" stroke="currentColor" stroke-width="1.4" />
          <path d="m11.6 11.6 3 3" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
        </svg>
        <input
          v-model="filters.keyword"
          type="search"
          placeholder="搜索政策"
          @keydown.enter="applyFilters"
        />
      </label>

      <div class="status-pills" role="group" aria-label="效力筛选">
        <button
          v-for="option in statusOptions"
          :key="option.value"
          type="button"
          :class="{ active: filters.status === option.value }"
          @click="setStatus(option.value)"
        >
          {{ option.label }}
        </button>
      </div>

      <label class="toolbar-select">
        <select :value="filters.source_portal" aria-label="来源" @change="handleSourceChange">
          <option v-for="option in sourceOptions" :key="option.value" :value="option.value">
            {{ option.label }}
          </option>
        </select>
        <svg viewBox="0 0 12 12" aria-hidden="true">
          <path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.2" />
        </svg>
      </label>

      <label class="toolbar-select">
        <select :value="filters.category" aria-label="分类" @change="handleCategoryChange">
          <option value="">全部分类</option>
          <option v-for="category in categoryOptions" :key="category" :value="category">
            {{ category }}
          </option>
        </select>
        <svg viewBox="0 0 12 12" aria-hidden="true">
          <path d="M2.5 4.5 6 8l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.2" />
        </svg>
      </label>

      <button type="button" class="reset-button" @click="resetFilters">重置</button>
      <span class="toolbar-count">{{ result.total }} 份</span>
      <button type="button" class="compare-entry" @click="openCompareMode">
        <svg viewBox="0 0 18 18" aria-hidden="true">
          <path d="M6 4.5h8M6 9h8M6 13.5h8M3 4.5h.01M3 9h.01M3 13.5h.01" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
        </svg>
        版本对比
      </button>
    </div>

    <div class="catalog-layout">
      <section class="policy-panel surface">
        <div class="panel-head">
          <span>政策</span>
          <span>{{ result.page }} / {{ result.pages || 1 }}</span>
        </div>

        <div v-if="loading" class="list-loading">
          <div v-for="index in 6" :key="index" class="loading-row">
            <span class="skeleton-line short"></span>
            <span class="skeleton-line"></span>
          </div>
        </div>

        <p v-else-if="listError" class="list-error">{{ listError }}</p>

        <div v-else-if="!result.items.length" class="empty">
          <div>
            <strong>没有匹配的政策</strong>
            <p>调整筛选条件后重试</p>
          </div>
        </div>

        <div v-else class="policy-list">
          <article v-for="policy in result.items" :key="policy.id" class="policy-row">
            <div class="policy-main">
              <div class="policy-title-row">
                <span class="status-tag" :class="statusToneClass(policy.status)">
                  {{ POLICY_STATUS_LABELS[policy.status] }}
                </span>
                <button type="button" class="policy-title" @click="openDetail(policy.id)">
                  {{ policy.title }}
                </button>
              </div>
              <p class="policy-number">{{ policy.doc_number ?? '未标注文号' }}</p>
              <p class="policy-meta">
                {{ SOURCE_PORTAL_LABELS[policy.source_portal] }}
                <template v-if="policy.category"> · {{ policy.category }}</template>
                · {{ formatDate(policy.issue_date) }}
              </p>
            </div>
            <div class="policy-actions">
              <button type="button" title="设为旧版" @click="setAsOld(policy)">旧</button>
              <button type="button" title="设为新版" @click="setAsNew(policy)">新</button>
              <button type="button" title="查看条款" @click="openDetail(policy.id)">阅</button>
            </div>
          </article>
        </div>

        <footer v-if="result.pages > 1" class="pager">
          <button type="button" :disabled="result.page <= 1" @click="goToPage(result.page - 1)">
            ‹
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
            ›
          </button>
        </footer>
      </section>

      <section ref="workspaceRef" class="workspace surface">
        <header class="workspace-head">
          <div class="workspace-tabs">
            <button
              type="button"
              :class="{ active: viewMode === 'reader' }"
              @click="viewMode = 'reader'"
            >
              条款
            </button>
            <button
              type="button"
              :class="{ active: viewMode === 'compare' }"
              @click="openCompareMode"
            >
              对比
            </button>
          </div>
          <span v-if="viewMode === 'reader' && detail" class="workspace-note">
            {{ detail.chunks.length }} 条
          </span>
        </header>

        <div class="workspace-body">
          <template v-if="viewMode === 'reader'">
            <div v-if="detailLoading" class="reader-loading">
              <span class="skeleton-line"></span>
              <span class="skeleton-line medium"></span>
              <span class="skeleton-line"></span>
            </div>

            <p v-else-if="detailError" class="reader-error">{{ detailError }}</p>

            <div v-else-if="!detail" class="workspace-empty">
              选择左侧政策查看条款
            </div>

            <article v-else class="reader">
              <header class="reader-head">
                <div class="reader-title-row">
                  <span class="status-tag" :class="statusToneClass(detail.document.status)">
                    {{ POLICY_STATUS_LABELS[detail.document.status] }}
                  </span>
                  <h2>{{ detail.document.title }}</h2>
                </div>
                <p class="reader-number">
                  {{ detail.document.doc_number ?? '未标注文号' }}
                  <a
                    v-if="detail.document.source_url"
                    :href="detail.document.source_url"
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    原文 ↗
                  </a>
                </p>
                <div class="reader-meta">
                  <span>{{ SOURCE_PORTAL_LABELS[detail.document.source_portal] }}</span>
                  <span v-if="detail.document.category">{{ detail.document.category }}</span>
                  <span>发文 {{ formatDate(detail.document.issue_date) }}</span>
                  <span>生效 {{ formatDate(detail.document.effective_date) }}</span>
                  <span>适用 {{ detail.document.applicable_grades.join('、') || '未标注' }}</span>
                </div>
              </header>

              <section v-if="detail.relations.length" class="reader-section">
                <h3>版本关系</h3>
                <article
                  v-for="relation in detail.relations"
                  :key="relation.id"
                  class="relation-card"
                >
                  <div class="relation-line">
                    <span>{{ relationPartner(relation, 'old') }}</span>
                    <i aria-hidden="true">→</i>
                    <span>{{ relationPartner(relation, 'new') }}</span>
                    <em>{{ RELATION_TYPE_LABELS[relation.relation_type] }}</em>
                  </div>
                  <p v-if="relation.evidence_clause">{{ relation.evidence_clause }}</p>
                  <button type="button" @click="compareFromRelation(relation)">对比</button>
                </article>
              </section>

              <section class="reader-section">
                <h3>条款 {{ detail.chunks.length }}</h3>
                <article v-for="chunk in detail.chunks" :key="chunk.id" class="clause-row">
                  <span>{{ chunk.clause_number ?? '—' }}</span>
                  <div>
                    <h4 v-if="chunk.section_title">{{ chunk.section_title }}</h4>
                    <p>{{ chunk.content }}</p>
                  </div>
                </article>
              </section>

              <section v-if="detail.version_chain.length > 1" class="reader-section">
                <h3>版本</h3>
                <div class="version-list">
                  <button
                    v-for="item in detail.version_chain"
                    :key="item.id"
                    type="button"
                    :class="{ active: item.id === detail.document.id }"
                    @click="openDetail(item.id)"
                  >
                    <span class="status-tag" :class="statusToneClass(item.status)">
                      {{ POLICY_STATUS_LABELS[item.status] }}
                    </span>
                    {{ item.title }}
                  </button>
                </div>
              </section>
            </article>
          </template>

          <template v-else>
            <div class="compare-bar">
              <div class="compare-field">
                <span>旧版</span>
                <el-select
                  v-model="compareOldId"
                  filterable
                  clearable
                  placeholder="选择旧版"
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
                <span>新版</span>
                <el-select
                  v-model="compareNewId"
                  filterable
                  clearable
                  placeholder="选择新版"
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
                对比
              </el-button>
            </div>

            <p v-if="compareError" class="compare-error">{{ compareError }}</p>

            <div v-if="!comparison" class="workspace-empty">
              选择新旧版本进行对比
            </div>

            <div v-else class="diff">
              <div class="diff-summary">
                <article>
                  <span>旧版 · {{ comparison.old_clause_count }} 条</span>
                  <strong>{{ comparison.old_document.title }}</strong>
                  <small>{{ comparison.old_document.doc_number ?? '未标注文号' }}</small>
                </article>
                <article>
                  <span>新版 · {{ comparison.new_clause_count }} 条</span>
                  <strong>{{ comparison.new_document.title }}</strong>
                  <small>{{ comparison.new_document.doc_number ?? '未标注文号' }}</small>
                </article>
              </div>

              <div class="diff-stats">
                <span class="is-changed">修改 {{ comparison.changed.length }}</span>
                <span class="is-added">新增 {{ comparison.added.length }}</span>
                <span class="is-removed">删除 {{ comparison.removed.length }}</span>
                <span>未变 {{ comparison.unchanged_count }}</span>
              </div>

              <div v-if="comparison.relations.length" class="diff-relations">
                {{ comparison.relations.map((item) => RELATION_TYPE_LABELS[item.relation_type]).join(' · ') }}
              </div>

              <div v-if="!diffRows.length" class="diff-blank">未检测到条款差异</div>

              <div v-else class="diff-board">
                <div class="diff-head">
                  <span>旧版条款</span>
                  <span>变更</span>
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
                      </span>
                      <p>{{ row.oldItem.old_content ?? '—' }}</p>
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
                      </span>
                      <p>{{ row.newItem.new_content ?? '—' }}</p>
                    </template>
                    <span v-else class="empty-side">—</span>
                  </div>
                </article>
              </div>
            </div>
          </template>
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.version-page {
  display: flex;
  flex-direction: column;
  height: calc(100vh - var(--nav-height));
  padding: 14px clamp(16px, 2.6vw, 34px) 22px;
}

.toolbar {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  padding: 0 0 12px;
}

.search-box {
  display: flex;
  gap: 7px;
  align-items: center;
  width: 210px;
  height: 34px;
  padding: 0 11px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.search-box svg {
  flex: 0 0 auto;
  width: 14px;
  height: 14px;
  color: var(--ink-muted);
}

.search-box input {
  width: 100%;
  padding: 0;
  color: var(--ink);
  background: transparent;
  border: 0;
  outline: none;
  font-size: 13px;
}

.search-box input::placeholder {
  color: var(--ink-muted);
}

.status-pills {
  display: flex;
  gap: 2px;
  padding: 3px;
  background: rgba(15, 23, 42, 0.045);
  border-radius: 999px;
}

.status-pills button {
  padding: 5px 11px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 12px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    background-color 0.18s ease,
    box-shadow 0.18s ease;
}

.status-pills button:hover {
  color: var(--ink-soft);
}

.status-pills button.active {
  color: var(--ink);
  background: var(--surface);
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.1);
  font-weight: 500;
}

.toolbar-select {
  position: relative;
  display: inline-flex;
  align-items: center;
}

.toolbar-select select {
  height: 34px;
  padding: 0 28px 0 11px;
  color: var(--ink-soft);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
  outline: none;
  font-size: 12px;
  cursor: pointer;
  appearance: none;
}

.toolbar-select svg {
  position: absolute;
  right: 10px;
  width: 10px;
  height: 10px;
  color: var(--ink-muted);
  pointer-events: none;
}

.reset-button {
  padding: 5px 8px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 7px;
  font-size: 12px;
  cursor: pointer;
}

.reset-button:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.toolbar-count {
  margin-left: auto;
  color: var(--ink-muted);
  font-size: 11px;
}

.compare-entry {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  padding: 7px 12px;
  color: var(--indigo);
  background: var(--indigo-soft);
  border: 0;
  border-radius: 10px;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background-color 0.18s ease;
}

.compare-entry:hover {
  background: #dfe7f0;
}

.compare-entry svg {
  width: 14px;
  height: 14px;
}

.catalog-layout {
  display: grid;
  flex: 1;
  grid-template-columns: minmax(300px, 0.78fr) minmax(0, 1.22fr);
  gap: 12px;
  min-height: 0;
}

.policy-panel,
.workspace {
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

.panel-head {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  color: var(--ink-faint);
  border-bottom: 1px solid var(--line);
  font-size: 11px;
}

.list-loading {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 22px 16px;
}

.loading-row {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.loading-row .short {
  width: 40%;
}

.list-error {
  padding: 24px 16px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 12px;
}

.policy-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

.policy-row {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--line);
  transition: background-color 0.18s ease;
}

.policy-row:last-child {
  border-bottom: 0;
}

.policy-row:hover {
  background: var(--surface-muted);
}

.policy-main {
  min-width: 0;
}

.policy-title-row {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  align-items: baseline;
}

.policy-title {
  padding: 0;
  color: var(--ink);
  font-size: 13px;
  font-weight: 500;
  text-align: left;
  background: transparent;
  border: 0;
  cursor: pointer;
}

.policy-title:hover {
  color: var(--indigo);
}

.policy-number {
  margin: 3px 0 0;
  color: var(--ink-faint);
  font-size: 11px;
}

.policy-meta {
  margin: 2px 0 0;
  color: var(--ink-muted);
  font-size: 10px;
}

.policy-actions {
  display: flex;
  flex: 0 0 auto;
  gap: 2px;
  opacity: 0;
  transition: opacity 0.18s ease;
}

.policy-row:hover .policy-actions,
.policy-row:focus-within .policy-actions {
  opacity: 1;
}

.policy-actions button {
  width: 24px;
  height: 24px;
  padding: 0;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 6px;
  font-size: 10px;
  cursor: pointer;
}

.policy-actions button:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.pager {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 2px;
  align-items: center;
  justify-content: center;
  padding: 9px;
  border-top: 1px solid var(--line);
}

.pager button {
  min-width: 24px;
  height: 24px;
  padding: 0 6px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 6px;
  font-size: 11px;
  cursor: pointer;
}

.pager button:hover:not(:disabled) {
  color: var(--ink);
  background: var(--surface-muted);
}

.pager button.active {
  color: #fff;
  background: var(--indigo);
}

.pager button:disabled {
  cursor: not-allowed;
  opacity: 0.35;
}

.workspace-head {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  padding: 8px 14px;
  border-bottom: 1px solid var(--line);
}

.workspace-tabs {
  display: flex;
  gap: 2px;
}

.workspace-tabs button {
  padding: 4px 10px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 7px;
  font-size: 12px;
  cursor: pointer;
}

.workspace-tabs button:hover {
  color: var(--ink-soft);
}

.workspace-tabs button.active {
  color: var(--indigo);
  background: var(--indigo-soft);
  font-weight: 500;
}

.workspace-note {
  color: var(--ink-muted);
  font-size: 11px;
}

.workspace-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

.reader-loading {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 26px;
}

.reader-loading .medium {
  width: 70%;
}

.reader-error {
  padding: 26px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 12px;
}

.workspace-empty {
  display: grid;
  min-height: 320px;
  color: var(--ink-muted);
  font-size: 13px;
  text-align: center;
  place-items: center;
}

.reader {
  max-width: 780px;
  padding: 22px 26px 34px;
  margin: 0 auto;
}

.reader-head {
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line);
}

.reader-title-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: baseline;
}

.reader-title-row h2 {
  margin: 0;
  color: var(--ink);
  font-size: 20px;
  font-weight: 600;
  line-height: 1.45;
}

.reader-number {
  margin: 4px 0 0;
  color: var(--ink-faint);
  font-size: 12px;
}

.reader-number a {
  margin-left: 8px;
  color: var(--indigo);
}

.reader-number a:hover {
  text-decoration: underline;
}

.reader-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  margin-top: 9px;
  color: var(--ink-muted);
  font-size: 11px;
}

.reader-section {
  margin-top: 22px;
}

.reader-section h3 {
  margin: 0 0 9px;
  color: var(--ink-faint);
  font-size: 12px;
  font-weight: 500;
}

.relation-card {
  padding: 11px 12px;
  margin-bottom: 8px;
  background: var(--surface-muted);
  border-radius: 10px;
}

.relation-line {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: baseline;
  color: var(--ink-soft);
  font-size: 12px;
}

.relation-line i {
  color: var(--ink-muted);
  font-style: normal;
}

.relation-line em {
  padding: 1px 6px;
  color: var(--indigo);
  background: var(--indigo-soft);
  border-radius: 4px;
  font-size: 10px;
  font-style: normal;
}

.relation-card p {
  margin: 6px 0 0;
  color: var(--ink-faint);
  font-size: 11px;
  line-height: 1.65;
}

.relation-card button {
  padding: 2px 0;
  margin-top: 6px;
  color: var(--indigo);
  background: transparent;
  border: 0;
  font-size: 11px;
  cursor: pointer;
}

.clause-row {
  display: grid;
  grid-template-columns: 56px minmax(0, 1fr);
  gap: 12px;
  padding: 11px 0;
  border-bottom: 1px solid var(--line);
}

.clause-row > span {
  color: var(--ink-muted);
  font-size: 11px;
}

.clause-row h4 {
  margin: 0 0 3px;
  color: var(--ink-faint);
  font-size: 11px;
  font-weight: 500;
}

.clause-row p {
  margin: 0;
  color: var(--ink-soft);
  font-size: 13px;
  line-height: 1.75;
  white-space: pre-wrap;
}

.version-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.version-list button {
  display: flex;
  gap: 6px;
  align-items: center;
  max-width: 100%;
  padding: 6px 9px;
  overflow: hidden;
  color: var(--ink-soft);
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  font-size: 11px;
  cursor: pointer;
}

.version-list button.active {
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.24);
}

.compare-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: flex-end;
  padding: 14px 16px;
  border-bottom: 1px solid var(--line);
}

.compare-field {
  display: flex;
  flex: 1 1 190px;
  flex-direction: column;
  gap: 4px;
  min-width: 160px;
}

.compare-field > span {
  color: var(--ink-faint);
  font-size: 11px;
}

.compare-arrow {
  padding-bottom: 7px;
  color: var(--ink-muted);
  font-size: 13px;
}

.compare-error {
  padding: 8px 16px;
  margin: 0;
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  font-size: 12px;
}

.diff {
  max-width: 860px;
  padding: 16px 18px 28px;
  margin: 0 auto;
}

.diff-summary {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--line);
}

.diff-summary article {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.diff-summary span {
  color: var(--ink-muted);
  font-size: 10px;
}

.diff-summary strong {
  color: var(--ink);
  font-size: 13px;
  font-weight: 500;
  line-height: 1.5;
}

.diff-summary small {
  color: var(--ink-faint);
  font-size: 10px;
}

.diff-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 10px 0;
}

.diff-stats span {
  padding: 2px 8px;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border-radius: 999px;
  font-size: 10px;
}

.diff-stats .is-changed {
  color: var(--indigo);
  background: var(--indigo-soft);
}

.diff-stats .is-added {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.diff-stats .is-removed {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
}

.diff-relations {
  padding: 2px 0 8px;
  color: var(--ink-muted);
  font-size: 10px;
}

.diff-blank {
  padding: 30px 0;
  color: var(--ink-muted);
  font-size: 12px;
  text-align: center;
}

.diff-board {
  border-top: 1px solid var(--line);
}

.diff-head {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 54px minmax(0, 1fr);
  gap: 8px;
  padding: 7px 0;
  color: var(--ink-muted);
  font-size: 10px;
}

.diff-head span:nth-child(2) {
  text-align: center;
}

.diff-head span:last-child {
  text-align: right;
}

.diff-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 54px minmax(0, 1fr);
  gap: 8px;
  padding: 8px 0;
  border-top: 1px solid var(--line);
}

.diff-side {
  min-width: 0;
  padding: 9px 10px;
  border-radius: 8px;
}

.diff-row.is-removed .diff-side.is-old {
  background: var(--cinnabar-faint);
}

.diff-row.is-added .diff-side.is-new {
  background: var(--indigo-faint);
}

.diff-row.is-changed .diff-side {
  background: var(--surface-muted);
}

.diff-side.is-empty {
  display: grid;
  min-height: 42px;
  background: transparent;
  border: 1px dashed var(--line-strong);
  place-items: center;
}

.empty-side {
  color: var(--ink-muted);
  font-size: 11px;
}

.clause-label {
  display: block;
  margin-bottom: 4px;
  color: var(--ink-muted);
  font-size: 10px;
}

.diff-side p {
  max-height: 230px;
  margin: 0;
  overflow: auto;
  color: var(--ink-soft);
  font-size: 11px;
  line-height: 1.7;
  overflow-wrap: anywhere;
}

.diff-marker {
  display: flex;
  flex-direction: column;
  gap: 2px;
  align-items: center;
  justify-content: flex-start;
  padding-top: 7px;
}

.diff-marker span {
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 10px;
}

.diff-marker .is-changed {
  color: var(--indigo);
  background: var(--indigo-soft);
}

.diff-marker .is-added {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.diff-marker .is-removed {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
}

.diff-marker small {
  color: var(--ink-muted);
  font-size: 9px;
}

@media (max-width: 1100px) {
  .version-page {
    height: auto;
    min-height: calc(100vh - var(--nav-height));
  }

  .catalog-layout {
    display: block;
  }

  .policy-panel {
    max-height: 52vh;
  }

  .workspace {
    margin-top: 12px;
  }
}

@media (max-width: 760px) {
  .version-page {
    padding: 10px 12px 24px;
  }

  .toolbar {
    gap: 6px;
  }

  .search-box {
    flex: 1 1 150px;
    width: auto;
  }

  .status-pills {
    order: 2;
    max-width: 100%;
    overflow-x: auto;
  }

  .status-pills button {
    flex: 0 0 auto;
  }

  .toolbar-select {
    flex: 1 1 110px;
  }

  .toolbar-select select {
    width: 100%;
  }

  .toolbar-count {
    display: none;
  }

  .compare-entry {
    margin-left: auto;
  }

  .policy-panel {
    max-height: 46vh;
  }

  .policy-actions {
    opacity: 1;
  }

  .reader {
    padding: 16px 14px 26px;
  }

  .reader-title-row h2 {
    font-size: 17px;
  }

  .compare-bar {
    align-items: stretch;
    flex-direction: column;
  }

  .compare-arrow {
    display: none;
  }

  .diff {
    padding: 12px 14px 22px;
  }

  .diff-summary,
  .diff-head,
  .diff-row {
    grid-template-columns: 1fr;
  }

  .diff-head {
    display: none;
  }

  .diff-marker {
    align-items: flex-start;
    flex-direction: row;
    padding-top: 0;
  }

  .clause-row {
    grid-template-columns: 42px minmax(0, 1fr);
    gap: 8px;
  }
}
</style>
