<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import { updateNoticeSyncSources } from '@/api/admin'
import type {
  HealthReportResponse,
  NoticeSyncChangeItem,
  NoticeSyncMode,
  NoticeSyncPortal,
  NoticeSyncRunItem,
  NoticeSyncStatusResponse,
  NoticeSyncTrigger,
} from '@/api/admin'
import ZufeSessionDialog from '@/components/admin/ZufeSessionDialog.vue'
import {
  SOURCE_PORTAL_LABELS,
  errorMessage,
  formatDate,
  formatDateTime,
  safeExternalUrl,
} from '@/utils/display'
import { runCountUp } from '@/utils/motion'

const props = defineProps<{
  report: HealthReportResponse | null
  loading: boolean
  error: string
  busy: 'rebuild' | 'sync' | null
  syncStatus: NoticeSyncStatusResponse | null
  syncStatusError: string
}>()

type KpiKey = 'pending' | 'repealed' | 'expired' | 'feedback' | 'notices' | 'users'

const emit = defineEmits<{
  refresh: []
  rebuild: []
  'sync-notices': [mode: NoticeSyncMode]
  'sync-status-refresh': []
  'kpi-click': [key: KpiKey]
}>()

const sessionDialogVisible = ref(false)
const runsOpen = ref(false)
const updatingSources = ref(false)
const localEnabledPortals = ref<NoticeSyncPortal[] | null>(null)
const displayValues = ref<number[]>([])
let cancelCountUp: (() => void) | undefined

const enabledPortals = computed<NoticeSyncPortal[]>(() => {
  if (localEnabledPortals.value !== null) {
    return localEnabledPortals.value
  }
  return props.syncStatus?.enabled_portals ?? []
})

const jwcEnabled = computed(() => enabledPortals.value.includes('jwc'))
const xsglEnabled = computed(() => enabledPortals.value.includes('xsgl'))
const hasEnabledPortals = computed(() => enabledPortals.value.length > 0)

const authCredentialState = computed<{
  label: string
  tone: 'saved' | 'expired' | 'missing'
  title: string
}>(() => {
  const status = props.syncStatus
  if (status?.auth_expired) {
    return {
      label: '已过期',
      tone: 'expired',
      title: status.auth_message || '教务处登录凭证已过期，点击重新登录',
    }
  }
  if (status?.auth_state_exists) {
    return { label: '已保存', tone: 'saved', title: '教务处登录凭证已保存，点击可重新登录' }
  }
  return { label: '未登录', tone: 'missing', title: '尚未保存教务处登录凭证，点击前往登录' }
})

watch(
  () => props.syncStatus?.enabled_portals,
  () => {
    localEnabledPortals.value = null
  },
)

const PORTAL_ORDER: NoticeSyncPortal[] = ['jwc', 'xsgl']

async function handlePortalToggle(
  portal: NoticeSyncPortal,
  value: string | number | boolean,
): Promise<void> {
  if (updatingSources.value) {
    return
  }
  const next = new Set(enabledPortals.value)
  if (Boolean(value)) {
    next.add(portal)
  } else {
    next.delete(portal)
  }
  const nextPortals = PORTAL_ORDER.filter((item) => next.has(item))
  updatingSources.value = true
  try {
    const status = await updateNoticeSyncSources({ enabled_portals: nextPortals })
    localEnabledPortals.value = status.enabled_portals ?? nextPortals
    ElMessage.success(status.message || '同步来源设置已更新')
    emit('sync-status-refresh')
  } catch (error) {
    ElMessage.error(errorMessage(error, '同步来源设置失败'))
  } finally {
    updatingSources.value = false
  }
}

function handleJwcToggle(value: string | number | boolean): Promise<void> {
  return handlePortalToggle('jwc', value)
}

function handleXsglToggle(value: string | number | boolean): Promise<void> {
  return handlePortalToggle('xsgl', value)
}

function toggleRuns(): void {
  runsOpen.value = !runsOpen.value
}

onBeforeUnmount(() => {
  cancelCountUp?.()
  cancelCountUp = undefined
})

const missingVectors = computed(() => {
  const report = props.report
  if (!report) {
    return 0
  }
  return report.missing_policy_embeddings + report.missing_notice_embeddings
})

const needsRebuild = computed(() => {
  const report = props.report
  return Boolean(report && (missingVectors.value > 0 || !report.bm25_synced))
})

const isSyncRunning = computed(
  () => props.busy === 'sync' || Boolean(props.syncStatus?.running),
)
const syncDisabled = computed(
  () =>
    Boolean(props.busy) ||
    Boolean(props.syncStatus?.running) ||
    !hasEnabledPortals.value,
)

function handleSyncCommand(command: string | number | object): void {
  if (command === 'full_semester') {
    emit('sync-notices', 'full_semester')
  }
}

function handleSessionUpdated(): void {
  emit('sync-status-refresh')
}

const TRIGGER_LABELS: Record<NoticeSyncTrigger, string> = {
  scheduled: '定时同步',
  startup: '系统启动自动同步',
  manual: '手动同步',
}

function triggerLabel(trigger: string | null): string {
  if (!trigger) {
    return '未标注'
  }
  return TRIGGER_LABELS[trigger as NoticeSyncTrigger] ?? trigger
}

function modeLabel(mode: string | null): string {
  if (mode === 'full_semester') {
    return '本学期全量更新'
  }
  if (mode === 'incremental') {
    return '增量更新'
  }
  return mode ?? '未标注'
}

function isToday(value: string | null): boolean {
  if (!value) {
    return false
  }
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) {
    return false
  }
  const now = new Date()
  return (
    parsed.getFullYear() === now.getFullYear() &&
    parsed.getMonth() === now.getMonth() &&
    parsed.getDate() === now.getDate()
  )
}

const scheduleHourLabel = computed(
  () => `${String(props.syncStatus?.sync_hour ?? 2).padStart(2, '0')}:00`,
)

const todaySchedule = computed<{
  label: string
  tone: 'success' | 'failed' | 'idle'
  title: string
}>(() => {
  if (!hasEnabledPortals.value) {
    return {
      label: '已暂停',
      tone: 'idle',
      title: '未启用任何通知同步来源，自动定时同步已暂停',
    }
  }
  const status = props.syncStatus
  if (!status || !isToday(status.last_scheduled_at)) {
    return { label: '今日未执行', tone: 'idle', title: '今日尚无定时同步记录' }
  }
  if (status.last_scheduled_status === 'success') {
    return {
      label: '已成功',
      tone: 'success',
      title: `上次定时执行：${formatDateTime(status.last_scheduled_at)}`,
    }
  }
  if (status.last_scheduled_status === 'failed') {
    return {
      label: '失败',
      tone: 'failed',
      title: status.last_scheduled_error ?? '定时同步失败',
    }
  }
  return { label: '今日未执行', tone: 'idle', title: '今日尚无定时同步记录' }
})

const recentRuns = computed(() =>
  (props.syncStatus?.recent_runs ?? []).slice(0, 10),
)

interface RunChange {
  kind: 'added' | 'updated'
  item: NoticeSyncChangeItem
}

const expandedRunKeys = ref<string[]>([])

function runKey(run: NoticeSyncRunItem, index: number): string {
  return `${run.ran_at}-${index}`
}

function runChanges(run: NoticeSyncRunItem): RunChange[] {
  return [
    ...(run.added_items ?? []).map((item) => ({ kind: 'added' as const, item })),
    ...(run.updated_items ?? []).map((item) => ({ kind: 'updated' as const, item })),
  ]
}

function hasRunChanges(run: NoticeSyncRunItem): boolean {
  return runChanges(run).length > 0
}

function isRunExpanded(key: string): boolean {
  return expandedRunKeys.value.includes(key)
}

function toggleRun(key: string): void {
  expandedRunKeys.value = isRunExpanded(key)
    ? expandedRunKeys.value.filter((item) => item !== key)
    : [...expandedRunKeys.value, key]
}

function isOutsideSemester(item: NoticeSyncChangeItem): boolean {
  if (item.notice_type !== 'notice') {
    return false
  }
  const semesterStart = props.syncStatus?.semester_start_date
  if (!semesterStart || !item.publish_date) {
    return false
  }
  return item.publish_date < semesterStart
}

function changeUrl(item: NoticeSyncChangeItem): string | null {
  return safeExternalUrl(item.source_url)
}

interface KpiItem {
  key: KpiKey
  label: string
  value: number | string
  warn?: boolean
  title?: string
}

function focusKpi(key: KpiKey): void {
  emit('kpi-click', key)
}

const metrics = computed<KpiItem[]>(() => {
  const report = props.report
  if (!report) {
    return []
  }
  return [
    {
      key: 'pending',
      label: '待核验政策',
      value: report.pending_review_documents,
      warn: report.pending_review_documents > 0,
    },
    {
      key: 'repealed',
      label: '已废止政策',
      value: report.repealed_documents,
    },
    {
      key: 'expired',
      label: '已过期通知',
      value: report.expired_notices,
      warn: report.expired_notices > 0,
    },
    {
      key: 'feedback',
      label: '待处理反馈',
      value: report.pending_feedbacks,
      warn: report.pending_feedbacks > 0,
    },
    {
      key: 'notices',
      label: '通知总数',
      value: report.total_notices,
    },
    {
      key: 'users',
      label: '注册用户',
      value: report.total_users,
      title: `共 ${report.total_users} 名，其中启用 ${report.active_users} 名`,
    },
  ]
})

// 概览数字在首次加载与点击「刷新状态」后按当前显示值平滑过渡到目标值。
watch(
  () => props.report,
  (report) => {
    cancelCountUp?.()
    cancelCountUp = undefined
    if (!report) {
      displayValues.value = []
      return
    }
    const targets = [
      report.pending_review_documents,
      report.repealed_documents,
      report.expired_notices,
      report.pending_feedbacks,
      report.total_notices,
      report.total_users,
    ]
    const from = targets.map((_, index) => displayValues.value[index] ?? 0)
    displayValues.value = [...from]
    cancelCountUp = runCountUp({
      from,
      to: targets,
      duration: 720,
      onUpdate: (values) => {
        displayValues.value = values
      },
    })
  },
  { immediate: true },
)
</script>

<template>
  <section class="health-board">
    <header class="health-head">
      <div class="health-title">
        <div class="health-title-row">
          <h2>运行概览</h2>
          <span v-if="report" class="health-stamp">
            {{ formatDateTime(report.generated_at) }}
          </span>
        </div>
      </div>

      <div class="kpi-actions">
        <el-tooltip
          content="仅重新拉取当前统计与同步状态，不修改数据"
          placement="top"
          :show-after="120"
        >
          <span class="action-wrap">
            <button
              type="button"
              class="ghost-button"
              :disabled="loading || Boolean(busy)"
              @click="emit('refresh')"
            >
              刷新状态
            </button>
          </span>
        </el-tooltip>
      </div>
    </header>

    <div v-if="loading && !report" class="kpi-grid" aria-hidden="true">
      <div v-for="index in 6" :key="index" class="kpi-card is-skeleton">
        <span class="skeleton-line short"></span>
        <span class="skeleton-line"></span>
      </div>
    </div>

    <div v-else-if="report" class="kpi-grid">
      <button
        v-for="(item, index) in metrics"
        :key="item.key"
        type="button"
        class="kpi-card"
        :class="{ 'is-warn': item.warn }"
        :title="item.title"
        :aria-label="`${item.label}：${item.value}，点击查看`"
        @click="focusKpi(item.key)"
      >
        <span class="kpi-label">{{ item.label }}</span>
        <strong class="kpi-value">{{ displayValues[index] ?? item.value }}</strong>
        <span class="kpi-go" aria-hidden="true">查看 →</span>
        <i class="kpi-dot" aria-hidden="true"></i>
      </button>
    </div>

    <div v-if="needsRebuild" class="index-alert">
      <span>搜索索引需要更新，部分最新内容可能暂时检索不到。</span>
      <button
        type="button"
        class="index-alert-button"
        :disabled="Boolean(busy)"
        @click="emit('rebuild')"
      >
        {{ busy === 'rebuild' ? '修复中…' : '修复搜索索引' }}
      </button>
    </div>

    <section
      v-if="syncStatus"
      class="sync-strip"
      :class="{
        'is-warning': syncStatus.auth_expired || Boolean(syncStatus.last_error),
        'is-syncing': isSyncRunning,
      }"
    >
      <div class="sync-topbar">
        <div class="sync-sources">
          <span class="sync-sources-label">同步来源</span>
          <template v-if="hasEnabledPortals">
            <template v-for="(portal, index) in enabledPortals" :key="portal">
              <i v-if="index" class="sync-source-dot" aria-hidden="true">·</i>
              <span class="sync-source-tag">{{ SOURCE_PORTAL_LABELS[portal] }}</span>
            </template>
          </template>
          <span v-else class="sync-source-tag is-paused">已暂停</span>
          <el-popover
            placement="bottom-start"
            :width="264"
            trigger="click"
            popper-class="sync-sources-popover"
          >
            <template #reference>
              <button type="button" class="source-settings-trigger">同步源设置</button>
            </template>
            <div class="source-settings">
              <div class="source-setting-row">
                <div class="source-setting-copy">
                  <strong>教务处</strong>
                  <span>通知公告、校内通知与校历</span>
                </div>
                <el-switch
                  :model-value="jwcEnabled"
                  :loading="updatingSources"
                  :disabled="updatingSources"
                  aria-label="启用教务处同步"
                  @change="handleJwcToggle"
                />
              </div>
              <div class="source-setting-row is-divided">
                <div class="source-setting-copy">
                  <strong>学生处</strong>
                  <span>学生资助、评奖评优与公示公告</span>
                </div>
                <el-switch
                  :model-value="xsglEnabled"
                  :loading="updatingSources"
                  :disabled="updatingSources"
                  aria-label="启用学生处同步"
                  @change="handleXsglToggle"
                />
              </div>
            </div>
          </el-popover>
        </div>
        <button
          type="button"
          class="sync-auth-chip"
          :class="`is-${authCredentialState.tone}`"
          :title="authCredentialState.title"
          @click="sessionDialogVisible = true"
        >
          <span class="sync-auth-label">教务处凭证</span>
          <span class="sync-auth-state">{{ authCredentialState.label }}</span>
        </button>
      </div>
      <div class="sync-strip-head">
        <div class="sync-row">
          <span class="sync-item sync-schedule">
            <span>今日定时 {{ scheduleHourLabel }}</span>
            <strong
              class="sync-badge"
              :class="`is-${todaySchedule.tone}`"
              :title="todaySchedule.title"
            >
              {{ todaySchedule.label }}
            </strong>
          </span>
          <span class="sync-item">
            <span>上次同步</span>
            <strong>
              {{ formatDateTime(syncStatus.last_sync_at) }}
              <em v-if="syncStatus.last_trigger">· {{ triggerLabel(syncStatus.last_trigger) }}</em>
            </strong>
          </span>
          <span class="sync-item">
            <span>下次定时</span>
            <strong>{{
              syncStatus.next_scheduled_at
                ? formatDateTime(syncStatus.next_scheduled_at)
                : '—'
            }}</strong>
          </span>
          <span class="sync-item">
            <span>成功日期</span>
            <strong>{{ formatDate(syncStatus.last_success_date) }}</strong>
          </span>
          <span class="sync-item">
            <span>新增 / 更新</span>
            <strong>{{ syncStatus.added_count }} / {{ syncStatus.updated_count }}</strong>
          </span>
          <span class="sync-item">
            <span>同步模式</span>
            <strong>{{ modeLabel(syncStatus.last_mode) }}</strong>
          </span>
        </div>

        <div class="sync-actions">
          <el-dropdown
            split-button
            size="small"
            type="primary"
            trigger="click"
            placement="bottom-end"
            :disabled="syncDisabled"
            @click="emit('sync-notices', 'incremental')"
            @command="handleSyncCommand"
          >
            <span class="sync-button-label">
              <i v-if="isSyncRunning" class="sync-live-dot" aria-hidden="true"></i>
              {{ isSyncRunning ? '同步进行中…' : '同步最新通知' }}
            </span>
            <template #dropdown>
              <el-dropdown-menu>
                <el-dropdown-item command="full_semester" :disabled="syncDisabled">
                  本学期全量同步（耗时较长）
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </div>

      <p v-if="syncStatus.auth_expired" class="sync-alert">
        <span>教务处校内通知需要重新登录校园账号，公开栏目同步不受影响。</span>
        <button
          type="button"
          class="sync-alert-button"
          @click="sessionDialogVisible = true"
        >
          去登录教务处
        </button>
      </p>
      <p v-if="syncStatus.last_error" class="sync-error">
        上次同步未能完成，请稍后重试或确认教务处账号登录状态。
      </p>
      <p v-if="!syncStatus.sync_enabled" class="sync-hint">
        自动定时同步当前未开启，仍可手动同步。
      </p>

      <div
        v-if="recentRuns.length"
        class="sync-runs"
        :class="{ 'is-open': runsOpen }"
      >
        <button
          type="button"
          class="sync-runs-toggle"
          :aria-expanded="runsOpen"
          aria-controls="sync-runs-list"
          @click="toggleRuns"
        >
          <span>最近同步记录</span>
          <span class="sync-runs-count">{{ recentRuns.length }} 条</span>
          <span class="sync-runs-chevron" aria-hidden="true"></span>
        </button>
        <div
          id="sync-runs-list"
          class="sync-runs-collapse"
          :class="{ 'is-open': runsOpen }"
          :aria-hidden="!runsOpen"
          :inert="!runsOpen"
        >
          <div class="sync-runs-inner">
            <ul class="run-list">
              <li
                v-for="(run, index) in recentRuns"
                :key="`${run.ran_at}-${index}`"
                class="run-row"
                :class="{ 'is-failed': run.status === 'failed' }"
              >
                <span class="run-time">{{ formatDateTime(run.ran_at) }}</span>
                <span class="run-trigger">{{ triggerLabel(run.trigger) }}</span>
                <span class="run-mode">{{ modeLabel(run.mode) }}</span>
                <span class="run-counts">
                  新增 {{ run.added_count }} / 更新 {{ run.updated_count }}
                  <template v-if="run.image_updated_count">
                    · 图片 {{ run.image_updated_count }}
                  </template>
                </span>
                <span class="run-elapsed">{{ run.elapsed_seconds.toFixed(1) }}s</span>
                <span class="run-status" :class="`is-${run.status}`">
                  {{ run.status === 'success' ? '成功' : '失败' }}
                </span>
                <button
                  v-if="hasRunChanges(run)"
                  type="button"
                  class="run-toggle"
                  :aria-expanded="isRunExpanded(runKey(run, index))"
                  @click="toggleRun(runKey(run, index))"
                >
                  {{ isRunExpanded(runKey(run, index)) ? '收起明细' : '明细' }}
                </button>
                <span v-if="run.error" class="run-error">
                  本次同步未完成，请稍后重试。
                </span>
                <div
                  v-if="hasRunChanges(run) && isRunExpanded(runKey(run, index))"
                  class="run-changes"
                >
                  <article
                    v-for="change in runChanges(run)"
                    :key="`${change.kind}-${change.item.id}`"
                    class="change-row"
                  >
                    <span class="change-badge" :class="`is-${change.kind}`">
                      {{ change.kind === 'added' ? '新增' : '更新' }}
                    </span>
                    <span class="change-source">
                      {{ SOURCE_PORTAL_LABELS[change.item.source_portal] ?? change.item.source_portal }}
                    </span>
                    <span class="change-date">{{ formatDate(change.item.publish_date) }}</span>
                    <span v-if="change.item.is_expired" class="change-flag is-expired">已过期</span>
                    <span
                      v-else-if="isOutsideSemester(change.item)"
                      class="change-flag is-outside"
                    >
                      非本学期
                    </span>
                    <a
                      v-if="changeUrl(change.item)"
                      class="change-title"
                      :href="changeUrl(change.item) ?? undefined"
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      {{ change.item.title }}
                    </a>
                    <span v-else class="change-title">{{ change.item.title }}</span>
                  </article>
                </div>
              </li>
            </ul>
          </div>
        </div>
      </div>
    </section>

    <p v-if="syncStatusError" class="health-error">{{ syncStatusError }}</p>
    <p v-if="error" class="health-error">{{ error }}</p>
  </section>

  <ZufeSessionDialog
    v-model="sessionDialogVisible"
    @updated="handleSessionUpdated"
  />
</template>

<style scoped>
.health-board {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.health-head {
  display: flex;
  flex-wrap: wrap;
  gap: 14px 20px;
  align-items: flex-end;
  justify-content: space-between;
  padding: 2px 2px 0;
}

.health-title {
  min-width: 0;
}

.health-title-row {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: baseline;
}

.health-title-row h2 {
  margin: 0;
  color: var(--ink);
  font-family: var(--font-serif);
  font-size: 23px;
  font-weight: 600;
  line-height: 1.35;
  letter-spacing: 0.01em;
}

.health-stamp {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.kpi-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}

.action-wrap {
  display: inline-flex;
}

.ghost-button,
.action-button {
  height: 32px;
  padding: 0 12px;
  color: var(--ink-soft);
  background: linear-gradient(180deg, #fff, #fbfaf6);
  border: 1px solid var(--line);
  border-radius: 9px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
  font-size: 13px;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    box-shadow var(--dur-fast) var(--ease);
}

.ghost-button:hover:not(:disabled),
.action-button:hover:not(:disabled) {
  color: var(--indigo);
  border-color: rgba(30, 58, 95, 0.22);
  background: var(--indigo-faint);
  box-shadow: 0 4px 10px -9px rgba(30, 58, 95, 0.35);
}

.ghost-button:disabled,
.action-button:disabled {
  cursor: wait;
  opacity: 0.55;
}

.action-button.is-primary {
  color: #fff;
  background: linear-gradient(180deg, #294b75, var(--indigo) 58%, #19324f);
  border-color: transparent;
  box-shadow:
    inset 0 1px 0 rgba(255, 255, 255, 0.14),
    0 6px 14px -9px rgba(30, 58, 95, 0.5);
}

.action-button.is-primary:hover:not(:disabled) {
  color: #fff;
  background: linear-gradient(180deg, #31577f, #25476d 58%, var(--indigo-deep));
  border-color: transparent;
}

.action-button.is-attention {
  color: #8a4b0f;
  background: linear-gradient(180deg, #fffaf1, var(--amber-faint));
  border-color: rgba(180, 83, 9, 0.24);
  box-shadow: 0 0 0 3px rgba(180, 83, 9, 0.06);
}

.action-button.is-attention:hover:not(:disabled) {
  color: #6f3c0b;
  background: #fcedd4;
  border-color: rgba(180, 83, 9, 0.34);
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.kpi-card {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  min-height: 92px;
  padding: 14px 16px 13px;
  overflow: hidden;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  background: linear-gradient(180deg, #fff, #fdfcf9);
  border: 1px solid var(--line);
  border-radius: 13px;
  box-shadow:
    0 1px 2px rgba(15, 23, 42, 0.03),
    0 10px 24px -24px rgba(30, 58, 95, 0.35);
  appearance: none;
  transition:
    border-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease),
    transform var(--dur) var(--ease);
}

.kpi-card:hover {
  border-color: rgba(30, 58, 95, 0.22);
  box-shadow:
    0 1px 2px rgba(15, 23, 42, 0.03),
    0 12px 26px -20px rgba(30, 58, 95, 0.48);
  transform: translateY(-2px);
}

.kpi-card:focus-visible {
  outline: 2px solid rgba(30, 58, 95, 0.32);
  outline-offset: 2px;
}

.kpi-go {
  position: absolute;
  right: 14px;
  bottom: 11px;
  color: var(--ink-faint);
  font-size: 11.5px;
  opacity: 0.5;
  transform: translateX(0);
  transition:
    color var(--dur-fast) var(--ease),
    opacity var(--dur-fast) var(--ease),
    transform var(--dur) var(--ease);
}

.kpi-card:hover .kpi-go,
.kpi-card:focus-visible .kpi-go {
  color: var(--indigo);
  opacity: 1;
  transform: translateX(3px);
}

.kpi-card.is-warn:hover .kpi-go {
  color: #8a4b0f;
}

.kpi-card.is-warn {
  background: linear-gradient(180deg, #fff, #fdf8ef);
  border-color: rgba(180, 83, 9, 0.12);
}

.kpi-label {
  color: var(--ink-faint);
  font-size: 13px;
  font-weight: 500;
  letter-spacing: 0.02em;
}

.kpi-value {
  color: var(--ink);
  font-family: var(--font-mono);
  font-size: 27px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  letter-spacing: -0.02em;
  line-height: 1.15;
}

.kpi-value.is-text {
  font-family: var(--font-serif);
  font-size: 17px;
  font-weight: 600;
  letter-spacing: 0.02em;
  line-height: 1.6;
}

.kpi-card.is-warn .kpi-value {
  color: #8a4b0f;
}

.kpi-dot {
  position: absolute;
  top: 15px;
  right: 15px;
  width: 7px;
  height: 7px;
  background: var(--success);
  border-radius: 50%;
  box-shadow: 0 0 0 3px rgba(47, 125, 91, 0.08);
}

.kpi-card.is-warn .kpi-dot {
  background: var(--amber);
  box-shadow: 0 0 0 3px rgba(180, 83, 9, 0.09);
}

.kpi-card.is-skeleton {
  gap: 12px;
  justify-content: center;
  cursor: default;
}

.kpi-card.is-skeleton .short {
  width: 32%;
  height: 8px;
}

.kpi-card.is-skeleton .skeleton-line:last-child {
  width: 52%;
  height: 20px;
}

.sync-strip {
  display: flex;
  flex-direction: column;
  gap: 9px;
  padding: 13px 16px;
  background: linear-gradient(180deg, #fff, #fdfcf8);
  border: 1px solid var(--line);
  border-radius: 12px;
  transition:
    border-color var(--dur) var(--ease),
    box-shadow var(--dur) var(--ease);
}

.sync-strip.is-warning {
  background: linear-gradient(180deg, #fff, #fdf8ef);
  border-color: rgba(180, 83, 9, 0.16);
}

.sync-strip.is-syncing {
  border-color: rgba(30, 58, 95, 0.24);
  box-shadow: 0 0 0 3px rgba(30, 58, 95, 0.055);
}

.sync-strip.is-syncing .sync-actions :deep(.el-button) {
  animation: sync-button-pulse 1.8s ease-in-out infinite;
}

.sync-button-label {
  display: inline-flex;
  gap: 6px;
  align-items: center;
}

.sync-live-dot {
  width: 6px;
  height: 6px;
  background: #fff;
  border-radius: 50%;
  animation: sync-dot-pulse 1.4s ease-out infinite;
}

.sync-topbar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 14px;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 9px;
  border-bottom: 1px dashed var(--line);
}

.sync-sources {
  display: flex;
  flex-wrap: wrap;
  gap: 5px 7px;
  align-items: center;
  min-width: 0;
}

.sync-sources-label {
  color: var(--ink-faint);
  font-size: 12px;
  letter-spacing: 0.03em;
}

.sync-source-tag {
  padding: 1px 8px;
  color: var(--indigo);
  background: var(--indigo-faint);
  border: 1px solid rgba(30, 58, 95, 0.1);
  border-radius: 999px;
  font-size: 12px;
  line-height: 1.7;
}

.sync-source-tag.is-paused {
  color: var(--ink-faint);
  background: var(--surface-muted);
  border-color: var(--line);
}

.sync-source-dot {
  color: var(--ink-faint);
  font-style: normal;
  font-size: 12px;
  line-height: 1;
}

.source-settings-trigger {
  padding: 1px 2px;
  margin-left: 2px;
  color: var(--ink-muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-bottom: 1px dashed rgba(30, 58, 95, 0.28);
  transition:
    color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.source-settings-trigger:hover {
  color: var(--indigo);
  border-color: var(--indigo);
}

.source-settings-trigger:focus-visible {
  border-radius: 4px;
  outline: 2px solid rgba(30, 58, 95, 0.32);
  outline-offset: 2px;
}

.source-settings {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.source-setting-row {
  display: flex;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
}

.source-setting-row.is-divided {
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}

.source-setting-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.source-setting-copy strong {
  color: var(--ink-soft);
  font-size: 13px;
  font-weight: 600;
}

.source-setting-copy span {
  color: var(--ink-muted);
  font-size: 12px;
  line-height: 1.5;
}

.sync-auth-chip {
  display: inline-flex;
  flex: 0 0 auto;
  gap: 6px;
  align-items: center;
  padding: 3px 10px;
  color: var(--ink-muted);
  font: inherit;
  font-size: 12px;
  line-height: 1.6;
  cursor: pointer;
  background: rgba(255, 255, 255, 0.7);
  border: 1px solid var(--line);
  border-radius: 999px;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.sync-auth-chip:hover {
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.22);
}

.sync-auth-chip:focus-visible {
  outline: 2px solid rgba(30, 58, 95, 0.32);
  outline-offset: 2px;
}

.sync-auth-label {
  color: var(--ink-faint);
}

.sync-auth-state {
  font-weight: 600;
}

.sync-auth-chip.is-saved {
  color: var(--success);
  background: rgba(47, 125, 91, 0.07);
  border-color: rgba(47, 125, 91, 0.16);
}

.sync-auth-chip.is-saved .sync-auth-label {
  color: var(--success);
  opacity: 0.8;
}

.sync-auth-chip.is-expired {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border-color: rgba(184, 59, 42, 0.16);
}

.sync-auth-chip.is-expired .sync-auth-label {
  color: var(--cinnabar);
  opacity: 0.8;
}

.sync-auth-chip.is-missing .sync-auth-state {
  color: var(--ink-soft);
}

.index-alert {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 14px;
  align-items: center;
  justify-content: space-between;
  padding: 10px 14px;
  margin: 0;
  color: #8a4b0f;
  background: var(--amber-faint);
  border: 1px solid rgba(180, 83, 9, 0.16);
  border-radius: 10px;
  font-size: 13px;
  line-height: 1.6;
}

.index-alert-button {
  flex: 0 0 auto;
  padding: 4px 11px;
  color: #6f3c0b;
  background: rgba(255, 255, 255, 0.72);
  border: 1px solid rgba(180, 83, 9, 0.24);
  border-radius: 8px;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.index-alert-button:hover:not(:disabled) {
  color: #fff;
  background: var(--amber);
  border-color: var(--amber);
}

.index-alert-button:disabled {
  cursor: wait;
  opacity: 0.6;
}

.sync-strip-head {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 16px;
  align-items: flex-start;
  justify-content: space-between;
}

.sync-row {
  display: flex;
  flex: 1 1 520px;
  flex-wrap: wrap;
  gap: 8px 28px;
  align-items: center;
}

.sync-actions {
  flex: 0 0 auto;
  margin-left: auto;
}

.sync-actions :deep(.el-button) {
  height: 30px;
  padding: 0 12px;
  font-size: 12.5px;
}

.sync-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  color: var(--ink-faint);
  font-size: 11.5px;
  letter-spacing: 0.02em;
}

.sync-item strong {
  color: var(--ink-soft);
  font-family: var(--font-mono);
  font-size: 12.5px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

.sync-item strong em {
  color: var(--ink-faint);
  font-style: normal;
}

.sync-badge {
  align-self: flex-start;
  padding: 1px 8px;
  border: 1px solid transparent;
  border-radius: 999px;
  font-family: inherit;
  font-size: 11.5px;
  letter-spacing: 0.02em;
}

.sync-badge.is-success {
  color: var(--success);
  background: rgba(47, 125, 91, 0.08);
  border-color: rgba(47, 125, 91, 0.16);
}

.sync-badge.is-failed {
  color: var(--cinnabar);
  background: rgba(184, 59, 42, 0.06);
  border-color: rgba(184, 59, 42, 0.16);
}

.sync-badge.is-idle {
  color: var(--ink-faint);
  background: var(--surface-muted);
  border-color: var(--line);
}

.sync-runs {
  padding-top: 8px;
  border-top: 1px dashed var(--line);
}

.sync-runs-toggle {
  display: flex;
  gap: 7px;
  align-items: center;
  width: fit-content;
  padding: 0;
  color: var(--ink-muted);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  background: transparent;
  border: 0;
  user-select: none;
}

.sync-runs-toggle:hover {
  color: var(--ink-soft);
}

.sync-runs-chevron {
  width: 0;
  height: 0;
  border-top: 4px solid transparent;
  border-bottom: 4px solid transparent;
  border-left: 5px solid var(--ink-faint);
  transition: transform var(--dur) var(--ease);
}

.sync-runs.is-open .sync-runs-chevron {
  transform: rotate(90deg);
}

.sync-runs-collapse {
  display: grid;
  grid-template-rows: 0fr;
  transition: grid-template-rows var(--dur-slow) var(--ease);
}

.sync-runs-collapse.is-open {
  grid-template-rows: 1fr;
}

.sync-runs-inner {
  min-height: 0;
  overflow: hidden;
}

.sync-runs-count {
  color: var(--ink-faint);
  font-family: var(--font-sans);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
}

.run-list {
  display: flex;
  flex-direction: column;
  padding: 0;
  margin: 6px 0 0;
  list-style: none;
}

.run-row {
  display: grid;
  grid-template-columns: 124px 112px 96px minmax(128px, 1fr) 56px 48px 56px;
  gap: 4px 12px;
  align-items: center;
  padding: 6px 8px;
  border-top: 1px solid var(--line);
  color: var(--ink-faint);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.run-time,
.run-elapsed {
  color: var(--ink-soft);
  font-family: var(--font-mono);
  font-size: 11.5px;
}

.run-counts {
  color: var(--ink-soft);
  font-family: var(--font-sans);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
}

.run-elapsed {
  text-align: right;
}

.run-mode,
.run-trigger {
  color: var(--ink-faint);
}

.run-status {
  justify-self: center;
  padding: 0 6px;
  border-radius: 999px;
  font-size: 11px;
  text-align: center;
}

.run-status.is-success {
  color: var(--success);
  background: rgba(47, 125, 91, 0.08);
}

.run-status.is-failed {
  color: var(--cinnabar);
  background: rgba(184, 59, 42, 0.07);
}

.run-error {
  grid-column: 1 / -1;
  flex-basis: 100%;
  min-width: 0;
  overflow: hidden;
  color: var(--cinnabar);
  font-size: 11.5px;
  line-height: 1.6;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.run-toggle {
  justify-self: end;
  padding: 0;
  color: var(--indigo);
  white-space: nowrap;
  background: transparent;
  border: 0;
  font-family: inherit;
  font-size: 11.5px;
  text-decoration: underline;
  text-underline-offset: 2px;
  cursor: pointer;
  opacity: 0.9;
}

.run-toggle:hover {
  color: var(--indigo-deep);
  opacity: 1;
}

.run-changes {
  display: flex;
  grid-column: 1 / -1;
  flex-basis: 100%;
  flex-direction: column;
  gap: 0;
  padding: 2px 0 4px 10px;
  margin-top: 4px;
  border-left: 2px solid rgba(30, 58, 95, 0.14);
}

.change-row {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 10px;
  align-items: baseline;
  padding: 5px 0;
  border-top: 1px dashed var(--line);
}

.change-row:first-child {
  border-top: 0;
}

.change-badge {
  padding: 0 7px;
  border-radius: 999px;
  font-size: 10.5px;
  line-height: 1.8;
}

.change-badge.is-added {
  color: var(--moss);
  background: var(--success-faint);
}

.change-badge.is-updated {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.change-source,
.change-date {
  color: var(--ink-muted);
  font-family: var(--font-mono);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.change-flag {
  padding: 0 6px;
  border-radius: 999px;
  font-size: 10.5px;
  line-height: 1.7;
}

.change-flag.is-expired {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
}

.change-flag.is-outside {
  color: #8a4b0f;
  background: var(--amber-faint);
}

.change-title {
  flex: 1 1 220px;
  min-width: 0;
  overflow: hidden;
  color: var(--ink-soft);
  font-size: 11.5px;
  line-height: 1.6;
  text-overflow: ellipsis;
  white-space: nowrap;
}

a.change-title:hover {
  color: var(--indigo);
  text-decoration: underline;
  text-underline-offset: 2px;
}

.sync-alert,
.sync-hint,
.sync-error {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.65;
}

.sync-alert {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  align-items: center;
  justify-content: space-between;
  padding: 8px 10px;
  color: #8a4b0f;
  background: var(--amber-faint);
  border: 1px solid rgba(180, 83, 9, 0.12);
  border-radius: 8px;
}

.sync-alert-button {
  padding: 3px 10px;
  color: #6f3c0b;
  background: rgba(255, 255, 255, 0.66);
  border: 1px solid rgba(180, 83, 9, 0.2);
  border-radius: 7px;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition:
    color var(--dur-fast) var(--ease),
    background-color var(--dur-fast) var(--ease),
    border-color var(--dur-fast) var(--ease);
}

.sync-alert-button:hover {
  color: #fff;
  background: var(--amber);
  border-color: var(--amber);
}

.sync-hint {
  color: var(--ink-muted);
}

.sync-error {
  color: var(--cinnabar);
}

.health-error {
  padding: 14px 16px;
  margin: 0;
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
  border: 1px solid rgba(178, 58, 43, 0.1);
  border-radius: 12px;
  font-size: 13px;
}

.health-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  align-items: center;
  padding-top: 10px;
  color: var(--ink-muted);
  border-top: 1px solid var(--line);
  font-size: 12px;
}

.health-foot-label {
  color: var(--ink-faint);
  font-family: var(--font-mono);
  font-size: 12px;
  letter-spacing: 0.04em;
}

@keyframes sync-button-pulse {
  0%,
  100% {
    box-shadow:
      inset 0 1px 0 rgba(255, 255, 255, 0.14),
      0 0 0 0 rgba(30, 58, 95, 0.22);
  }
  50% {
    box-shadow:
      inset 0 1px 0 rgba(255, 255, 255, 0.16),
      0 0 0 6px rgba(30, 58, 95, 0);
  }
}

@keyframes sync-dot-pulse {
  0% {
    opacity: 0.55;
    box-shadow: 0 0 0 0 rgba(255, 255, 255, 0.55);
  }
  70% {
    opacity: 1;
    box-shadow: 0 0 0 5px rgba(255, 255, 255, 0);
  }
  100% {
    opacity: 0.55;
    box-shadow: 0 0 0 0 rgba(255, 255, 255, 0);
  }
}

@media (max-width: 900px) {
  .kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 760px) {
  .health-head {
    align-items: flex-start;
  }

  .kpi-actions {
    width: 100%;
  }

  .run-row {
    display: flex;
    flex-wrap: wrap;
    gap: 2px 14px;
    align-items: baseline;
  }

  .kpi-card {
    min-height: 84px;
    padding: 12px 13px;
  }

  .kpi-value {
    font-size: 24px;
  }

  .kpi-value.is-text {
    font-size: 15.5px;
  }
}

@media (max-width: 420px) {
  .kpi-value {
    font-size: 22px;
  }

  .kpi-value.is-text {
    font-size: 14.5px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .sync-strip.is-syncing .sync-actions :deep(.el-button),
  .sync-live-dot {
    animation: none;
  }

  .sync-runs-collapse,
  .sync-runs-chevron {
    transition: none !important;
  }

  .kpi-card:hover {
    transform: none;
  }

  .kpi-card:hover .kpi-go {
    transform: none;
  }
}
</style>
