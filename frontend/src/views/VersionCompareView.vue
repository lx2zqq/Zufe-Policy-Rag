<script setup lang="ts">
import { ElMessage } from 'element-plus'
import {
  computed,
  nextTick,
  onBeforeUnmount,
  onMounted,
  reactive,
  ref,
  watch,
} from 'vue'
import { useRoute, useRouter } from 'vue-router'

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
  safeExternalUrl,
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
const route = useRoute()
const router = useRouter()
const loading = ref(false)
const listError = ref('')

const allPolicies = ref<PolicyListItem[]>([])

const compareOldOptions = ref<PolicyListItem[]>([])
const compareNewOptions = ref<PolicyListItem[]>([])
const oldOptionsLoading = ref(false)
const newOptionsLoading = ref(false)
const policyCache = reactive<Record<number, PolicyListItem>>({})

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
let searchTimer: number | undefined
let loadingDocId: number | null = null
// 递增请求序号：筛选与详情快速切换时，只接受最后一次请求的响应。
let listRequestSeq = 0
let detailRequestSeq = 0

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

const oldSelectOptions = computed(() =>
  withSelectedPolicy(compareOldOptions.value, compareOldId.value),
)
const newSelectOptions = computed(() =>
  withSelectedPolicy(compareNewOptions.value, compareNewId.value),
)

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

function rememberPolicies(policies: PolicyListItem[]): void {
  for (const policy of policies) {
    policyCache[policy.id] = policy
  }
}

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
  void openRouteDocument()
})

onBeforeUnmount(() => {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
  }
})

watch(
  () => route.query.doc,
  () => {
    void openRouteDocument()
  },
)

async function loadAllPolicies(): Promise<void> {
  try {
    const response = await listPolicies({ page: 1, page_size: 100 })
    allPolicies.value = response.items
    rememberPolicies(response.items)
    // 首屏这批政策同时用于对比下拉框，避免再发两次重复的 /policies 请求。
    if (!compareOldOptions.value.length && !compareNewOptions.value.length) {
      const initialOptions = response.items.slice(0, 50)
      compareOldOptions.value = [...initialOptions]
      compareNewOptions.value = [...initialOptions]
    }
  } catch {
    allPolicies.value = []
  }
}

async function searchOldPolicies(keyword: string): Promise<void> {
  oldOptionsLoading.value = true
  try {
    const response = await listPolicies({
      keyword: keyword.trim() || undefined,
      page_size: 50,
    })
    compareOldOptions.value = response.items
    rememberPolicies(response.items)
  } catch {
    compareOldOptions.value = []
  } finally {
    oldOptionsLoading.value = false
  }
}

async function searchNewPolicies(keyword: string): Promise<void> {
  newOptionsLoading.value = true
  try {
    const response = await listPolicies({
      keyword: keyword.trim() || undefined,
      page_size: 50,
    })
    compareNewOptions.value = response.items
    rememberPolicies(response.items)
  } catch {
    compareNewOptions.value = []
  } finally {
    newOptionsLoading.value = false
  }
}

function scheduleSearch(): void {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
  }
  searchTimer = window.setTimeout(() => {
    searchTimer = undefined
    applyFilters()
  }, 300)
}

function clearSearch(): void {
  filters.keyword = ''
  applyFilters()
}

function routeDocId(): number | null {
  const raw = route.query.doc
  const value = Array.isArray(raw) ? raw[0] : raw
  if (typeof value !== 'string' || !value.trim()) {
    return null
  }
  const docId = Number(value)
  return Number.isInteger(docId) && docId > 0 ? docId : null
}

async function openRouteDocument(): Promise<void> {
  const docId = routeDocId()
  if (docId && detail.value?.document.id !== docId && loadingDocId !== docId) {
    await openDetail(docId, { scroll: false })
  }
}

async function loadPolicies(): Promise<void> {
  const requestId = ++listRequestSeq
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
    if (requestId !== listRequestSeq) {
      return
    }
    result.value = response
  } catch (error) {
    if (requestId !== listRequestSeq) {
      return
    }
    listError.value = errorMessage(error, '政策列表加载失败')
  } finally {
    if (requestId === listRequestSeq) {
      loading.value = false
    }
  }
}

function setStatus(status: PolicyStatus | ''): void {
  filters.status = status
  applyFilters()
}

function applyFilters(): void {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
    searchTimer = undefined
  }
  result.value.page = 1
  void loadPolicies()
}

function resetFilters(): void {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
    searchTimer = undefined
  }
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
  comparison.value = null
  compareError.value = ''
  rememberPolicies([policy])
  ElMessage.info(`已将「${policy.title}」设为旧版`)
}

function setAsNew(policy: PolicyListItem): void {
  compareNewId.value = policy.id
  comparison.value = null
  compareError.value = ''
  rememberPolicies([policy])
  ElMessage.info(`已将「${policy.title}」设为新版`)
}

async function openDetail(
  docId: number,
  options: { scroll?: boolean } = {},
): Promise<void> {
  const requestId = ++detailRequestSeq
  viewMode.value = 'reader'
  loadingDocId = docId
  detailLoading.value = true
  detailError.value = ''
  detail.value = null
  if (route.query.doc !== String(docId)) {
    void router.replace({
      path: route.path,
      query: { ...route.query, doc: String(docId) },
    })
  }
  try {
    const response = await getPolicy(docId)
    if (requestId !== detailRequestSeq) {
      return
    }
    detail.value = response
    rememberPolicies([response.document])
    if (
      options.scroll !== false &&
      window.matchMedia('(max-width: 1100px)').matches
    ) {
      await nextTick()
      if (requestId === detailRequestSeq) {
        workspaceRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      }
    }
  } catch (error) {
    if (requestId !== detailRequestSeq) {
      return
    }
    detailError.value = errorMessage(error, '政策详情加载失败')
  } finally {
    if (requestId === detailRequestSeq) {
      if (loadingDocId === docId) {
        loadingDocId = null
      }
      detailLoading.value = false
    }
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
    rememberPolicies([
      comparison.value.old_document,
      comparison.value.new_document,
    ])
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

function askAboutPolicy(): void {
  const document = detail.value?.document
  if (!document) {
    return
  }
  const number = document.doc_number ? `（${document.doc_number}）` : ''
  void router.push({
    path: '/chat',
    query: {
      q: `请说明《${document.title}》${number}的核心规定、适用对象和注意事项。`,
    },
  })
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
      <div class="search-box">
        <svg viewBox="0 0 18 18" aria-hidden="true">
          <circle cx="8" cy="8" r="4.6" fill="none" stroke="currentColor" stroke-width="1.4" />
          <path d="m11.6 11.6 3 3" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
        </svg>
        <input
          v-model="filters.keyword"
          type="search"
          placeholder="搜索政策"
          @input="scheduleSearch"
          @keydown.enter="applyFilters"
        />
        <button
          v-if="filters.keyword"
          type="button"
          class="search-clear"
          aria-label="清除搜索"
          @click="clearSearch"
        >
          ×
        </button>
        <button type="button" class="search-submit" @click="applyFilters">搜索</button>
      </div>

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

      <el-select
        v-model="filters.source_portal"
        class="toolbar-select"
        placeholder="全部来源"
        aria-label="来源"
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
        placeholder="全部分类"
        aria-label="分类"
        @change="applyFilters"
      >
        <el-option label="全部分类" value="" />
        <el-option
          v-for="category in categoryOptions"
          :key="category"
          :label="category"
          :value="category"
        />
      </el-select>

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
          <article
            v-for="policy in result.items"
            :key="policy.id"
            class="policy-row"
            :class="{ 'is-selected': detail?.document.id === policy.id }"
          >
            <div class="policy-main">
              <div class="policy-eyebrow">
                <span class="policy-number">{{ policy.doc_number ?? '未标注文号' }}</span>
                <span class="status-tag" :class="statusToneClass(policy.status)">
                  {{ POLICY_STATUS_LABELS[policy.status] ?? policy.status }}
                </span>
              </div>
              <button type="button" class="policy-title" @click="openDetail(policy.id)">
                {{ policy.title }}
              </button>
              <p class="policy-meta">
                <span>{{ SOURCE_PORTAL_LABELS[policy.source_portal] ?? policy.source_portal }}</span>
                <span v-if="policy.category">{{ policy.category }}</span>
                <span>{{ formatDate(policy.issue_date) }}</span>
              </p>
            </div>
            <div class="policy-actions">
              <button
                type="button"
                :class="{ active: compareOldId === policy.id }"
                @click="setAsOld(policy)"
              >
                设为旧版
              </button>
              <button
                type="button"
                :class="{ active: compareNewId === policy.id }"
                @click="setAsNew(policy)"
              >
                设为新版
              </button>
              <button type="button" @click="openDetail(policy.id)">阅读</button>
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
                <div class="reader-eyebrow">
                  <span class="reader-doc">{{ detail.document.doc_number ?? '未标注文号' }}</span>
                  <span class="status-tag" :class="statusToneClass(detail.document.status)">
                    {{ POLICY_STATUS_LABELS[detail.document.status] ?? detail.document.status }}
                  </span>
                  <a
                    v-if="safeExternalUrl(detail.document.source_url)"
                    class="reader-source-link"
                    :href="safeExternalUrl(detail.document.source_url) ?? undefined"
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    <span>官方原文</span>
                    <svg viewBox="0 0 12 12" aria-hidden="true">
                      <path
                        d="M4.5 2.5h5v5M9.5 2.5 3 9M2.5 4.8v4.7h4.7"
                        fill="none"
                        stroke="currentColor"
                        stroke-linecap="round"
                        stroke-linejoin="round"
                        stroke-width="1.1"
                      />
                    </svg>
                  </a>
                </div>
                <h2>{{ detail.document.title }}</h2>
                <div class="reader-meta">
                  <span>{{ SOURCE_PORTAL_LABELS[detail.document.source_portal] ?? detail.document.source_portal }}</span>
                  <span v-if="detail.document.category">{{ detail.document.category }}</span>
                  <span>发文 {{ formatDate(detail.document.issue_date) }}</span>
                  <span>生效 {{ formatDate(detail.document.effective_date) }}</span>
                  <span>适用 {{ detail.document.applicable_grades.join('、') || '未标注' }}</span>
                </div>
                <button type="button" class="reader-ask" @click="askAboutPolicy">
                  针对此政策提问
                </button>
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
                    <em>{{ RELATION_TYPE_LABELS[relation.relation_type] ?? relation.relation_type }}</em>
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
                      {{ POLICY_STATUS_LABELS[item.status] ?? item.status }}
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
                  remote
                  reserve-keyword
                  clearable
                  placeholder="搜索并选择旧版"
                  :remote-method="searchOldPolicies"
                  :loading="oldOptionsLoading"
                >
                  <el-option
                    v-for="policy in oldSelectOptions"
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
                  remote
                  reserve-keyword
                  clearable
                  placeholder="搜索并选择新版"
                  :remote-method="searchNewPolicies"
                  :loading="newOptionsLoading"
                >
                  <el-option
                    v-for="policy in newSelectOptions"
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
                <article class="is-old">
                  <span>旧版 · {{ comparison.old_clause_count }} 条</span>
                  <strong>{{ comparison.old_document.title }}</strong>
                  <small>{{ comparison.old_document.doc_number ?? '未标注文号' }}</small>
                </article>
                <article class="is-new">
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
                {{
                  comparison.relations
                    .map((item) => RELATION_TYPE_LABELS[item.relation_type] ?? item.relation_type)
                    .join(' · ')
                }}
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
                      <span class="diff-side-label">旧版</span>
                      <span class="diff-gutter">
                        {{ row.oldItem.clause_number ?? '未编号' }}
                      </span>
                      <p class="diff-content">{{ row.oldItem.old_content ?? '—' }}</p>
                    </template>
                    <span v-else class="empty-side">—</span>
                  </div>

                  <div class="diff-marker">
                    <span :class="`is-${row.kind}`">{{ rowKindLabel(row) }}</span>
                    <small v-if="row.kind === 'changed'">{{ similarityLabel(row.newItem) }}</small>
                  </div>

                  <div class="diff-side is-new" :class="{ 'is-empty': !row.newItem }">
                    <template v-if="row.newItem">
                      <span class="diff-side-label">新版</span>
                      <span class="diff-gutter">
                        {{ row.newItem.clause_number ?? '未编号' }}
                      </span>
                      <p class="diff-content">{{ row.newItem.new_content ?? '—' }}</p>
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
  height: calc(100dvh - var(--nav-height));
  padding: 14px clamp(16px, 2.6vw, 34px) 22px;
}

.toolbar {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  padding: 0 0 14px;
}

.search-box {
  display: flex;
  gap: 7px;
  align-items: center;
  width: 300px;
  height: 36px;
  padding: 0 6px 0 12px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 11px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
  transition:
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.search-box:focus-within {
  border-color: rgba(30, 58, 95, 0.3);
  box-shadow:
    0 0 0 3px rgba(30, 58, 95, 0.07),
    0 1px 2px rgba(15, 23, 42, 0.03);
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

.search-clear {
  display: grid;
  flex: 0 0 auto;
  width: 20px;
  height: 20px;
  padding: 0;
  color: var(--ink-muted);
  background: transparent;
  border: 0;
  border-radius: 50%;
  font-size: 15px;
  line-height: 1;
  cursor: pointer;
  place-items: center;
}

.search-clear:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.search-submit {
  flex: 0 0 auto;
  height: 26px;
  padding: 0 10px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.08);
  border-radius: 8px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.search-submit:hover {
  color: #fff;
  background: var(--indigo);
}

.status-pills {
  display: flex;
  gap: 2px;
  padding: 3px;
  background: rgba(16, 24, 40, 0.045);
  border-radius: 999px;
  box-shadow:
    inset 0 1px 2px rgba(16, 24, 40, 0.06),
    inset 0 0 0 1px rgba(16, 24, 40, 0.03);
}

.status-pills button {
  padding: 5px 12px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur) var(--ease),
    background-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.status-pills button:hover {
  color: var(--ink-soft);
}

.status-pills button.active {
  color: var(--ink);
  background: var(--surface);
  box-shadow:
    inset 0 1px 0 #fff,
    0 1px 2px rgba(15, 23, 42, 0.06),
    0 4px 9px -5px rgba(30, 58, 95, 0.24);
  font-weight: 500;
}

.toolbar-select {
  width: 138px;
}

.toolbar-select :deep(.el-select__wrapper) {
  min-height: 36px;
  height: 36px;
  border-radius: 11px;
  font-size: 13px;
}

.toolbar-select :deep(.el-select__placeholder),
.toolbar-select :deep(.el-select__selected-item) {
  color: var(--ink-soft);
  font-size: 13px;
}

.reset-button {
  padding: 5px 8px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 7px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.reset-button:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.toolbar-count {
  margin-left: auto;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.compare-entry {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  padding: 8px 13px;
  color: var(--indigo);
  background: linear-gradient(180deg, #f4f7fa, var(--indigo-faint));
  border: 1px solid rgba(30, 58, 95, 0.08);
  border-radius: 10px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.compare-entry:hover {
  background: var(--indigo-soft);
  border-color: rgba(30, 58, 95, 0.14);
  box-shadow: 0 4px 10px -8px rgba(30, 58, 95, 0.35);
}

.compare-entry svg {
  width: 14px;
  height: 14px;
}

.catalog-layout {
  display: grid;
  flex: 1;
  grid-template-columns: minmax(300px, 0.8fr) minmax(0, 1.2fr);
  gap: 14px;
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
  padding: 13px 18px;
  color: var(--ink-faint);
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.9), rgba(250, 248, 242, 0.72));
  border-bottom: 1px solid var(--line);
  font-size: 12px;
}

.panel-head span:first-child {
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
}

.panel-head span:last-child {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.list-loading {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 22px 18px;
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
  padding: 24px 18px;
  margin: 0;
  color: var(--cinnabar);
  font-size: 13px;
}

.policy-list {
  flex: 1;
  min-height: 0;
  padding: 6px;
  overflow-y: auto;
}

.policy-row {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  justify-content: space-between;
  padding: 13px 14px;
  border-radius: 14px;
  transition:
    background-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.policy-row:hover,
.policy-row:focus-within {
  background: #fbfaf6;
  box-shadow:
    inset 0 0 0 1px rgba(16, 24, 40, 0.04),
    0 6px 16px -16px rgba(30, 58, 95, 0.3);
}

.policy-row.is-selected {
  background: var(--indigo-faint);
  box-shadow:
    inset 0 0 0 1px rgba(30, 58, 95, 0.2),
    0 5px 14px -12px rgba(30, 58, 95, 0.35);
}

.policy-main {
  min-width: 0;
}

.policy-eyebrow {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  align-items: center;
  margin-bottom: 5px;
}

.policy-number {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.01em;
}

.policy-title {
  display: block;
  padding: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 16px;
  font-weight: 600;
  line-height: 1.5;
  text-align: left;
  background: transparent;
  border: 0;
  cursor: pointer;
  transition: color var(--dur-fast) var(--ease);
}

.policy-title:hover {
  color: var(--indigo);
}

.policy-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 3px 0;
  margin: 5px 0 0;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.policy-meta span + span::before {
  margin: 0 8px;
  content: '·';
}

.policy-actions {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  gap: 3px;
  padding-top: 1px;
}

.policy-actions button {
  height: 26px;
  padding: 0 8px;
  color: var(--ink-faint);
  white-space: nowrap;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 8px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.policy-actions button:hover,
.policy-actions button.active {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.16);
}

.pager {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 3px;
  align-items: center;
  justify-content: center;
  padding: 10px;
  border-top: 1px solid var(--line);
}

.pager button {
  min-width: 28px;
  height: 28px;
  padding: 0 7px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 7px;
  font-family: var(--font-mono);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.pager button:hover:not(:disabled) {
  color: var(--ink);
  background: var(--surface-muted);
}

.pager button.active {
  color: #fff;
  background: linear-gradient(160deg, #31577f, var(--indigo-deep));
  box-shadow: 0 4px 10px -6px rgba(30, 58, 95, 0.45);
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
  padding: 9px 14px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.9), rgba(250, 248, 242, 0.72));
  border-bottom: 1px solid var(--line);
}

.workspace-tabs {
  display: flex;
  gap: 2px;
  padding: 2px;
  background: rgba(16, 24, 40, 0.045);
  border-radius: 999px;
  box-shadow: inset 0 1px 2px rgba(16, 24, 40, 0.06);
}

.workspace-tabs button {
  padding: 4px 12px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur) var(--ease),
    background-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.workspace-tabs button:hover {
  color: var(--ink-soft);
}

.workspace-tabs button.active {
  color: var(--ink);
  background: var(--surface);
  box-shadow:
    inset 0 1px 0 #fff,
    0 1px 2px rgba(15, 23, 42, 0.06),
    0 4px 9px -5px rgba(30, 58, 95, 0.24);
  font-weight: 600;
}

.workspace-note {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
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
  padding: 28px;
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
  max-width: 860px;
  padding: 30px 34px 42px;
  margin: 0 auto;
}

.reader-head {
  padding-bottom: 18px;
  border-bottom: 1px solid var(--line);
}

.reader-eyebrow {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 9px;
}

.reader-doc {
  padding: 2px 7px;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border: 1px solid rgba(16, 24, 40, 0.05);
  border-radius: 5px;
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.01em;
}

.reader-source-link {
  display: inline-flex;
  gap: 4px;
  align-items: center;
  padding: 2px 7px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border-radius: 5px;
  font-size: 12px;
  font-weight: 500;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.reader-source-link svg {
  width: 9px;
  height: 9px;
}

.reader-source-link:hover {
  color: var(--indigo-deep);
  background: var(--indigo-soft);
}

.reader-head h2 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 22px;
  font-weight: 600;
  line-height: 1.5;
  letter-spacing: 0.005em;
}

.reader-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 12px;
  color: var(--ink-faint);
  font-size: 13px;
}

.reader-meta span {
  padding: 2px 7px;
  background: #f7f5f0;
  border: 1px solid rgba(16, 24, 40, 0.04);
  border-radius: 5px;
  font-family: var(--font-mono);
  font-variant-numeric: tabular-nums;
}

.reader-ask {
  height: 31px;
  padding: 0 13px;
  margin-top: 12px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.12);
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.reader-ask:hover {
  color: #fff;
  background: var(--indigo);
}

.reader-section {
  margin-top: 26px;
}

.reader-section h3 {
  display: flex;
  gap: 10px;
  align-items: center;
  margin: 0 0 12px;
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0.03em;
}

.reader-section h3::after {
  flex: 1;
  height: 1px;
  content: '';
  background: var(--line);
}

.relation-card {
  padding: 12px 14px;
  margin-bottom: 8px;
  background: linear-gradient(180deg, #fbfaf6, #f8f6f0);
  border: 1px solid rgba(30, 58, 95, 0.12);
  border-radius: 10px;
}

.relation-line {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: baseline;
  color: var(--ink-soft);
  font-size: 13px;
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
  font-size: 12px;
  font-style: normal;
}

.relation-card p {
  margin: 7px 0 0;
  color: var(--ink-faint);
  font-size: 13px;
  line-height: 1.75;
}

.relation-card button {
  padding: 4px 9px;
  margin-top: 9px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 0;
  border-radius: 7px;
  font-size: 13px;
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease);
}

.relation-card button:hover {
  background: var(--indigo-soft);
}

.clause-row {
  display: grid;
  grid-template-columns: 64px minmax(0, 1fr);
  gap: 14px;
  padding: 13px 0;
  border-bottom: 1px solid var(--line);
}

.clause-row > span {
  align-self: start;
  justify-self: start;
  padding: 1px 7px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.07);
  border-radius: 5px;
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  line-height: 1.7;
}

.clause-row h4 {
  margin: 0 0 5px;
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 14px;
  font-weight: 600;
}

.clause-row p {
  margin: 0;
  color: var(--ink-soft);
  font-size: 15px;
  line-height: 1.8;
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
  padding: 7px 10px;
  overflow: hidden;
  color: var(--ink-soft);
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 9px;
  font-size: 13px;
  cursor: pointer;
  transition:
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.version-list button:hover {
  border-color: rgba(30, 58, 95, 0.16);
  background: var(--surface-hover);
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
  padding: 16px 18px;
  background: linear-gradient(180deg, #fbfaf6, #f8f6f0);
  border-bottom: 1px solid var(--line);
}

.compare-field {
  display: flex;
  flex: 1 1 190px;
  flex-direction: column;
  gap: 5px;
  min-width: 160px;
}

.compare-field > span {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 500;
}

.compare-arrow {
  display: grid;
  width: 26px;
  height: 26px;
  margin-bottom: 5px;
  color: var(--ink-muted);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 50%;
  font-size: 12px;
  place-items: center;
}

.compare-error {
  padding: 10px 18px;
  margin: 0;
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-bottom: 1px solid rgba(178, 58, 43, 0.08);
  font-size: 13px;
}

.diff {
  max-width: 880px;
  padding: 18px 20px 30px;
  margin: 0 auto;
}

.diff-summary {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--line);
}

.diff-summary article {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 13px 15px;
  background: linear-gradient(180deg, #fbfaf6, #f8f6f0);
  border: 1px solid rgba(16, 24, 40, 0.06);
  border-radius: 14px;
}

.diff-summary article.is-old {
  border-color: rgba(138, 151, 166, 0.24);
}

.diff-summary article.is-new {
  border-color: rgba(47, 125, 91, 0.22);
}

.diff-summary span {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.diff-summary strong {
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.5;
}

.diff-summary small {
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.diff-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 12px 0;
}

.diff-stats span {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  padding: 2px 9px;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border: 1px solid rgba(16, 24, 40, 0.04);
  border-radius: 999px;
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.diff-stats span::before {
  width: 5px;
  height: 5px;
  content: '';
  background: currentColor;
  border-radius: 50%;
  opacity: 0.75;
}

.diff-stats .is-changed {
  color: var(--indigo);
  background: var(--indigo-soft);
  border-color: rgba(30, 58, 95, 0.08);
}

.diff-stats .is-added {
  color: var(--moss);
  background: var(--success-faint);
  border-color: rgba(47, 125, 91, 0.1);
}

.diff-stats .is-removed {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-color: rgba(178, 58, 43, 0.08);
}

.diff-relations {
  padding: 0 0 10px;
  color: var(--ink-muted);
  font-size: 13px;
}

.diff-blank {
  padding: 30px 0;
  color: var(--ink-muted);
  font-size: 13px;
  text-align: center;
}

.diff-board {
  overflow: hidden;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 14px;
}

.diff-head {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 54px minmax(0, 1fr);
  gap: 8px;
  padding: 9px 10px;
  color: var(--ink-muted);
  background: #f7f5f0;
  border-bottom: 1px solid var(--line);
  font-family: var(--font-mono);
  font-size: 12px;
  letter-spacing: 0.03em;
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
  padding: 10px;
  border-top: 1px solid var(--line);
  transition: background-color var(--dur-fast) var(--ease);
}

.diff-row:first-of-type {
  border-top: 0;
}

.diff-row:hover {
  background: #fcfbf8;
}

.diff-side {
  display: grid;
  grid-template-columns: 46px minmax(0, 1fr);
  min-width: 0;
  overflow: hidden;
  background: var(--surface);
  border: 1px solid rgba(16, 24, 40, 0.05);
  border-radius: 9px;
}

.diff-side-label {
  display: none;
}

.diff-gutter {
  display: grid;
  grid-row: 1;
  grid-column: 1;
  padding: 10px 5px;
  color: var(--ink-muted);
  background: rgba(16, 24, 40, 0.025);
  border-right: 1px solid rgba(16, 24, 40, 0.05);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  line-height: 1.7;
  text-align: center;
  place-items: start center;
  overflow-wrap: anywhere;
}

.diff-content {
  grid-row: 1;
  grid-column: 2;
  max-height: 260px;
  padding: 11px 13px;
  margin: 0;
  overflow: auto;
  color: var(--ink-soft);
  font-size: 14px;
  line-height: 1.8;
  overflow-wrap: anywhere;
}

.diff-row.is-removed .diff-side.is-old,
.diff-row.is-changed .diff-side.is-old {
  background: #fdf2f0;
  border-color: rgba(178, 58, 43, 0.12);
}

.diff-row.is-added .diff-side.is-new,
.diff-row.is-changed .diff-side.is-new {
  background: #eff8f1;
  border-color: rgba(47, 125, 91, 0.14);
}

.diff-row.is-removed .diff-side.is-old .diff-gutter,
.diff-row.is-changed .diff-side.is-old .diff-gutter {
  color: #9a4a3a;
  background: rgba(178, 58, 43, 0.045);
  border-right-color: rgba(178, 58, 43, 0.08);
}

.diff-row.is-added .diff-side.is-new .diff-gutter,
.diff-row.is-changed .diff-side.is-new .diff-gutter {
  color: #3f7a58;
  background: rgba(47, 125, 91, 0.05);
  border-right-color: rgba(47, 125, 91, 0.09);
}

.diff-side.is-empty {
  display: grid;
  grid-template-columns: 1fr;
  min-height: 46px;
  background: transparent;
  border: 1px dashed var(--line-strong);
  place-items: center;
}

.empty-side {
  color: var(--ink-muted);
  font-size: 13px;
}

.diff-marker {
  display: flex;
  flex-direction: column;
  gap: 2px;
  align-items: center;
  justify-content: flex-start;
  padding-top: 9px;
}

.diff-marker span {
  padding: 1px 6px;
  border: 1px solid transparent;
  border-radius: 999px;
  font-size: 12px;
}

.diff-marker .is-changed {
  color: var(--indigo);
  background: var(--indigo-soft);
  border-color: rgba(30, 58, 95, 0.08);
}

.diff-marker .is-added {
  color: var(--moss);
  background: var(--success-faint);
  border-color: rgba(47, 125, 91, 0.1);
}

.diff-marker .is-removed {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-color: rgba(178, 58, 43, 0.08);
}

.diff-marker small {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

@media (max-width: 1100px) {
  .version-page {
    height: auto;
    min-height: calc(100vh - var(--nav-height));
    min-height: calc(100dvh - var(--nav-height));
  }

  .catalog-layout {
    display: block;
  }

  .policy-panel {
    max-height: 52vh;
  }

  .workspace {
    margin-top: 12px;
    scroll-margin-top: calc(var(--nav-height) + 12px);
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
    flex: 1 1 100%;
    width: 100%;
  }

  .status-pills {
    order: 1;
    max-width: 100%;
    overflow-x: auto;
  }

  .status-pills button {
    flex: 0 0 auto;
  }

  .toolbar-select {
    flex: 1 1 110px;
    order: 2;
    width: auto;
  }

  .reset-button {
    order: 2;
  }

  .toolbar-count {
    display: none;
  }

  .compare-entry {
    order: 3;
    margin-left: auto;
  }

  .policy-panel {
    max-height: 52vh;
  }

  .policy-row {
    flex-direction: column;
    gap: 8px;
  }

  .policy-actions {
    flex-direction: row;
    flex-wrap: wrap;
    align-self: flex-start;
  }

  .reader {
    padding: 20px 16px 28px;
  }

  .reader-head h2 {
    font-size: 18px;
  }

  .compare-bar {
    align-items: stretch;
    flex-direction: column;
  }

  .compare-arrow {
    display: none;
  }

  .diff {
    padding: 14px 14px 24px;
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

  .diff-side-label {
    display: block;
    grid-row: 1;
    grid-column: 1 / -1;
    padding: 5px 9px;
    color: var(--ink-muted);
    background: rgba(16, 24, 40, 0.035);
    border-bottom: 1px solid rgba(16, 24, 40, 0.05);
    font-size: 12px;
  }

  .diff-gutter,
  .diff-content {
    grid-row: 2;
  }

  .clause-row {
    grid-template-columns: 64px minmax(0, 1fr);
    gap: 10px;
  }
}
</style>
