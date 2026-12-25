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

import { deleteNotice } from '@/api/admin'
import type { ContentConversionResponse } from '@/api/admin'
import { listNotices } from '@/api/notices'
import ErrorBanner from '@/components/common/ErrorBanner.vue'
import PaginationBar from '@/components/common/PaginationBar.vue'
import PillTabs from '@/components/common/PillTabs.vue'
import SearchInput from '@/components/common/SearchInput.vue'
import NoticeConvertDialog from '@/components/notice/NoticeConvertDialog.vue'
import NoticeFormDialog from '@/components/notice/NoticeFormDialog.vue'
import ClauseContent from '@/components/policy/ClauseContent.vue'
import type {
  NoticeAttachmentLink,
  NoticeListItem,
  NoticeSourcePortal,
} from '@/api/notices'
import { useAuthStore } from '@/stores/auth'
import { useFreshnessStore } from '@/stores/freshness'
import {
  NOTICE_SOURCE_PORTAL_LABELS,
  NOTICE_TYPE_LABELS,
  errorMessage,
  formatDate,
  safeExternalUrl,
} from '@/utils/display'

defineOptions({ name: 'NoticeView' })

interface ResolvedAttachment {
  name: string
  url: string
}

const DYNAMIC_ATTACHMENT_RE = /download\.jsp|downloadattachurl|wbfileid/i
const IMAGE_EXTENSION_RE = /\.(?:jpe?g|png|gif|webp|bmp)$/i
const NARROW_MEDIA_QUERY = '(max-width: 960px)'

type NoticeScope = 'current' | 'all' | 'archive'

const sourceOptions: Array<{ value: NoticeSourcePortal | ''; label: string }> = [
  { value: '', label: '全部来源' },
  { value: 'jwc', label: NOTICE_SOURCE_PORTAL_LABELS.jwc },
  { value: 'xsgl', label: NOTICE_SOURCE_PORTAL_LABELS.xsgl },
]

const scopeOptions: Array<{ value: NoticeScope; label: string }> = [
  { value: 'current', label: '当前学年' },
  { value: 'all', label: '全部' },
  { value: 'archive', label: '往期归档' },
]

const filters = reactive<{
  source: NoticeSourcePortal | ''
  scope: NoticeScope
  keyword: string
}>({
  source: '',
  scope: 'current',
  keyword: '',
})

const noticeRevealKey = ref(0)
let lastNoticeRevealIds = ''

const canReset = computed(() =>
  Boolean(
    filters.keyword.trim() ||
      filters.source !== '' ||
      filters.scope !== 'current',
  ),
)

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const freshness = useFreshnessStore()
// 记录最近一次同步通知数据的版本，激活时据此判断是否需要静默刷新。
const seenNoticesVersion = ref(freshness.noticesVersion)
const result = ref({
  items: [] as NoticeListItem[],
  page: 1,
  page_size: 10,
  total: 0,
  pages: 0,
})
const loading = ref(false)
const loadError = ref('')
const selectedNoticeId = ref<number | null>(null)
const listRef = ref<HTMLElement | null>(null)
const workspaceRef = ref<HTMLElement | null>(null)
const readerBodyRef = ref<HTMLElement | null>(null)
const noticeFormVisible = ref(false)
const editingNotice = ref<NoticeListItem | null>(null)
const convertDialogVisible = ref(false)
const convertingNotice = ref<NoticeListItem | null>(null)
const deletingNotice = ref(false)
let searchTimer: number | undefined
let loadRequestSeq = 0
let viewActive = true
let activatedBefore = false

const VALID_SOURCES = new Set<NoticeSourcePortal>(['xsgl', 'jwc'])

// 筛选或翻页导致列表数据批次变化时，重新触发逐项淡入。
watch(
  () => [loading.value, result.value.items] as const,
  ([isLoading, items]) => {
    if (isLoading || !items.length) {
      return
    }
    // 仅列表 ID 序列变化时重播入场动画，原地编辑刷新不销毁重建整列 DOM。
    const idSignature = items.map((item) => item.id).join(',')
    if (idSignature === lastNoticeRevealIds) {
      return
    }
    lastNoticeRevealIds = idSignature
    noticeRevealKey.value += 1
  },
  { immediate: true },
)

const selectedNotice = computed<NoticeListItem | null>(() => {
  if (selectedNoticeId.value === null) {
    return null
  }
  return result.value.items.find((item) => item.id === selectedNoticeId.value) ?? null
})

const selectedAttachments = computed<ResolvedAttachment[]>(() => {
  const notice = selectedNotice.value
  if (!notice) {
    return []
  }
  return safeAttachments(notice).map((link, index) => ({
    name: attachmentName(link, index),
    url: link.url,
  }))
})

const selectedImageAttachments = computed<ResolvedAttachment[]>(() =>
  selectedAttachments.value.filter((attachment) => isImageAttachment(attachment.url)),
)

const selectedFileAttachments = computed<ResolvedAttachment[]>(() =>
  selectedAttachments.value.filter((attachment) => !isImageAttachment(attachment.url)),
)

const selectedImagePreviewUrls = computed(() =>
  selectedImageAttachments.value.map((attachment) => attachment.url),
)

const selectedSourceUrl = computed(() => safeExternalUrl(selectedNotice.value?.source_url))

function readQueryString(raw: unknown): string {
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' ? value.trim() : ''
}

function readQueryPage(raw: unknown): number {
  const parsed = Number(readQueryString(raw))
  return Number.isInteger(parsed) && parsed > 0 ? parsed : 1
}

function parsePositiveId(raw: unknown): number | null {
  const value = readQueryString(raw)
  if (!value) {
    return null
  }
  const parsed = Number(value)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null
}

function routeNoticeId(): number | null {
  return parsePositiveId(route.query.id)
}

function readRouteScopeParam(): NoticeScope | null {
  const raw = readQueryString(route.query.scope)
  if (raw === 'current' || raw === 'all' || raw === 'archive') {
    return raw
  }
  return null
}

function readRouteSemesterOnly(): boolean | null {
  const raw = readQueryString(route.query.semesterOnly)
  if (raw === '0' || raw === 'false') {
    return false
  }
  if (raw === '1' || raw === 'true') {
    return true
  }
  return null
}

function readRouteExpiredOnly(): boolean {
  const raw = readQueryString(route.query.expiredOnly)
  return raw === '1' || raw === 'true'
}

function hasExplicitFilterQuery(): boolean {
  return Boolean(
    readQueryString(route.query.source) ||
      readRouteScopeParam() !== null ||
      readRouteSemesterOnly() !== null ||
      readRouteExpiredOnly() ||
      routeKeyword() ||
      readQueryString(route.query.page),
  )
}

function resolveRouteScope(keyword: string): NoticeScope {
  const explicitScope = readRouteScopeParam()
  if (explicitScope !== null) {
    return explicitScope
  }
  if (readRouteExpiredOnly()) {
    return 'archive'
  }
  const explicitSemester = readRouteSemesterOnly()
  if (explicitSemester === false) {
    return 'all'
  }
  if (explicitSemester === true) {
    return 'current'
  }
  // 从办事清单跳往 /notices?keyword=... 且未显式指定范围时放开当前学年筛选。
  return keyword ? 'all' : 'current'
}

function hydrateFromRoute(): boolean {
  let changed = false
  const keyword = readQueryString(route.query.keyword)
  const rawSource = readQueryString(route.query.source)
  const nextSource: NoticeSourcePortal | '' = VALID_SOURCES.has(rawSource as NoticeSourcePortal)
    ? (rawSource as NoticeSourcePortal)
    : ''
  const nextScope = resolveRouteScope(keyword)
  const nextPage = readQueryPage(route.query.page)

  if (filters.keyword.trim() !== keyword) {
    filters.keyword = keyword
    changed = true
  }
  if (filters.source !== nextSource) {
    filters.source = nextSource
    changed = true
  }
  if (filters.scope !== nextScope) {
    filters.scope = nextScope
    changed = true
  }
  if (result.value.page !== nextPage) {
    result.value.page = nextPage
    changed = true
  }
  return changed
}

function syncRouteQuery(): void {
  if (route.name !== 'notices') {
    return
  }
  const keyword = filters.keyword.trim()
  const nextSource = filters.source || undefined
  const nextKeyword = keyword || undefined
  // 当前学年默认省略；带 keyword 时显式保留 scope=current，避免刷新误判为关键词兜底跳转。
  const nextScope =
    filters.scope === 'current'
      ? keyword
        ? 'current'
        : undefined
      : filters.scope
  const nextPage = result.value.page > 1 ? String(result.value.page) : undefined
  const nextId = selectedNoticeId.value ? String(selectedNoticeId.value) : undefined

  const currentSource = readQueryString(route.query.source) || undefined
  const currentKeyword = readQueryString(route.query.keyword) || undefined
  const currentScope = readQueryString(route.query.scope) || undefined
  const currentExpiredOnly = readQueryString(route.query.expiredOnly) || undefined
  const currentSemester = readQueryString(route.query.semesterOnly) || undefined
  const currentPage = readQueryString(route.query.page) || undefined
  const currentId = readQueryString(route.query.id) || undefined
  if (
    currentSource === nextSource &&
    currentKeyword === nextKeyword &&
    currentScope === nextScope &&
    currentExpiredOnly === undefined &&
    currentSemester === undefined &&
    currentPage === nextPage &&
    currentId === nextId
  ) {
    return
  }

  const nextQuery = { ...route.query }
  delete nextQuery.expiredOnly
  delete nextQuery.semesterOnly
  if (nextSource) {
    nextQuery.source = nextSource
  } else {
    delete nextQuery.source
  }
  if (nextKeyword) {
    nextQuery.keyword = nextKeyword
  } else {
    delete nextQuery.keyword
  }
  if (nextScope) {
    nextQuery.scope = nextScope
  } else {
    delete nextQuery.scope
  }
  if (nextPage) {
    nextQuery.page = nextPage
  } else {
    delete nextQuery.page
  }
  if (nextId) {
    nextQuery.id = nextId
  } else {
    delete nextQuery.id
  }
  void router.replace({ path: route.path, query: nextQuery })
}

function syncSelectedQuery(): void {
  if (route.name !== 'notices') {
    return
  }
  const nextId = selectedNoticeId.value ? String(selectedNoticeId.value) : undefined
  const currentId = readQueryString(route.query.id) || undefined
  if (nextId === currentId) {
    return
  }
  const nextQuery = { ...route.query }
  if (nextId) {
    nextQuery.id = nextId
  } else {
    delete nextQuery.id
  }
  void router.replace({ path: route.path, query: nextQuery })
}

function resolveSelectionAfterLoad(
  preferredId: number | null = selectedNoticeId.value,
): void {
  const items = result.value.items
  const matched =
    preferredId !== null ? items.find((item) => item.id === preferredId) : undefined
  selectedNoticeId.value = matched?.id ?? items[0]?.id ?? null
  syncSelectedQuery()
}

function applyRouteIdSelection(): void {
  const requested = routeNoticeId()
  if (requested === selectedNoticeId.value) {
    return
  }
  selectedNoticeId.value = requested
  if (!result.value.items.length) {
    return
  }
  const matched =
    requested !== null
      ? result.value.items.find((item) => item.id === requested)
      : undefined
  selectedNoticeId.value = matched?.id ?? result.value.items[0].id
  syncSelectedQuery()
}

function scrollSelectedRowIntoView(): void {
  const container = listRef.value
  if (!container) {
    return
  }
  const row = container.querySelector<HTMLElement>('.notice-row.is-selected')
  if (!row) {
    return
  }
  const containerRect = container.getBoundingClientRect()
  const rowRect = row.getBoundingClientRect()
  if (rowRect.top < containerRect.top) {
    container.scrollTop += rowRect.top - containerRect.top - 6
  } else if (rowRect.bottom > containerRect.bottom) {
    container.scrollTop += rowRect.bottom - containerRect.bottom + 6
  }
}

onMounted(() => {
  hydrateFromRoute()
  const requestedId = routeNoticeId()
  selectedNoticeId.value = requestedId
  if (requestedId !== null) {
    void openRouteNotice()
  } else {
    void loadNotices()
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
  // KeepAlive 首次挂载也会触发 onActivated，此时路由与加载已由 onMounted 处理。
  const isFirstActivation = !activatedBefore
  activatedBefore = true
  // 缓存页重新激活时补处理带筛选/keyword/id 进入的场景，恢复无 query 返回的筛选 URL，并同步管理端改动。
  let routeApplied = false
  if (!isFirstActivation && route.name === 'notices') {
    if (Object.keys(route.query).length === 0) {
      syncRouteQuery()
    } else {
      routeApplied = applyRouteKeyword(true)
      if (!routeApplied) {
        const requestedId = routeNoticeId()
        if (requestedId !== null) {
          // 仅带 id 进入时保留已定位页码；带显式筛选/页码时先按路由同步条件。
          const explicitQuery = hasExplicitFilterQuery()
          const stateStale = explicitQuery ? hydrateFromRoute() : false
          selectedNoticeId.value = requestedId
          void openRouteNotice({ stateStale })
          routeApplied = true
        } else if (hydrateFromRoute()) {
          selectedNoticeId.value = routeNoticeId()
          void loadNotices()
          routeApplied = true
        } else {
          applyRouteIdSelection()
        }
      }
    }
  }
  if (seenNoticesVersion.value !== freshness.noticesVersion) {
    seenNoticesVersion.value = freshness.noticesVersion
    // route query 触发的加载已拿到最新数据时无需重复拉取。
    if (!routeApplied) {
      void loadNotices({ silent: true })
    }
  }
  viewActive = true
  void nextTick(() => scrollSelectedRowIntoView())
})

watch(
  () => [
    route.query.source,
    route.query.scope,
    route.query.semesterOnly,
    route.query.expiredOnly,
    route.query.keyword,
    route.query.page,
  ],
  () => {
    // 缓存期间 watch 仍会触发，非当前页时忽略其他路由的 query 变化。
    if (!viewActive || route.name !== 'notices') {
      return
    }
    if (hydrateFromRoute()) {
      const requestedId = routeNoticeId()
      if (requestedId !== null) {
        selectedNoticeId.value = requestedId
        void openRouteNotice({ stateStale: true })
      } else {
        selectedNoticeId.value = null
        void loadNotices()
      }
    }
  },
)

watch(
  () => route.query.id,
  () => {
    if (!viewActive || route.name !== 'notices') {
      return
    }
    const requested = routeNoticeId()
    if (requested === selectedNoticeId.value) {
      if (requested !== null) {
        void nextTick(() => scrollSelectedRowIntoView())
      }
      return
    }
    if (requested === null) {
      selectedNoticeId.value = null
      // 加载进行中由列表响应统一校验选中，避免与筛选触发的请求互相覆盖。
      if (loading.value || !result.value.items.length) {
        return
      }
      selectedNoticeId.value = result.value.items[0]?.id ?? null
      syncSelectedQuery()
      return
    }
    void openRouteNotice()
  },
)

watch(
  () => [selectedNoticeId.value, result.value.items, loading.value] as const,
  async ([, , isLoading]) => {
    if (isLoading || selectedNoticeId.value === null) {
      return
    }
    await nextTick()
    scrollSelectedRowIntoView()
  },
  { flush: 'post', immediate: true },
)

watch(selectedNoticeId, async () => {
  await nextTick()
  if (readerBodyRef.value) {
    readerBodyRef.value.scrollTop = 0
  }
})

function applyRouteKeyword(forceReset = false): boolean {
  const keyword = routeKeyword()
  if (!keyword) {
    return false
  }
  const explicitScope = readRouteScopeParam()
  const explicitSemester = readRouteSemesterOnly()
  if (explicitScope !== null || explicitSemester !== null) {
    if (hydrateFromRoute()) {
      selectedNoticeId.value = routeNoticeId()
      void loadNotices()
      return true
    }
    return false
  }
  const keywordChanged = keyword !== filters.keyword
  const filtersDirty = filters.source !== '' || filters.scope !== 'all'
  if (!keywordChanged && (!forceReset || !filtersDirty)) {
    return false
  }
  filters.keyword = keyword
  filters.source = ''
  // 关键词兜底跳往常可能命中往期通知，切换为“全部”避免显示空页。
  filters.scope = 'all'
  // URL 未显式指定 id 时清空旧选中，加载后默认选中第一条匹配通知。
  selectedNoticeId.value = routeNoticeId()
  applyFilters()
  return true
}

function routeKeyword(): string {
  const raw = route.query.keyword
  const value = Array.isArray(raw) ? raw[0] : raw
  return typeof value === 'string' ? value.trim() : ''
}

async function openRouteNotice(options: { stateStale?: boolean } = {}): Promise<void> {
  const targetId = routeNoticeId()
  if (targetId === null) {
    return
  }
  const inCurrentPage = result.value.items.some((item) => item.id === targetId)
  if (!hasExplicitFilterQuery()) {
    // 仅带 id 再次进入且当前列表就是完整通知目录时直接选中，
    // 避免把已放开的“当前学年”筛选重置回默认再回退，造成重复请求与骨架屏闪烁。
    if (
      !options.stateStale &&
      filters.source === '' &&
      filters.keyword.trim() === '' &&
      filters.scope !== 'archive' &&
      inCurrentPage
    ) {
      selectedNoticeId.value = targetId
      syncRouteQuery()
      await nextTick()
      scrollSelectedRowIntoView()
      return
    }
    // 其余情况恢复默认筛选，确保左侧展示完整通知目录后再定位目标。
    if (filters.source !== '') {
      filters.source = ''
    }
    if (filters.keyword.trim() !== '') {
      filters.keyword = ''
    }
    if (filters.scope !== 'current') {
      filters.scope = 'current'
    }
    selectedNoticeId.value = targetId
    await loadNotices({
      locateNoticeId: targetId,
      allowSemesterFallback: true,
      scrollSelected: true,
    })
    return
  }
  if (!options.stateStale && inCurrentPage) {
    selectedNoticeId.value = targetId
    syncSelectedQuery()
    await nextTick()
    scrollSelectedRowIntoView()
    return
  }
  selectedNoticeId.value = targetId
  await loadNotices({
    locateNoticeId: targetId,
    allowSemesterFallback: true,
    scrollSelected: true,
  })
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

function askAboutNotice(notice: NoticeListItem): void {
  void router.push({
    path: '/chat',
    query: {
      draft: `关于《${notice.title}》，`,
    },
  })
}

function openCreateNotice(): void {
  editingNotice.value = null
  noticeFormVisible.value = true
}

function openEditNotice(): void {
  if (!selectedNotice.value) {
    return
  }
  editingNotice.value = selectedNotice.value
  noticeFormVisible.value = true
}

function openConvertNotice(): void {
  if (!selectedNotice.value) {
    return
  }
  convertingNotice.value = selectedNotice.value
  convertDialogVisible.value = true
}

async function handleNoticeConverted(
  _response: ContentConversionResponse,
): Promise<void> {
  convertingNotice.value = null
  freshness.bumpNotices()
  freshness.bumpPolicies()
  freshness.bumpProcesses()
  freshness.bumpAssistanceRules()
  seenNoticesVersion.value = freshness.noticesVersion
  if (result.value.items.length === 1 && result.value.page > 1) {
    result.value.page -= 1
  }
  selectedNoticeId.value = null
  syncSelectedQuery()
  await loadNotices()
}

async function handleNoticeSaved(
  notice: NoticeListItem,
  mode: 'create' | 'edit',
): Promise<void> {
  editingNotice.value = null
  freshness.bumpNotices()
  freshness.bumpAssistanceRules()
  seenNoticesVersion.value = freshness.noticesVersion
  if (mode === 'create') {
    filters.keyword = ''
    filters.source = ''
    filters.scope = 'all'
    result.value.page = 1
    selectedNoticeId.value = notice.id
    syncRouteQuery()
    await loadNotices({ locateNoticeId: notice.id, scrollSelected: true })
    return
  }
  await loadNotices({ silent: true })
}

async function removeSelectedNotice(): Promise<void> {
  const notice = selectedNotice.value
  if (!notice || deletingNotice.value) {
    return
  }
  try {
    await ElMessageBox.confirm(
      `删除通知「${notice.title}」后不可恢复，后续同步也不会再次添加该通知。`,
      '删除通知',
      {
        confirmButtonText: '确认删除',
        cancelButtonText: '取消',
        type: 'warning',
        confirmButtonClass: 'el-button--danger',
      },
    )
  } catch {
    return
  }
  deletingNotice.value = true
  try {
    await deleteNotice(notice.id)
    ElMessage.success('通知已删除')
    freshness.bumpNotices()
    freshness.bumpAssistanceRules()
    seenNoticesVersion.value = freshness.noticesVersion
    if (result.value.items.length === 1 && result.value.page > 1) {
      result.value.page -= 1
    }
    selectedNoticeId.value = null
    syncSelectedQuery()
    await loadNotices()
  } catch (error) {
    ElMessage.error(errorMessage(error, '通知删除失败'))
  } finally {
    deletingNotice.value = false
  }
}

function selectNotice(id: number): void {
  if (selectedNoticeId.value === id) {
    return
  }
  selectedNoticeId.value = id
  syncSelectedQuery()
  if (window.matchMedia(NARROW_MEDIA_QUERY).matches) {
    void nextTick(() => {
      workspaceRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
  }
}

async function loadNotices(
  options: {
    silent?: boolean
    scrollListTop?: boolean
    scrollReaderTop?: boolean
    scrollSelected?: boolean
    locateNoticeId?: number | null
    allowSemesterFallback?: boolean
  } = {},
): Promise<void> {
  const requestId = ++loadRequestSeq
  const targetLocateId = options.locateNoticeId ?? null
  if (!options.silent) {
    loading.value = true
    loadError.value = ''
  }
  const fetchPage = (page: number) =>
    listNotices({
      page,
      page_size: result.value.page_size,
      exclude_calendar: true,
      source_portal: filters.source || undefined,
      only_active: filters.scope === 'current',
      expired_only: filters.scope === 'archive' || undefined,
      keyword: filters.keyword.trim() || undefined,
      locate_notice_id: targetLocateId ?? undefined,
    })
  let applied = false
  try {
    let response = await fetchPage(targetLocateId !== null ? 1 : result.value.page)
    if (requestId !== loadRequestSeq) {
      return
    }
    if (
      targetLocateId !== null &&
      options.allowSemesterFallback &&
      filters.scope === 'current' &&
      !response.items.some((item) => item.id === targetLocateId)
    ) {
      // 当前学年筛选下未命中目标时切换为“全部”重新定位，并保留完整通知目录。
      filters.scope = 'all'
      response = await fetchPage(1)
      if (requestId !== loadRequestSeq) {
        return
      }
    }
    result.value = response
    resolveSelectionAfterLoad(targetLocateId ?? selectedNoticeId.value)
    if (targetLocateId !== null) {
      // 定位可能自动翻页或放开学期筛选，同步 URL 保持刷新后状态一致。
      syncRouteQuery()
    }
    applied = true
  } catch (error) {
    if (requestId !== loadRequestSeq) {
      return
    }
    if (!options.silent) {
      loadError.value = errorMessage(error, '通知加载失败')
    }
  } finally {
    if (requestId === loadRequestSeq) {
      loading.value = false
    }
  }
  if (!applied || requestId !== loadRequestSeq) {
    return
  }
  if (options.scrollListTop) {
    // 等 loading 结束、列表重新挂载后再滚动，避免命中骨架屏空节点。
    await nextTick()
    if (requestId !== loadRequestSeq) {
      return
    }
    if (listRef.value) {
      listRef.value.scrollTop = 0
    }
    if (options.scrollReaderTop && readerBodyRef.value) {
      readerBodyRef.value.scrollTop = 0
    }
  } else if (options.scrollSelected) {
    await nextTick()
    if (requestId === loadRequestSeq) {
      scrollSelectedRowIntoView()
    }
  } else if (options.scrollReaderTop) {
    await nextTick()
    if (requestId === loadRequestSeq && readerBodyRef.value) {
      readerBodyRef.value.scrollTop = 0
    }
  }
}

function applyFilters(): void {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
    searchTimer = undefined
  }
  result.value.page = 1
  syncRouteQuery()
  void loadNotices()
}

function resetFilters(): void {
  if (searchTimer !== undefined) {
    window.clearTimeout(searchTimer)
    searchTimer = undefined
  }
  filters.source = ''
  filters.scope = 'current'
  filters.keyword = ''
  result.value.page = 1
  selectedNoticeId.value = null
  syncRouteQuery()
  void loadNotices({ scrollListTop: true, scrollReaderTop: true })
}

function setScope(scope: NoticeScope): void {
  if (filters.scope === scope) {
    return
  }
  filters.scope = scope
  applyFilters()
}

function handleScopeChange(value: string): void {
  setScope(value as NoticeScope)
}

function goToPage(page: number): void {
  if (page < 1 || page > result.value.pages || page === result.value.page) {
    return
  }
  result.value.page = page
  syncRouteQuery()
  void loadNotices({ scrollListTop: true })
}

function portalLabel(notice: NoticeListItem): string {
  return NOTICE_SOURCE_PORTAL_LABELS[notice.source_portal] ?? notice.source_portal
}

function rawAttachment(link: NoticeAttachmentLink): ResolvedAttachment {
  if (typeof link === 'string') {
    return { name: '', url: link }
  }
  return { name: link.name?.trim() ?? '', url: link.url }
}

function attachmentName(link: ResolvedAttachment, index: number): string {
  if (link.name) {
    return link.name
  }
  const fallback = `附件 ${index + 1}`
  if (DYNAMIC_ATTACHMENT_RE.test(link.url)) {
    return fallback
  }
  try {
    const path = decodeURIComponent(new URL(link.url).pathname)
    const basename = path.split('/').filter(Boolean).pop() ?? ''
    if (!basename || basename.toLowerCase().endsWith('.jsp')) {
      return fallback
    }
    return basename
  } catch {
    return fallback
  }
}

function isImageAttachment(url: string): boolean {
  try {
    const parsed = new URL(url)
    return IMAGE_EXTENSION_RE.test(decodeURIComponent(parsed.pathname))
  } catch {
    return IMAGE_EXTENSION_RE.test(url.split('?')[0] ?? url)
  }
}

function safeAttachments(notice: NoticeListItem): ResolvedAttachment[] {
  const seen = new Set<string>()
  const items: ResolvedAttachment[] = []
  for (const link of notice.attachment_links) {
    const resolved = rawAttachment(link)
    const safeUrl = safeExternalUrl(resolved.url)
    if (!safeUrl || seen.has(safeUrl)) {
      continue
    }
    seen.add(safeUrl)
    items.push({ name: resolved.name, url: safeUrl })
  }
  return items
}
</script>

<template>
  <section class="page-shell notice-page">
    <div class="filter-bar">
      <SearchInput
        v-model="filters.keyword"
        placeholder="搜索通知标题或正文"
        @input="scheduleSearch"
        @search="applyFilters"
        @clear="clearSearch"
      />

      <PillTabs
        :model-value="filters.scope"
        :options="scopeOptions"
        aria-label="通知时效"
        @change="handleScopeChange"
      />

      <el-select
        v-model="filters.source"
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

      <button
        type="button"
        class="reset-button"
        :disabled="!canReset"
        @click="resetFilters"
      >
        重置
      </button>

      <div class="toolbar-trailing">
        <span class="toolbar-count">{{ result.total }} 条</span>
        <button
          v-if="auth.isAdmin"
          type="button"
          class="upload-entry-button"
          @click="openCreateNotice"
        >
          上传通知
        </button>
      </div>
    </div>

    <div class="notice-layout">
      <section class="notice-panel surface">
        <div class="panel-head">
          <span>通知</span>
          <span>{{ result.page }} / {{ result.pages || 1 }}</span>
        </div>

        <div v-if="loading" class="list-loading">
          <div v-for="index in 6" :key="index" class="loading-row">
            <span class="skeleton-line short"></span>
            <span class="skeleton-line"></span>
          </div>
        </div>

        <ErrorBanner v-else-if="loadError" class="list-error-banner" :message="loadError" />

        <div v-else-if="!result.items.length" class="empty">
          <div>
            <strong>没有匹配的通知</strong>
            <p>调整筛选条件后重试</p>
          </div>
        </div>

        <div v-else ref="listRef" class="notice-list">
          <article
            v-for="(notice, index) in result.items"
            :key="`${noticeRevealKey}-${notice.id}`"
            class="notice-row"
            :class="{
              'is-selected': selectedNoticeId === notice.id,
              active: selectedNoticeId === notice.id,
            }"
            :style="{ '--stagger-delay': `${Math.min(index * 25, 160)}ms` }"
            role="button"
            tabindex="0"
            :aria-label="`阅读通知：${notice.title}`"
            @click="selectNotice(notice.id)"
            @keydown.enter.prevent="selectNotice(notice.id)"
            @keydown.space.prevent="selectNotice(notice.id)"
          >
            <div class="notice-main">
              <span class="notice-title">{{ notice.title }}</span>
              <p class="notice-meta">
                <span class="notice-source">{{ portalLabel(notice) }}</span>
                <span class="notice-date">{{ formatDate(notice.publish_date) }}</span>
                <span v-if="notice.is_pinned" class="notice-pinned-tag">置顶</span>
                <span
                  v-if="auth.isAdmin && notice.keep_forever"
                  class="notice-keep-tag"
                >
                  长期保留
                </span>
                <span
                  v-if="notice.is_expired && !notice.keep_forever"
                  class="status-tag is-expired notice-expired"
                >
                  往期归档
                </span>
              </p>
            </div>
          </article>
        </div>

        <PaginationBar
          :page="result.page"
          :pages="result.pages"
          @change="goToPage"
        />
      </section>

      <section ref="workspaceRef" class="workspace surface">
        <header class="workspace-head">
          <span class="workspace-title">通知正文</span>
          <span v-if="selectedNotice" class="workspace-note">
            {{ portalLabel(selectedNotice) }}
          </span>
        </header>

        <div ref="readerBodyRef" class="workspace-body">
          <article v-if="selectedNotice" :key="selectedNotice.id" class="reader">
            <header class="reader-head">
              <div class="reader-eyebrow">
                <span class="reader-doc">{{ portalLabel(selectedNotice) }}</span>
                <span v-if="selectedNotice.is_pinned" class="notice-pinned-tag">置顶</span>
                <span
                  v-if="auth.isAdmin && selectedNotice.keep_forever"
                  class="notice-keep-tag"
                >
                  长期保留
                </span>
                <span
                  v-if="selectedNotice.is_expired && !selectedNotice.keep_forever"
                  class="status-tag is-expired"
                >
                  往期归档
                </span>
                <a
                  v-if="selectedSourceUrl"
                  class="reader-source-link"
                  :href="selectedSourceUrl ?? undefined"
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
              <h2>{{ selectedNotice.title }}</h2>
              <div class="reader-meta">
                <span>{{ portalLabel(selectedNotice) }}</span>
                <span>{{ NOTICE_TYPE_LABELS[selectedNotice.notice_type] ?? selectedNotice.notice_type }}</span>
                <span>发布 {{ formatDate(selectedNotice.publish_date) }}</span>
              </div>
              <div class="reader-actions">
                <button
                  type="button"
                  class="reader-ask"
                  @click="askAboutNotice(selectedNotice)"
                >
                  针对此通知提问
                </button>
                <template v-if="auth.isAdmin">
                  <button
                    type="button"
                    class="reader-admin"
                    @click="openEditNotice"
                  >
                    编辑
                  </button>
                  <button
                    type="button"
                    class="reader-admin"
                    @click="openConvertNotice"
                  >
                    转为政策
                  </button>
                  <button
                    type="button"
                    class="reader-admin is-danger"
                    :disabled="deletingNotice"
                    @click="removeSelectedNotice"
                  >
                    {{ deletingNotice ? '删除中…' : '删除' }}
                  </button>
                </template>
              </div>
            </header>

            <section class="reader-section">
              <ClauseContent :content="selectedNotice.content ?? ''" />
              <p v-if="!(selectedNotice.content ?? '').trim()" class="reader-empty-content">
                正文暂未采集
              </p>
            </section>

            <section v-if="selectedImageAttachments.length" class="reader-section">
              <h3>图片附件</h3>
              <div class="reader-images">
                <el-image
                  v-for="(image, index) in selectedImageAttachments"
                  :key="image.url"
                  class="reader-image"
                  :src="image.url"
                  :alt="image.name"
                  :preview-src-list="selectedImagePreviewUrls"
                  :initial-index="index"
                  preview-teleported
                  hide-on-click-modal
                  loading="lazy"
                  fit="contain"
                >
                  <template #error>
                    <a
                      class="reader-image-error"
                      :href="image.url"
                      :title="image.name"
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      图片加载失败 · 点击打开原图
                    </a>
                  </template>
                </el-image>
              </div>
              <p class="reader-image-hint">点击图片可放大查看</p>
            </section>

            <section v-if="selectedFileAttachments.length" class="reader-section">
              <h3>附件</h3>
              <div class="attachment-list">
                <a
                  v-for="link in selectedFileAttachments"
                  :key="link.url"
                  class="attachment-chip"
                  :href="link.url"
                  :title="link.name"
                  :aria-label="`附件：${link.name}`"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  <svg viewBox="0 0 20 20" aria-hidden="true">
                    <path
                      d="M14.3 8.6 8.8 14.1a3.1 3.1 0 0 1-4.4-4.4l6-6a2.2 2.2 0 0 1 3.1 3.1L7.6 12.7a1.2 1.2 0 0 1-1.7-1.7l5.4-5.4"
                      fill="none"
                      stroke="currentColor"
                      stroke-linecap="round"
                      stroke-width="1.2"
                    />
                  </svg>
                  <span class="attachment-name">{{ link.name }}</span>
                </a>
              </div>
            </section>
          </article>

          <div v-else-if="loading" class="workspace-empty">正在加载通知…</div>
          <div v-else-if="loadError" class="workspace-empty">通知加载失败</div>
          <div v-else class="workspace-empty">
            {{ result.items.length ? '选择左侧通知查看正文' : '当前筛选条件下暂无通知' }}
          </div>
        </div>
      </section>
    </div>

    <NoticeFormDialog
      v-model="noticeFormVisible"
      :notice="editingNotice"
      @saved="handleNoticeSaved"
    />
    <NoticeConvertDialog
      v-model="convertDialogVisible"
      :notice="convertingNotice"
      @converted="handleNoticeConverted"
    />
  </section>
</template>

<style scoped>
.notice-page {
  display: flex;
  flex-direction: column;
  height: calc(100vh - var(--nav-height));
  height: calc(100dvh - var(--nav-height));
  padding: 14px clamp(16px, 2.6vw, 34px) 22px;
}

.filter-bar {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  padding: 0 0 14px;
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

.reset-button:not(:disabled):hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.reset-button:disabled {
  opacity: 0.42;
  cursor: not-allowed;
}

.toolbar-trailing {
  display: inline-flex;
  gap: 10px;
  align-items: center;
  margin-left: auto;
}

.toolbar-count {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.upload-entry-button {
  display: inline-flex;
  align-items: center;
  height: 34px;
  padding: 0 13px;
  color: #fff;
  background: var(--indigo);
  border: 1px solid var(--indigo);
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition:
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.upload-entry-button:hover {
  background: var(--indigo-deep);
  border-color: var(--indigo-deep);
}

.notice-layout {
  display: grid;
  flex: 1;
  grid-template-columns: minmax(300px, 0.8fr) minmax(0, 1.2fr);
  gap: 14px;
  min-height: 0;
}

.notice-panel {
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

.list-error-banner {
  margin: 18px;
}

.notice-list {
  flex: 1;
  min-height: 0;
  padding: 6px;
  overflow-y: auto;
}

.notice-row {
  position: relative;
  display: flex;
  gap: 10px;
  align-items: flex-start;
  padding: 13px 14px;
  border-radius: 14px;
  cursor: pointer;
  animation: notice-row-in 240ms var(--ease) backwards;
  animation-delay: var(--stagger-delay, 0ms);
  transition:
    background-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.notice-row::before {
  position: absolute;
  top: 16px;
  bottom: 16px;
  left: 3px;
  width: 3px;
  content: '';
  background: var(--indigo);
  border-radius: 999px;
  opacity: 0;
  transform: scaleY(0.35);
  transition:
    opacity var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.notice-row:hover,
.notice-row:focus-visible {
  background: #fbfaf6;
  box-shadow:
    inset 0 0 0 1px rgba(16, 24, 40, 0.04),
    0 6px 16px -16px rgba(30, 58, 95, 0.3);
}

.notice-row:focus-visible {
  outline: 2px solid rgba(30, 58, 95, 0.32);
  outline-offset: -2px;
}

.notice-row.is-selected {
  background: var(--indigo-faint);
  box-shadow:
    inset 0 0 0 1px rgba(30, 58, 95, 0.2),
    0 5px 14px -12px rgba(30, 58, 95, 0.35);
  transform: translateY(-1px);
}

.notice-row.is-selected::before {
  opacity: 1;
  transform: scaleY(1);
}

.notice-main {
  min-width: 0;
}

.notice-title {
  display: -webkit-box;
  overflow: hidden;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 15.5px;
  font-weight: 600;
  line-height: 1.5;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  transition: color var(--dur-fast) var(--ease);
}

.notice-row:hover .notice-title {
  color: var(--indigo);
}

.notice-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 3px 0;
  align-items: center;
  margin: 5px 0 0;
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.notice-meta .notice-date::before {
  margin: 0 7px;
  content: '·';
}

.notice-expired {
  padding: 1px 6px;
  margin-left: 8px;
  font-family: var(--font-sans);
  font-size: 11px;
  line-height: 1.5;
}

.notice-pinned-tag {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  color: var(--amber);
  background: linear-gradient(180deg, #fffaf1, var(--amber-faint));
  border: 1px solid rgba(180, 83, 9, 0.18);
  border-radius: 5px;
  box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.7);
  font-family: var(--font-sans);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.5;
  letter-spacing: 0.02em;
  white-space: nowrap;
}

.notice-meta .notice-pinned-tag {
  margin-left: 8px;
}

.notice-keep-tag {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  color: var(--ink-soft);
  background: var(--surface-muted);
  border: 1px solid var(--line);
  border-radius: 5px;
  font-family: var(--font-sans);
  font-size: 11px;
  font-weight: 500;
  line-height: 1.5;
  letter-spacing: 0.02em;
  white-space: nowrap;
}

.notice-meta .notice-keep-tag {
  margin-left: 8px;
}

.workspace {
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow: hidden;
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

.workspace-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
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
  animation: reader-enter 160ms var(--ease) both;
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
  transition: transform var(--dur-fast) var(--ease);
}

.reader-source-link:hover svg {
  transform: translate(1.5px, -1.5px);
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

.reader-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
}

.reader-actions button {
  height: 31px;
  padding: 0 13px;
  border-radius: 999px;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease),
    transform var(--dur-fast) var(--ease);
}

.reader-actions button:hover:not(:disabled) {
  box-shadow: 0 4px 10px -8px rgba(30, 58, 95, 0.35);
  transform: translateY(-1px);
}

.reader-actions button:active:not(:disabled) {
  box-shadow: none;
  transform: translateY(0) scale(0.98);
}

.reader-actions button:disabled {
  cursor: wait;
  opacity: 0.6;
}

.reader-ask {
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.12);
}

.reader-ask:hover:not(:disabled) {
  color: #fff;
  background: var(--indigo);
  border-color: var(--indigo);
}

.reader-admin {
  color: var(--ink-soft);
  background: var(--surface);
  border: 1px solid var(--line);
}

.reader-admin:hover:not(:disabled) {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.16);
}

.reader-admin.is-danger {
  color: var(--cinnabar);
  border-color: rgba(184, 59, 42, 0.2);
}

.reader-admin.is-danger:hover:not(:disabled) {
  color: #fff;
  background: var(--cinnabar);
  border-color: var(--cinnabar);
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

.reader-empty-content {
  margin: 0;
  color: var(--ink-muted);
  font-size: 14px;
}

.reader-images {
  display: flex;
  flex-direction: column;
  gap: 12px;
  align-items: center;
}

.reader-image {
  display: inline-block;
  max-width: 100%;
  overflow: hidden;
  cursor: zoom-in;
  background: #f4f2ec;
  border: 1px solid var(--line);
  border-radius: 12px;
  transition:
    border-color var(--dur-fast) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.reader-image:hover {
  border-color: rgba(30, 58, 95, 0.28);
  box-shadow: 0 12px 28px -20px rgba(30, 58, 95, 0.45);
}

/* 保持原始宽高比，仅按最大宽高缩放；点击灯箱可查看 100% 原图。 */
.reader-image :deep(img) {
  display: block;
  width: auto;
  height: auto;
  max-width: 100%;
  max-height: min(560px, 70vh);
  object-fit: contain;
}

.reader-image :deep(.el-image__error) {
  width: auto;
  height: auto;
  background: transparent;
}

.reader-image-error {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 96px;
  padding: 0 20px;
  color: var(--ink-muted);
  font-size: 13px;
  text-decoration: none;
  cursor: pointer;
  transition: color var(--dur-fast) var(--ease);
}

.reader-image-error:hover {
  color: var(--indigo);
}

.reader-image-hint {
  margin: 9px 0 0;
  color: var(--ink-muted);
  font-size: 12px;
  text-align: center;
}

.attachment-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.attachment-chip {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  max-width: min(100%, 360px);
  padding: 5px 9px;
  color: var(--ink-soft);
  background: #fbfaf6;
  border: 1px solid rgba(16, 24, 40, 0.06);
  border-radius: 8px;
  font-size: 12px;
  transition:
    color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease);
}

.attachment-chip svg {
  flex: 0 0 auto;
  width: 11px;
  height: 11px;
  color: var(--ink-muted);
}

.attachment-name {
  min-width: 0;
  overflow: hidden;
  color: inherit;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.attachment-chip:hover {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.12);
}

@keyframes notice-row-in {
  from {
    opacity: 0;
    transform: translateY(5px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@keyframes reader-enter {
  from {
    opacity: 0;
    transform: translateY(4px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

@media (max-width: 960px) {
  .notice-page {
    height: auto;
    min-height: calc(100vh - var(--nav-height));
    min-height: calc(100dvh - var(--nav-height));
  }

  .notice-layout {
    display: block;
  }

  .notice-panel {
    max-height: 52vh;
  }

  .workspace {
    margin-top: 12px;
    scroll-margin-top: calc(var(--nav-height) + 12px);
  }

  .workspace-body {
    overflow-y: visible;
  }
}

@media (max-width: 760px) {
  .notice-page {
    padding: 10px 12px 24px;
  }

  .filter-bar {
    gap: 6px;
  }

  .toolbar-select {
    flex: 1 1 110px;
    order: 2;
    width: auto;
  }

  .reset-button {
    order: 2;
  }

  .toolbar-trailing {
    order: 3;
    width: 100%;
    justify-content: space-between;
  }

  .workspace-head {
    padding: 12px 16px;
  }

  .reader {
    padding: 20px 16px 28px;
  }

  .reader-head h2 {
    font-size: 18px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .notice-row,
  .reader {
    animation: none;
  }

  .notice-row.is-selected {
    transform: none;
  }

  .reader-actions button:hover:not(:disabled) {
    transform: none;
  }
}
</style>
