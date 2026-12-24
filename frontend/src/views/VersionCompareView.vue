<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  computed,
  nextTick,
  onActivated,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  reactive,
  ref,
  watch,
} from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type { LocationQuery } from 'vue-router'

import { deletePolicy } from '@/api/admin'
import type { ContentConversionResponse } from '@/api/admin'
import {
  comparePolicies,
  getPolicy,
  getPolicyMeta,
  listPolicies,
} from '@/api/policies'
import type {
  PolicyCompareResponse,
  PolicyDetailResponse,
  PolicyListItem,
  PolicyRelationLink,
  PolicySourcePortal,
  PolicyStatus,
} from '@/api/policies'
import PolicyCatalogPanel from '@/components/policy/PolicyCatalogPanel.vue'
import PolicyConvertDialog from '@/components/policy/PolicyConvertDialog.vue'
import PolicyDetailPanel from '@/components/policy/PolicyDetailPanel.vue'
import PolicyDiffPanel from '@/components/policy/PolicyDiffPanel.vue'
import PolicyEditDialog from '@/components/policy/PolicyEditDialog.vue'
import PolicyFilterBar from '@/components/policy/PolicyFilterBar.vue'
import PolicyUploadDialog from '@/components/policy/PolicyUploadDialog.vue'
import { useAuthStore } from '@/stores/auth'
import { useFreshnessStore } from '@/stores/freshness'
import {
  INTERNAL_POLICY_CATEGORIES,
  POLICY_STATUS_LABELS,
  SOURCE_PORTAL_LABELS,
  errorMessage,
} from '@/utils/display'

defineOptions({ name: 'VersionCompareView' })

type ViewMode = 'reader' | 'compare'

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
const auth = useAuthStore()
const freshness = useFreshnessStore()
const loading = ref(false)
const listError = ref('')
// 记录最近一次同步政策数据的版本，激活时据此判断是否需要静默刷新。
const seenPoliciesVersion = ref(freshness.policiesVersion)

const policyCategories = ref<string[]>([])
const comparePairs = ref<PolicyRelationLink[]>([])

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
const catalogPanelRef = ref<InstanceType<typeof PolicyCatalogPanel> | null>(null)
const readerBodyRef = ref<HTMLElement | null>(null)
const compareBodyRef = ref<HTMLElement | null>(null)
const readerScrolled = ref(false)
const loadingDocId = ref<number | null>(null)
const uploadDialogVisible = ref(false)
const editDialogVisible = ref(false)
const editTarget = ref<PolicyListItem | null>(null)
const convertDialogVisible = ref(false)
const convertTarget = ref<PolicyListItem | null>(null)
const convertRelationCount = ref(0)
const convertChunkCount = ref(0)
let searchTimer: number | undefined
let locatingDocId: number | null = null
// 递增请求序号：筛选与详情快速切换时，只接受最后一次请求的响应。
let listRequestSeq = 0
let detailRequestSeq = 0
let compareRequestSeq = 0
let oldSearchSeq = 0
let newSearchSeq = 0
let compareOptionsRequestSeq = 0
let compareOptionsPrefetching = false
let policyCacheEpoch = 0
let hasAutoOpened = false
// 记录已消费的 old/new 查询组合，避免重复执行同一对比请求。
let appliedCompareQuery = ''
let viewActive = true

const selectedDocId = computed(
  () => detail.value?.document.id ?? loadingDocId.value,
)

const statusOptions = computed<Array<{ value: PolicyStatus | ''; label: string }>>(() => {
  const options: Array<{ value: PolicyStatus | ''; label: string }> = [
    { value: '', label: '全部' },
    { value: 'effective', label: POLICY_STATUS_LABELS.effective },
    { value: 'repealed', label: POLICY_STATUS_LABELS.repealed },
  ]
  if (auth.isAdmin) {
    options.push({
      value: 'pending_review',
      label: POLICY_STATUS_LABELS.pending_review,
    })
  }
  return options
})

const sourceOptions: Array<{ value: PolicySourcePortal | ''; label: string }> = [
  { value: '', label: '全部来源' },
  { value: 'open', label: SOURCE_PORTAL_LABELS.open },
  { value: 'zufe', label: SOURCE_PORTAL_LABELS.zufe },
  { value: 'xsgl', label: SOURCE_PORTAL_LABELS.xsgl },
  { value: 'jwc', label: SOURCE_PORTAL_LABELS.jwc },
]

const categoryOptions = computed(() =>
  auth.isAdmin
    ? policyCategories.value
    : policyCategories.value.filter((category) => !INTERNAL_POLICY_CATEGORIES.has(category)),
)
const hasNonFirstSelection = computed(() => {
  const firstId = result.value.items[0]?.id
  if (firstId === undefined) {
    return false
  }
  const currentId = selectedDocId.value
  return currentId !== null && currentId !== firstId
})
const canResetFilters = computed(
  () =>
    hasActiveFilters() ||
    result.value.page > 1 ||
    hasNonFirstSelection.value ||
    readerScrolled.value,
)
const highlightClause = computed(() => {
  const raw = route.query.clause
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' && value.trim() ? value.trim() : null
})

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

const VALID_STATUSES = new Set<PolicyStatus>(['effective', 'repealed', 'pending_review'])
const VALID_SOURCES = new Set<PolicySourcePortal>(['open', 'zufe', 'xsgl', 'jwc'])

function readQueryString(raw: unknown): string {
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' ? value.trim() : ''
}

function readQueryPage(raw: unknown): number {
  const parsed = Number(readQueryString(raw))
  return Number.isInteger(parsed) && parsed > 0 ? parsed : 1
}

function hasExplicitFilterQuery(): boolean {
  const rawStatus = readQueryString(route.query.status)
  const validStatus =
    rawStatus && !(rawStatus === 'pending_review' && !auth.isAdmin)
  const rawCategory = readQueryString(route.query.category)
  const validCategory =
    rawCategory && !(!auth.isAdmin && INTERNAL_POLICY_CATEGORIES.has(rawCategory))
  return Boolean(
    validStatus ||
      readQueryString(route.query.source) ||
      validCategory ||
      readQueryString(route.query.keyword) ||
      readQueryString(route.query.page),
  )
}

function hydrateFiltersFromRoute(options: { includePage?: boolean } = {}): {
  changed: boolean
  filterChanged: boolean
  droppedStatus: boolean
  droppedCategory: boolean
} {
  let filterChanged = false
  let pageChanged = false
  let droppedStatus = false
  let droppedCategory = false
  const rawStatus = readQueryString(route.query.status)
  let nextStatus: PolicyStatus | '' = VALID_STATUSES.has(rawStatus as PolicyStatus)
    ? (rawStatus as PolicyStatus)
    : ''
  if (nextStatus === 'pending_review' && !auth.isAdmin) {
    nextStatus = ''
    droppedStatus = true
  }
  if (filters.status !== nextStatus) {
    filters.status = nextStatus
    filterChanged = true
  }
  const rawSource = readQueryString(route.query.source)
  const nextSource: PolicySourcePortal | '' = VALID_SOURCES.has(rawSource as PolicySourcePortal)
    ? (rawSource as PolicySourcePortal)
    : ''
  if (filters.source_portal !== nextSource) {
    filters.source_portal = nextSource
    filterChanged = true
  }
  const rawCategory = readQueryString(route.query.category)
  let nextCategory = rawCategory
  if (nextCategory && !auth.isAdmin && INTERNAL_POLICY_CATEGORIES.has(nextCategory)) {
    nextCategory = ''
    droppedCategory = true
  }
  if (filters.category !== nextCategory) {
    filters.category = nextCategory
    filterChanged = true
  }
  const nextKeyword = readQueryString(route.query.keyword)
  if (filters.keyword.trim() !== nextKeyword) {
    filters.keyword = nextKeyword
    filterChanged = true
  }
  if (options.includePage !== false) {
    const nextPage = readQueryPage(route.query.page)
    if (result.value.page !== nextPage) {
      result.value.page = nextPage
      pageChanged = true
    }
  }
  return {
    changed: filterChanged || pageChanged,
    filterChanged,
    droppedStatus,
    droppedCategory,
  }
}

function buildFilterQueryPatch(): Partial<Record<string, string | undefined>> {
  return {
    status: filters.status || undefined,
    source: filters.source_portal || undefined,
    category: filters.category || undefined,
    keyword: filters.keyword.trim() || undefined,
    page: result.value.page > 1 ? String(result.value.page) : undefined,
  }
}

function patchRouteQuery(
  patch: Partial<Record<string, string | undefined>>,
  historyMode: 'replace' | 'push' = 'replace',
): void {
  if (route.name !== 'versions') {
    return
  }
  const nextQuery: LocationQuery = { ...route.query }
  let changed = false
  for (const [key, value] of Object.entries(patch)) {
    const current = readQueryString(route.query[key]) || undefined
    if (value === current) {
      continue
    }
    changed = true
    if (value === undefined) {
      delete nextQuery[key]
    } else {
      nextQuery[key] = value
    }
  }
  if (changed) {
    if (historyMode === 'push') {
      void router.push({ path: route.path, query: nextQuery })
    } else {
      void router.replace({ path: route.path, query: nextQuery })
    }
  }
}

function syncCompareQuery(historyMode: 'replace' | 'push' = 'replace'): void {
  patchRouteQuery(
    {
      mode: 'compare',
      old: compareOldId.value ? String(compareOldId.value) : undefined,
      new: compareNewId.value ? String(compareNewId.value) : undefined,
      doc: undefined,
      clause: undefined,
    },
    historyMode,
  )
}

function resetScrollContainers(): void {
  catalogPanelRef.value?.scrollToTop()
  if (readerBodyRef.value) {
    readerBodyRef.value.scrollTop = 0
  }
  readerScrolled.value = false
}

function handleReaderScroll(): void {
  readerScrolled.value = Boolean(readerBodyRef.value && readerBodyRef.value.scrollTop > 0)
}

function clearPolicyCache(): void {
  // 递增批次号，使清空前的在途元数据请求失效，避免旧权限响应回填缓存。
  policyCacheEpoch += 1
  for (const key of Object.keys(policyCache)) {
    delete policyCache[Number(key)]
  }
}

function ensureReaderLoaded(): void {
  if (detail.value || loadingDocId.value) {
    if (!result.value.items.length && !loading.value) {
      void loadPolicies({ locateDocId: detail.value?.document.id ?? null })
    }
    return
  }
  if (result.value.items.length) {
    hasAutoOpened = true
    void openDetail(result.value.items[0].id, { scroll: false })
  } else if (!loading.value) {
    void loadPolicies({ syncSelection: true, forceSelectFirst: true })
  }
}

async function ensurePolicyCached(docId: number | null): Promise<void> {
  if (!docId || policyCache[docId]) {
    return
  }
  const epoch = policyCacheEpoch
  try {
    const response = await getPolicy(docId)
    if (epoch !== policyCacheEpoch) {
      return
    }
    rememberPolicies([response.document])
  } catch {
    // 单篇元数据补拉失败时不阻断对比主流程。
  }
}

function isPendingReviewSelection(policyId: number | null): boolean {
  if (!policyId) {
    return false
  }
  if (policyCache[policyId]?.status === 'pending_review') {
    return true
  }
  return [compareOldOptions.value, compareNewOptions.value].some((options) =>
    options.some(
      (policy) => policy.id === policyId && policy.status === 'pending_review',
    ),
  )
}

function hasPendingReviewCompareState(): boolean {
  const current = comparison.value
  if (
    current &&
    (current.old_document.status === 'pending_review' ||
      current.new_document.status === 'pending_review')
  ) {
    return true
  }
  return (
    isPendingReviewSelection(compareOldId.value) ||
    isPendingReviewSelection(compareNewId.value)
  )
}

onMounted(() => {
  void loadPolicyMeta()
  const isCompareQuery =
    readQueryString(route.query.mode) === 'compare' ||
    Boolean(parsePositiveId(route.query.old)) ||
    Boolean(parsePositiveId(route.query.new))
  const hydrated = hydrateFiltersFromRoute()
  if (hydrated.droppedStatus || hydrated.droppedCategory) {
    patchRouteQuery({
      ...(hydrated.droppedStatus ? { status: undefined } : {}),
      ...(hydrated.droppedCategory ? { category: undefined } : {}),
    })
  }
  if (isCompareQuery) {
    void openRouteComparison()
    return
  }
  const hasFilters = hasExplicitFilterQuery()
  if (routeDocId() && !hasFilters) {
    void openRouteDocument()
  } else {
    void loadPolicies()
    const docId = routeDocId()
    if (docId) {
      void openDetail(docId, { scroll: false })
    }
  }
})

onBeforeUnmount(() => {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
  }
})

onDeactivated(() => {
  viewActive = false
})

onActivated(() => {
  // 缓存页重新激活时补处理带 doc / mode+old+new 进入的场景，无 query 返回时补写当前状态，并同步管理端改动。
  let locatingRouteDoc = false
  if (route.name === 'versions') {
    if (Object.keys(route.query).length === 0) {
      if (viewMode.value === 'compare') {
        syncCompareQuery()
      } else {
        patchRouteQuery({
          ...buildFilterQueryPatch(),
          doc: detail.value?.document.id ? String(detail.value.document.id) : undefined,
        })
      }
    } else {
      // 仅有 ?doc=X 时不能用缺失的 page 覆写已定位好的页码。
      const hasFilters = hasExplicitFilterQuery()
      const hydrated = hydrateFiltersFromRoute({ includePage: hasFilters })
      if (hydrated.droppedStatus || hydrated.droppedCategory) {
        patchRouteQuery({
          ...(hydrated.droppedStatus ? { status: undefined } : {}),
          ...(hydrated.droppedCategory ? { category: undefined } : {}),
        })
      }
      const isCompareQuery =
        readQueryString(route.query.mode) === 'compare' ||
        Boolean(parsePositiveId(route.query.old)) ||
        Boolean(parsePositiveId(route.query.new))
      const docId = routeDocId()
      if (hasFilters && hydrated.changed) {
        if (!isCompareQuery) {
          viewMode.value = 'reader'
        }
        locatingRouteDoc = true
        void loadPolicies({
          syncSelection: !docId && !isCompareQuery,
          forceSelectFirst: hydrated.filterChanged && !docId && !isCompareQuery,
        })
        if (
          docId !== null &&
          loadingDocId.value !== docId &&
          detail.value?.document.id !== docId
        ) {
          void openDetail(docId, { scroll: false })
        }
      } else {
        locatingRouteDoc =
          docId !== null && !result.value.items.some((item) => item.id === docId)
        void openRouteDocument({
          forceLocate: !hasFilters && hydrated.filterChanged,
        })
      }
      void openRouteComparison()
    }
  }
  if (seenPoliciesVersion.value !== freshness.policiesVersion) {
    seenPoliciesVersion.value = freshness.policiesVersion
    // 同帧 locate 加载进行中时跳过静默刷新，避免递增 listRequestSeq 冲掉定位结果。
    if (!locatingRouteDoc) {
      void refreshPolicyData()
    }
  }
  viewActive = true
  void nextTick(() => {
    catalogPanelRef.value?.scrollSelectedIntoView()
  })
})

watch(
  () => [auth.user?.id ?? null, auth.isAdmin] as const,
  () => {
    const queryPatch: Partial<Record<string, string | undefined>> = {}
    if (!auth.isAdmin) {
      if (filters.status === 'pending_review') {
        filters.status = ''
        queryPatch.status = undefined
      }
      if (filters.category && INTERNAL_POLICY_CATEGORIES.has(filters.category)) {
        filters.category = ''
        queryPatch.category = undefined
      }
      if (detail.value?.document.status === 'pending_review') {
        detailRequestSeq += 1
        loadingDocId.value = null
        detailLoading.value = false
        detailError.value = ''
        detail.value = null
        queryPatch.doc = undefined
        queryPatch.clause = undefined
      }
      if (hasPendingReviewCompareState()) {
        resetComparison()
        compareOldId.value = null
        compareNewId.value = null
        queryPatch.old = undefined
        queryPatch.new = undefined
      }
    }
    if (Object.keys(queryPatch).length) {
      patchRouteQuery(queryPatch)
    }
    // 角色或账号切换后失效在途候选请求，避免旧权限响应回填待核验数据。
    oldSearchSeq += 1
    newSearchSeq += 1
    oldOptionsLoading.value = false
    newOptionsLoading.value = false
    compareOptionsRequestSeq += 1
    compareOptionsPrefetching = false
    compareOldOptions.value = []
    compareNewOptions.value = []
    clearPolicyCache()
    void loadPolicyMeta()
    void loadPolicies({
      syncSelection: viewMode.value === 'reader',
      forceSelectFirst: viewMode.value === 'reader' && !detail.value,
    })
  },
)

watch(
  () => route.query.doc,
  () => {
    // 缓存期间 watch 仍会触发，非当前页时忽略其他路由的 query 变化。
    if (!viewActive || route.name !== 'versions') {
      return
    }
    void openRouteDocument()
  },
)

watch(
  () => [route.query.mode, route.query.old, route.query.new],
  () => {
    if (!viewActive || route.name !== 'versions') {
      return
    }
    void openRouteComparison()
  },
)

watch(
  () => [
    route.query.status,
    route.query.source,
    route.query.category,
    route.query.keyword,
    route.query.page,
  ],
  () => {
    if (!viewActive || route.name !== 'versions') {
      return
    }
    const hydrated = hydrateFiltersFromRoute()
    if (hydrated.droppedStatus || hydrated.droppedCategory) {
      patchRouteQuery({
        ...(hydrated.droppedStatus ? { status: undefined } : {}),
        ...(hydrated.droppedCategory ? { category: undefined } : {}),
      })
    }
    if (!hydrated.changed) {
      return
    }
    if (hydrated.filterChanged) {
      const hasDoc = routeDocId() !== null
      void loadPolicies({
        syncSelection: !hasDoc,
        forceSelectFirst: !hasDoc,
      })
    } else {
      void loadPolicies({ scrollListTop: true })
    }
  },
)

async function loadPolicyMeta(): Promise<void> {
  try {
    const response = await getPolicyMeta()
    policyCategories.value = response.categories
    comparePairs.value = response.compare_pairs
  } catch {
    policyCategories.value = []
    comparePairs.value = []
  }
}

async function searchOldPolicies(keyword: string): Promise<void> {
  const seq = ++oldSearchSeq
  oldOptionsLoading.value = true
  try {
    const response = await listPolicies({
      keyword: keyword.trim() || undefined,
      page_size: 50,
    })
    if (seq !== oldSearchSeq) {
      return
    }
    compareOldOptions.value = response.items
    rememberPolicies(response.items)
  } catch {
    if (seq !== oldSearchSeq) {
      return
    }
    compareOldOptions.value = []
  } finally {
    if (seq === oldSearchSeq) {
      oldOptionsLoading.value = false
    }
  }
}

async function searchNewPolicies(keyword: string): Promise<void> {
  const seq = ++newSearchSeq
  newOptionsLoading.value = true
  try {
    const response = await listPolicies({
      keyword: keyword.trim() || undefined,
      page_size: 50,
    })
    if (seq !== newSearchSeq) {
      return
    }
    compareNewOptions.value = response.items
    rememberPolicies(response.items)
  } catch {
    if (seq !== newSearchSeq) {
      return
    }
    compareNewOptions.value = []
  } finally {
    if (seq === newSearchSeq) {
      newOptionsLoading.value = false
    }
  }
}

async function ensureCompareOptionsLoaded(): Promise<void> {
  if (
    compareOldOptions.value.length ||
    compareNewOptions.value.length ||
    oldOptionsLoading.value ||
    newOptionsLoading.value ||
    compareOptionsPrefetching
  ) {
    return
  }
  compareOptionsPrefetching = true
  const requestId = ++compareOptionsRequestSeq
  try {
    const response = await listPolicies({ page_size: 20 })
    if (requestId !== compareOptionsRequestSeq) {
      return
    }
    rememberPolicies(response.items)
    // 预取返回期间若用户已触发远程搜索，只补充仍为空的候选列表。
    if (!compareOldOptions.value.length && !oldOptionsLoading.value) {
      compareOldOptions.value = [...response.items]
    }
    if (!compareNewOptions.value.length && !newOptionsLoading.value) {
      compareNewOptions.value = [...response.items]
    }
  } catch {
    // 候选初始化失败不阻断对比主流程，用户仍可通过远程搜索选择。
  } finally {
    if (requestId === compareOptionsRequestSeq) {
      compareOptionsPrefetching = false
    }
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

function parsePositiveId(raw: unknown): number | null {
  const value = Array.isArray(raw) ? raw[0] : raw
  if (typeof value !== 'string' || !value.trim()) {
    return null
  }
  const docId = Number(value)
  return Number.isInteger(docId) && docId > 0 ? docId : null
}

function routeDocId(): number | null {
  return parsePositiveId(route.query.doc)
}

function hasActiveFilters(): boolean {
  return Boolean(
    filters.status ||
      filters.source_portal ||
      filters.category ||
      filters.keyword.trim(),
  )
}

function clearFilterValues(): void {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
    searchTimer = undefined
  }
  filters.status = ''
  filters.source_portal = ''
  filters.category = ''
  filters.keyword = ''
  result.value.page = 1
}

async function openRouteDocument(options: { forceLocate?: boolean } = {}): Promise<void> {
  const docId = routeDocId()
  if (!docId) {
    return
  }
  // 带 doc 的路由总是阅读意图，避免从对比态跳回时仍停留在对比视图。
  viewMode.value = 'reader'
  const isSelfTriggered =
    loadingDocId.value === docId || detail.value?.document.id === docId
  const inCurrentPage = result.value.items.some((item) => item.id === docId)
  const tasks: Promise<unknown>[] = []

  if (!isSelfTriggered) {
    tasks.push(openDetail(docId, { scroll: false }))
  }
  if ((!inCurrentPage || options.forceLocate) && locatingDocId !== docId) {
    if (hasActiveFilters() && !hasExplicitFilterQuery()) {
      clearFilterValues()
    }
    tasks.push(loadPolicies({ locateDocId: hasExplicitFilterQuery() ? null : docId }))
  }
  if (tasks.length) {
    await Promise.all(tasks)
  }
  await nextTick()
  catalogPanelRef.value?.scrollSelectedIntoView()
}

async function openRouteComparison(): Promise<void> {
  const isCompareMode = readQueryString(route.query.mode) === 'compare'
  const oldId = parsePositiveId(route.query.old)
  const newId = parsePositiveId(route.query.new)
  if (!isCompareMode && !oldId && !newId) {
    appliedCompareQuery = ''
    if (viewMode.value === 'compare') {
      viewMode.value = 'reader'
      ensureReaderLoaded()
    }
    return
  }
  if (!oldId || !newId || oldId === newId) {
    appliedCompareQuery = ''
    if (isCompareMode) {
      viewMode.value = 'compare'
      compareOldId.value = oldId
      compareNewId.value = newId
      void ensureCompareOptionsLoaded()
      void Promise.all([ensurePolicyCached(oldId), ensurePolicyCached(newId)])
    }
    return
  }
  const signature = `${oldId}-${newId}`
  if (signature === appliedCompareQuery && viewMode.value === 'compare') {
    void ensureCompareOptionsLoaded()
    return
  }
  appliedCompareQuery = signature
  compareOldId.value = oldId
  compareNewId.value = newId
  viewMode.value = 'compare'
  void ensureCompareOptionsLoaded()
  // 保留 mode/old/new 在 URL 中，确保刷新页面可恢复对比视图与结果。
  void Promise.all([ensurePolicyCached(oldId), ensurePolicyCached(newId)])
  await runCompare()
}

async function refreshPolicyData(): Promise<void> {
  void loadPolicyMeta()
  // 静默刷新：保留筛选条件、页码与当前阅读文档，不显示骨架屏。
  await loadPolicies({ silent: true })
  const documentId = detail.value?.document.id
  if (!documentId) {
    return
  }
  try {
    const response = await getPolicy(documentId)
    // 请求期间用户已切换到其他文档则丢弃本次结果。
    if (detail.value?.document.id !== documentId) {
      return
    }
    detail.value = response
    rememberPolicies([response.document])
  } catch {
    // 静默刷新失败时保留当前阅读内容，不打断用户。
  }
}

async function loadPolicies(
  options: {
    silent?: boolean
    syncSelection?: boolean
    forceSelectFirst?: boolean
    scrollListTop?: boolean
    locateDocId?: number | null
  } = {},
): Promise<void> {
  const requestId = ++listRequestSeq
  const targetLocateId = options.locateDocId ?? null
  locatingDocId = targetLocateId
  let pendingResetScroll = false
  let pendingScrollListTop = false
  if (!options.silent) {
    loading.value = true
    listError.value = ''
  }
  try {
    const response = await listPolicies({
      page: result.value.page,
      page_size: result.value.page_size,
      status: filters.status || undefined,
      source_portal: filters.source_portal || undefined,
      category: filters.category || undefined,
      keyword: filters.keyword.trim() || undefined,
      locate_doc_id: targetLocateId ?? undefined,
    })
    if (requestId !== listRequestSeq) {
      return
    }
    result.value = response
    // 缓存本页政策，避免远程搜索替换下拉选项后已选项回退为数字 ID。
    rememberPolicies(response.items)
    // 首屏列表同时作为自由对比下拉框的初始候选，避免展开后空白。
    if (
      !compareOldOptions.value.length &&
      !compareNewOptions.value.length &&
      response.items.length
    ) {
      compareOldOptions.value = [...response.items]
      compareNewOptions.value = [...response.items]
    }
    if (options.syncSelection && viewMode.value === 'reader') {
      const currentId = loadingDocId.value ?? detail.value?.document.id ?? null
      if (!response.items.length) {
        detailRequestSeq += 1
        loadingDocId.value = null
        detailLoading.value = false
        detailError.value = ''
        detail.value = null
        if ('doc' in route.query || 'clause' in route.query) {
          const nextQuery = { ...route.query }
          delete nextQuery.doc
          delete nextQuery.clause
          void router.replace({ path: route.path, query: nextQuery })
        }
      } else if (options.forceSelectFirst) {
        const firstId = response.items[0].id
        if (
          firstId === detail.value?.document.id &&
          !loadingDocId.value &&
          !detailError.value
        ) {
          if ('clause' in route.query) {
            patchRouteQuery({ clause: undefined })
          }
          pendingResetScroll = true
        } else {
          hasAutoOpened = true
          void openDetail(firstId, { scroll: false })
          pendingResetScroll = true
        }
      } else if (!currentId || !response.items.some((item) => item.id === currentId)) {
        hasAutoOpened = true
        void openDetail(response.items[0].id, { scroll: false })
      }
    } else if (
      // 首次进入且 URL 未指定文档时，列表加载完成后自动打开第一份政策。
      !hasAutoOpened &&
      viewMode.value === 'reader' &&
      !routeDocId() &&
      !detail.value &&
      !loadingDocId.value &&
      response.items.length
    ) {
      hasAutoOpened = true
      // 窄屏不自动滚动，把阅读位置留给用户。
      void openDetail(response.items[0].id, { scroll: false })
    } else if (options.scrollListTop) {
      pendingScrollListTop = true
    }
  } catch (error) {
    if (requestId !== listRequestSeq) {
      return
    }
    if (!options.silent) {
      listError.value = errorMessage(error, '政策列表加载失败')
    }
  } finally {
    // 最新一次请求负责收尾，避免静默请求覆盖掉未完成请求的 loading 状态。
    if (requestId === listRequestSeq) {
      loading.value = false
      locatingDocId = null
    }
  }
  if (requestId !== listRequestSeq) {
    return
  }
  if (pendingResetScroll) {
    // 等 loading 结束、列表重新挂载后再滚动容器，避免命中骨架屏空节点。
    await nextTick()
    if (requestId === listRequestSeq) {
      resetScrollContainers()
    }
  } else if (pendingScrollListTop) {
    await nextTick()
    if (requestId === listRequestSeq) {
      catalogPanelRef.value?.scrollToTop()
    }
  }
}

function setStatus(status: PolicyStatus | ''): void {
  filters.status = status
  applyFilters()
}

function setStatusFromTab(value: string): void {
  setStatus(value as PolicyStatus | '')
}

function setSourcePortal(value: string): void {
  filters.source_portal = value as PolicySourcePortal | ''
  applyFilters()
}

function setCategory(value: string): void {
  filters.category = value
  applyFilters()
}

function applyFilters(): void {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
    searchTimer = undefined
  }
  result.value.page = 1
  patchRouteQuery(buildFilterQueryPatch())
  void loadPolicies({ syncSelection: true, forceSelectFirst: true })
}

function resetFilters(): void {
  clearFilterValues()
  patchRouteQuery(buildFilterQueryPatch())
  void loadPolicies({ syncSelection: true, forceSelectFirst: true })
}

function goToPage(page: number): void {
  if (page < 1 || page > result.value.pages || page === result.value.page) {
    return
  }
  result.value.page = page
  patchRouteQuery(buildFilterQueryPatch())
  void loadPolicies({ scrollListTop: true })
}

function currentCompareSignature(): string {
  if (
    compareOldId.value &&
    compareNewId.value &&
    compareOldId.value !== compareNewId.value
  ) {
    return `${compareOldId.value}-${compareNewId.value}`
  }
  return ''
}

function resetComparison(): void {
  // 递增序号让仍在飞行中的对比请求失效，避免旧结果覆盖新选择。
  compareRequestSeq += 1
  comparison.value = null
  compareError.value = ''
  compareLoading.value = false
  appliedCompareQuery = ''
}

function changeCompareOldId(value: number | null): void {
  compareOldId.value = value
  resetComparison()
  appliedCompareQuery = currentCompareSignature()
  syncCompareQuery()
}

function changeCompareNewId(value: number | null): void {
  compareNewId.value = value
  resetComparison()
  appliedCompareQuery = currentCompareSignature()
  syncCompareQuery()
}

function swapCompareSides(): void {
  const previousOldId = compareOldId.value
  compareOldId.value = compareNewId.value
  compareNewId.value = previousOldId
  resetComparison()
  appliedCompareQuery = currentCompareSignature()
  syncCompareQuery()
}

async function openDetail(
  docId: number,
  options: { scroll?: boolean } = {},
): Promise<void> {
  const requestId = ++detailRequestSeq
  viewMode.value = 'reader'
  appliedCompareQuery = ''
  loadingDocId.value = docId
  detailLoading.value = true
  detailError.value = ''
  detail.value = null
  if (readerBodyRef.value) {
    readerBodyRef.value.scrollTop = 0
  }
  readerScrolled.value = false
  if (route.query.doc !== String(docId) || route.query.mode || route.query.old || route.query.new) {
    // 阅读模式不再保留对比参数，切换文档时清除上一篇的条款定位，避免误高亮。
    const query: LocationQuery = { ...route.query, doc: String(docId) }
    delete query.mode
    delete query.old
    delete query.new
    if (route.query.doc !== String(docId)) {
      delete query.clause
    }
    void router.replace({ path: route.path, query })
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
      if (loadingDocId.value === docId) {
        loadingDocId.value = null
      }
      detailLoading.value = false
    }
  }
}

async function openCompareMode(): Promise<void> {
  const historyMode = viewMode.value === 'compare' ? 'replace' : 'push'
  viewMode.value = 'compare'
  appliedCompareQuery = currentCompareSignature()
  void ensureCompareOptionsLoaded()
  syncCompareQuery(historyMode)
  await nextTick()
  if (compareBodyRef.value) {
    compareBodyRef.value.scrollTop = 0
  }
}

function exitCompareMode(): void {
  viewMode.value = 'reader'
  appliedCompareQuery = ''
  patchRouteQuery(
    {
      mode: undefined,
      old: undefined,
      new: undefined,
      ...buildFilterQueryPatch(),
      doc: detail.value?.document.id ? String(detail.value.document.id) : undefined,
    },
    'push',
  )
  ensureReaderLoaded()
}

async function runCompare(
  historyMode: 'replace' | 'push' = 'replace',
): Promise<void> {
  if (!compareOldId.value || !compareNewId.value) {
    compareError.value = '请选择旧版与新版政策'
    return
  }
  if (compareOldId.value === compareNewId.value) {
    compareError.value = '旧版与新版不能相同'
    return
  }
  appliedCompareQuery = `${compareOldId.value}-${compareNewId.value}`
  syncCompareQuery(historyMode)
  const requestId = ++compareRequestSeq
  compareLoading.value = true
  compareError.value = ''
  comparison.value = null
  try {
    const response = await comparePolicies(compareOldId.value, compareNewId.value)
    if (requestId !== compareRequestSeq) {
      return
    }
    comparison.value = response
    rememberPolicies([response.old_document, response.new_document])
    await nextTick()
    if (requestId === compareRequestSeq && compareBodyRef.value) {
      compareBodyRef.value.scrollTop = 0
    }
  } catch (error) {
    if (requestId !== compareRequestSeq) {
      return
    }
    compareError.value = errorMessage(error, '版本对比失败')
  } finally {
    if (requestId === compareRequestSeq) {
      compareLoading.value = false
    }
  }
}

function compareFromRelation(relation: PolicyRelationLink): void {
  const historyMode = viewMode.value === 'compare' ? 'replace' : 'push'
  compareOldId.value = relation.old_doc_id
  compareNewId.value = relation.new_doc_id
  viewMode.value = 'compare'
  void ensureCompareOptionsLoaded()
  void runCompare(historyMode)
}

function compareFromPair(relation: PolicyRelationLink): void {
  compareOldId.value = relation.old_doc_id
  compareNewId.value = relation.new_doc_id
  viewMode.value = 'compare'
  void ensureCompareOptionsLoaded()
  void runCompare('replace')
}

function askAboutPolicy(): void {
  const document = detail.value?.document
  if (!document) {
    return
  }
  const dateRaw = document.issue_date || document.effective_date || ''
  const yearMatch = dateRaw.match(/^(\d{4})/)
  const year = yearMatch?.[1] ?? ''
  const metaParts: string[] = []
  if (document.doc_number) {
    metaParts.push(document.doc_number)
  }
  if (
    year &&
    !document.title.includes(year) &&
    !(document.doc_number && document.doc_number.includes(year))
  ) {
    metaParts.push(`${year}年`)
  }
  const suffix = metaParts.length ? `（${metaParts.join('，')}）` : ''
  void router.push({
    path: '/chat',
    query: {
      draft: `关于《${document.title}》${suffix}，`,
    },
  })
}

function replacePolicyInOptions(
  options: PolicyListItem[],
  document: PolicyListItem,
): PolicyListItem[] {
  const index = options.findIndex((item) => item.id === document.id)
  if (index < 0) {
    return options
  }
  const next = [...options]
  next[index] = document
  return next
}

function markLocalPolicyChange(): void {
  freshness.bumpPolicies()
  seenPoliciesVersion.value = freshness.policiesVersion
}

function openEditDialog(): void {
  const document = detail.value?.document
  if (!document) {
    return
  }
  editTarget.value = document
  editDialogVisible.value = true
}

function openConvertDialog(): void {
  const current = detail.value
  if (!current) {
    return
  }
  convertTarget.value = current.document
  convertRelationCount.value = current.relations.length
  convertChunkCount.value = current.chunks.length
  convertDialogVisible.value = true
}

async function handlePolicyConverted(
  _response: ContentConversionResponse,
): Promise<void> {
  const removedId = convertTarget.value?.id ?? detail.value?.document.id
  convertTarget.value = null
  convertRelationCount.value = 0
  convertChunkCount.value = 0
  if (removedId !== undefined) {
    delete policyCache[removedId]
    compareOldOptions.value = compareOldOptions.value.filter(
      (item) => item.id !== removedId,
    )
    compareNewOptions.value = compareNewOptions.value.filter(
      (item) => item.id !== removedId,
    )
    if (compareOldId.value === removedId) {
      compareOldId.value = null
    }
    if (compareNewId.value === removedId) {
      compareNewId.value = null
    }
  }
  resetComparison()
  detailRequestSeq += 1
  loadingDocId.value = null
  detailLoading.value = false
  detailError.value = ''
  detail.value = null
  if (result.value.items.length === 1 && result.value.page > 1) {
    result.value.page -= 1
  }
  markLocalPolicyChange()
  freshness.bumpNotices()
  freshness.bumpProcesses()
  freshness.bumpAssistanceRules()
  await loadPolicyMeta()
  await loadPolicies({ syncSelection: true, forceSelectFirst: true })
}

function openRelationsManager(): void {
  void router.push({ path: '/admin', query: { tab: 'relations' } })
}

async function handlePolicyUploaded(document: PolicyListItem): Promise<void> {
  markLocalPolicyChange()
  rememberPolicies([document])
  clearFilterValues()
  result.value.page = 1
  patchRouteQuery(buildFilterQueryPatch())
  await loadPolicyMeta()
  await loadPolicies({ syncSelection: false })
  hasAutoOpened = true
  await openDetail(document.id, { scroll: false })
}

async function handlePolicyUpdated(document: PolicyListItem): Promise<void> {
  markLocalPolicyChange()
  rememberPolicies([document])
  compareOldOptions.value = replacePolicyInOptions(compareOldOptions.value, document)
  compareNewOptions.value = replacePolicyInOptions(compareNewOptions.value, document)
  await loadPolicyMeta()
  await loadPolicies({ silent: true })
  if (detail.value?.document.id === document.id) {
    try {
      const response = await getPolicy(document.id)
      if (detail.value?.document.id === document.id) {
        detail.value = response
        rememberPolicies([response.document])
      }
    } catch {
      // 详情静默刷新失败时保留当前已更新的元数据。
    }
  }
  if (
    viewMode.value === 'compare' &&
    (compareOldId.value === document.id || compareNewId.value === document.id)
  ) {
    await runCompare('replace')
  }
}

async function handlePolicyDelete(): Promise<void> {
  const document = detail.value?.document
  if (!document) {
    return
  }
  try {
    await ElMessageBox.confirm(
      `删除《${document.title}》后，其全部条款、版本关系与检索记录将一并清理，且不可恢复。`,
      '删除政策',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
        confirmButtonClass: 'el-button--danger',
      },
    )
  } catch {
    return
  }
  try {
    await deletePolicy(document.id)
    ElMessage.success('政策已删除')
    delete policyCache[document.id]
    compareOldOptions.value = compareOldOptions.value.filter(
      (item) => item.id !== document.id,
    )
    compareNewOptions.value = compareNewOptions.value.filter(
      (item) => item.id !== document.id,
    )
    if (compareOldId.value === document.id) {
      compareOldId.value = null
    }
    if (compareNewId.value === document.id) {
      compareNewId.value = null
    }
    resetComparison()
    detailRequestSeq += 1
    loadingDocId.value = null
    detailLoading.value = false
    detailError.value = ''
    detail.value = null
    if (result.value.items.length === 1 && result.value.page > 1) {
      result.value.page -= 1
    }
    markLocalPolicyChange()
    await loadPolicyMeta()
    await loadPolicies({ syncSelection: true, forceSelectFirst: true })
  } catch (error) {
    ElMessage.error(errorMessage(error, '政策删除失败'))
  }
}
</script>

<template>
  <section class="page-shell version-page">
    <template v-if="viewMode === 'reader'">
      <PolicyFilterBar
        :filters="filters"
        :status-options="statusOptions"
        :source-options="sourceOptions"
        :category-options="categoryOptions"
        :total="result.total"
        :can-reset="canResetFilters"
        :compare-pair-count="comparePairs.length"
        @keyword-change="filters.keyword = $event"
        @input="scheduleSearch"
        @search="applyFilters"
        @clear="clearSearch"
        @status-change="setStatusFromTab"
        @source-portal-change="setSourcePortal"
        @category-change="setCategory"
        @reset="resetFilters"
        @open-compare="openCompareMode"
        :is-admin="auth.isAdmin"
        @upload="uploadDialogVisible = true"
      />

      <div class="catalog-layout">
        <PolicyCatalogPanel
          ref="catalogPanelRef"
          :items="result.items"
          :loading="loading"
          :error="listError"
          :page="result.page"
          :pages="result.pages"
          :selected-id="selectedDocId"
          :is-admin="auth.isAdmin"
          @open="openDetail"
          @page-change="goToPage"
        />

        <section ref="workspaceRef" class="workspace surface">
          <header class="workspace-head">
            <span class="workspace-title">政策条款</span>
            <span v-if="detail" class="workspace-note">
              {{ detail.chunks.length }} 条
            </span>
          </header>

          <div
            ref="readerBodyRef"
            class="workspace-body"
            @scroll.passive="handleReaderScroll"
          >
            <PolicyDetailPanel
              :detail="detail"
              :loading="detailLoading"
              :error="detailError"
              :highlight-clause="highlightClause"
              :is-admin="auth.isAdmin"
              :has-results="result.items.length > 0"
              @ask="askAboutPolicy"
              @open-document="openDetail"
              @compare-relation="compareFromRelation"
              @edit="openEditDialog"
              @convert="openConvertDialog"
              @manage-relations="openRelationsManager"
              @delete="handlePolicyDelete"
            />
          </div>
        </section>
      </div>
    </template>

    <section v-else ref="workspaceRef" class="compare-workspace surface">
      <header class="compare-head">
        <button
          type="button"
          class="compare-back"
          @click="exitCompareMode"
        >
          <svg viewBox="0 0 14 14" aria-hidden="true">
            <path
              d="M8.5 2.5 4 7l4.5 4.5M4.5 7H12"
              fill="none"
              stroke="currentColor"
              stroke-linecap="round"
              stroke-linejoin="round"
              stroke-width="1.35"
            />
          </svg>
          <span>返回政策库</span>
        </button>
        <h1 class="compare-head-title">版本对比</h1>
      </header>

      <div ref="compareBodyRef" class="workspace-body">
        <PolicyDiffPanel
          :comparison="comparison"
          :old-id="compareOldId"
          :new-id="compareNewId"
          :compare-pairs="comparePairs"
          :old-select-options="oldSelectOptions"
          :new-select-options="newSelectOptions"
          :old-options-loading="oldOptionsLoading"
          :new-options-loading="newOptionsLoading"
          :loading="compareLoading"
          :error="compareError"
          @old-id-change="changeCompareOldId"
          @new-id-change="changeCompareNewId"
          @select-pair="compareFromPair"
          @swap="swapCompareSides"
          @compare="runCompare('replace')"
          @search-old="searchOldPolicies"
          @search-new="searchNewPolicies"
        />
      </div>
    </section>

    <PolicyUploadDialog
      v-model="uploadDialogVisible"
      @uploaded="handlePolicyUploaded"
    />
    <PolicyEditDialog
      v-model="editDialogVisible"
      :policy="editTarget"
      @updated="handlePolicyUpdated"
    />
    <PolicyConvertDialog
      v-model="convertDialogVisible"
      :policy="convertTarget"
      :relation-count="convertRelationCount"
      :chunk-count="convertChunkCount"
      @converted="handlePolicyConverted"
    />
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

.catalog-layout {
  display: grid;
  flex: 1;
  grid-template-columns: minmax(300px, 0.8fr) minmax(0, 1.2fr);
  gap: 14px;
  min-height: 0;
}

.workspace,
.compare-workspace {
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
}

.compare-workspace {
  flex: 1;
}

.workspace-head {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  padding: 13px 18px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.9), rgba(250, 248, 242, 0.72));
  border-bottom: 1px solid var(--line);
}

.workspace-title {
  color: var(--ink-soft);
  font-family: var(--font-serif);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.05em;
}

.workspace-note {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.compare-head {
  display: flex;
  flex: 0 0 auto;
  gap: 14px;
  align-items: center;
  padding: 11px 18px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0.9), rgba(250, 248, 242, 0.72));
  border-bottom: 1px solid var(--line);
}

.compare-back {
  display: inline-flex;
  gap: 5px;
  align-items: center;
  height: 32px;
  padding: 0 11px;
  color: var(--ink-soft);
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.compare-back svg {
  width: 13px;
  height: 13px;
}

.compare-back:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.18);
}

.compare-head-title {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 16px;
  font-weight: 600;
  letter-spacing: 0.03em;
}

.workspace-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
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

  .workspace {
    margin-top: 12px;
    scroll-margin-top: calc(var(--nav-height) + 12px);
  }
}

@media (max-width: 760px) {
  .version-page {
    padding: 10px 12px 24px;
  }
}
</style>
