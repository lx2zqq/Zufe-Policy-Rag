<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { fetchHealth } from '@/api/health'
import type { ComponentHealth, HealthResponse } from '@/api/types'
import { useAuthStore } from '@/stores/auth'

interface HealthItem {
  label: string
  mark: string
  component: ComponentHealth | null
}

const auth = useAuthStore()
const health = ref<HealthResponse | null>(null)
const loading = ref(true)
const loadError = ref('')

const healthItems = computed<HealthItem[]>(() => [
  { label: 'PostgreSQL', mark: '库', component: health.value?.database ?? null },
  { label: 'pgvector 扩展', mark: '向', component: health.value?.pgvector ?? null },
  { label: 'BM25 内存索引', mark: '索', component: health.value?.bm25 ?? null },
])

const updatedAt = computed(() => {
  if (!health.value) {
    return '尚未检测'
  }
  return new Date(health.value.timestamp).toLocaleString('zh-CN', { hour12: false })
})

const operations = [
  { mark: '文', title: '政策文档入库', detail: '上传、解析与条款切分', phase: 'Phase 2' },
  { mark: '索', title: '索引重建', detail: '向量与 BM25 同步刷新', phase: 'Phase 3' },
  { mark: '通', title: '通知快照刷新', detail: '白名单栏目采集与校历更新', phase: 'Phase 2' },
  { mark: '馈', title: '学生反馈审核', detail: '问题标签与核验状态处理', phase: 'Phase 4' },
]

function statusLabel(component: ComponentHealth | null): string {
  if (!component) {
    return '待检测'
  }
  const labels: Record<ComponentHealth['status'], string> = {
    ok: '正常',
    error: '异常',
    not_initialized: '未初始化',
  }
  return labels[component.status]
}

function statusClass(component: ComponentHealth | null): string {
  if (!component) {
    return 'is-pending'
  }
  return `is-${component.status}`
}

async function loadHealth(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    health.value = await fetchHealth()
  } catch (error) {
    health.value = null
    loadError.value = error instanceof Error ? error.message : '健康状态读取失败'
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void loadHealth()
})
</script>

<template>
  <section class="page admin-page">
    <header class="page-head">
      <div>
        <span class="folio">05 / 管理后台</span>
        <h1>知识库治理，有据可查。</h1>
        <p class="page-subtitle">掌握数据库、向量与索引状态，管理公开政策与通知快照。</p>
      </div>
      <span class="phase-chip">Phase 1 · 健康检查</span>
    </header>

    <div class="admin-grid">
      <section class="health-panel surface">
        <div class="panel-heading">
          <div>
            <h2>系统健康</h2>
            <span class="panel-kicker">实时探测</span>
          </div>
          <button class="refresh-button" type="button" :disabled="loading" @click="loadHealth">
            {{ loading ? '检测中' : '重新检测' }}
          </button>
        </div>

        <div class="health-list">
          <div
            v-for="item in healthItems"
            :key="item.label"
            class="health-row"
            :class="statusClass(item.component)"
          >
            <span class="component-mark">{{ item.mark }}</span>
            <div class="component-copy">
              <strong>{{ item.label }}</strong>
              <p>{{ item.component?.detail ?? '等待后端健康检查返回' }}</p>
            </div>
            <span class="health-status">
              <i aria-hidden="true"></i>
              {{ statusLabel(item.component) }}
            </span>
          </div>
        </div>

        <div class="health-foot">
          <span>{{ loadError || (health ? `最近检测：${updatedAt}` : '正在读取服务状态') }}</span>
          <span v-if="health" class="status-tag" :class="{ 'is-active': health.status === 'ok' }">
            {{ health.status === 'ok' ? '服务可用' : '服务降级' }}
          </span>
        </div>
      </section>

      <aside class="admin-identity">
        <div class="identity-seal" aria-hidden="true">管</div>
        <div class="identity-copy">
          <span>当前管理员</span>
          <strong>{{ auth.user?.username ?? '管理员' }}</strong>
          <small>角色 · 管理员</small>
        </div>
        <p class="identity-note">
          仅管理公开制度与通知数据。系统不进行个人资格判定，也不替代学校有关部门的正式解释。
        </p>
      </aside>
    </div>

    <section class="operations">
      <div class="operations-head">
        <div>
          <h2>管理动作</h2>
          <p>对应能力将在后续阶段逐项接入。</p>
        </div>
        <span class="operations-rule" aria-hidden="true"></span>
      </div>

      <div class="operation-grid">
        <article v-for="operation in operations" :key="operation.title" class="operation-card surface">
          <div class="operation-top">
            <span class="operation-mark">{{ operation.mark }}</span>
            <span class="operation-phase">{{ operation.phase }}</span>
          </div>
          <h3>{{ operation.title }}</h3>
          <p>{{ operation.detail }}</p>
          <span class="operation-lock">暂未开放</span>
        </article>
      </div>
    </section>

    <p class="admin-footnote">
      完整知识库健康报告（待核验文档、错链、过期通知与无向量片段统计）将在 Phase 4 接入。
    </p>
  </section>
</template>

<style scoped>
.admin-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.55fr) minmax(260px, 0.65fr);
  gap: 16px;
  align-items: stretch;
  margin-bottom: 28px;
}

.health-panel {
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.panel-heading > div {
  display: flex;
  align-items: baseline;
  gap: 12px;
}

.refresh-button {
  padding: 6px 12px;
  color: var(--ink-soft);
  background: transparent;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.06em;
  cursor: pointer;
  transition:
    color 0.2s ease,
    border-color 0.2s ease;
}

.refresh-button:hover:not(:disabled) {
  color: var(--cinnabar);
  border-color: var(--cinnabar);
}

.refresh-button:disabled {
  opacity: 0.45;
  cursor: wait;
}

.health-list {
  display: flex;
  flex-direction: column;
  flex: 1;
  padding: 6px 20px;
}

.health-row {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 17px 0;
  border-bottom: 1px solid var(--line);
}

.health-row:last-child {
  border-bottom: 0;
}

.component-mark {
  display: grid;
  flex: 0 0 auto;
  width: 33px;
  height: 33px;
  color: var(--ink-soft);
  background: rgba(25, 36, 31, 0.04);
  border: 1px solid var(--line);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 12px;
  place-items: center;
}

.component-copy {
  flex: 1;
  min-width: 0;
}

.component-copy strong {
  display: block;
  font-size: 12px;
  font-weight: 600;
}

.component-copy p {
  margin: 2px 0 0;
  overflow: hidden;
  color: var(--ink-faint);
  font-size: 10px;
  line-height: 1.6;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.health-status {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 6px;
  color: var(--ink-faint);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.06em;
}

.health-status i {
  width: 6px;
  height: 6px;
  background: currentColor;
  border-radius: 50%;
}

.health-row.is-ok .health-status {
  color: var(--moss);
}

.health-row.is-ok .component-mark {
  color: var(--moss);
  background: rgba(81, 107, 89, 0.07);
  border-color: rgba(81, 107, 89, 0.22);
}

.health-row.is-error .health-status {
  color: var(--cinnabar);
}

.health-row.is-error .component-mark {
  color: var(--cinnabar);
  background: rgba(159, 49, 40, 0.06);
  border-color: rgba(159, 49, 40, 0.24);
}

.health-row.is-not_initialized .health-status {
  color: #9b631f;
}

.health-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 20px;
  color: var(--ink-faint);
  background: rgba(25, 36, 31, 0.025);
  border-top: 1px solid var(--line);
  font-size: 9px;
}

.admin-identity {
  position: relative;
  display: flex;
  flex-direction: column;
  padding: 24px;
  overflow: hidden;
  color: #eee6d7;
  background:
    radial-gradient(circle at 82% 12%, rgba(201, 101, 85, 0.22), transparent 36%),
    #1b2721;
  border-radius: var(--radius);
  box-shadow: var(--shadow-soft);
}

.identity-seal {
  display: grid;
  width: 50px;
  height: 50px;
  margin-bottom: 32px;
  color: #fff6e7;
  border: 1px solid rgba(238, 230, 215, 0.35);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 21px;
  place-items: center;
}

.identity-copy {
  display: flex;
  flex-direction: column;
}

.identity-copy span {
  color: rgba(238, 230, 215, 0.38);
  font-size: 9px;
  letter-spacing: 0.15em;
}

.identity-copy strong {
  margin-top: 5px;
  overflow: hidden;
  font-family: var(--font-display);
  font-size: 25px;
  font-weight: 500;
  letter-spacing: 0.01em;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.identity-copy small {
  margin-top: 3px;
  color: rgba(238, 230, 215, 0.42);
  font-size: 9px;
}

.identity-note {
  padding-top: 16px;
  margin: auto 0 0;
  color: rgba(238, 230, 215, 0.38);
  border-top: 1px solid rgba(238, 230, 215, 0.11);
  font-size: 9px;
  line-height: 1.9;
}

.operations-head {
  display: flex;
  align-items: flex-end;
  gap: 18px;
  margin-bottom: 15px;
}

.operations-head h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 24px;
  font-weight: 600;
}

.operations-head p {
  margin: 2px 0 0;
  color: var(--ink-faint);
  font-size: 10px;
}

.operations-rule {
  flex: 1;
  height: 1px;
  margin-bottom: 8px;
  background: var(--line);
}

.operation-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

.operation-card {
  position: relative;
  padding: 17px;
  overflow: hidden;
  box-shadow: none;
  transition:
    border-color 0.2s ease,
    transform 0.2s ease;
}

.operation-card:hover {
  border-color: var(--line-strong);
  transform: translateY(-2px);
}

.operation-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 22px;
}

.operation-mark {
  display: grid;
  width: 29px;
  height: 29px;
  color: var(--cinnabar);
  border: 1px solid rgba(159, 49, 40, 0.25);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 11px;
  place-items: center;
}

.operation-phase {
  color: var(--ink-faint);
  font-family: Georgia, serif;
  font-size: 8px;
  letter-spacing: 0.05em;
}

.operation-card h3 {
  margin: 0;
  font-family: var(--font-display);
  font-size: 16px;
  font-weight: 600;
}

.operation-card p {
  margin: 5px 0 19px;
  color: var(--ink-faint);
  font-size: 9px;
  line-height: 1.7;
}

.operation-lock {
  display: inline-block;
  padding-top: 9px;
  color: var(--ink-faint);
  border-top: 1px solid var(--line);
  font-size: 9px;
}

.admin-footnote {
  padding: 18px 2px 0;
  margin: 0;
  color: var(--ink-faint);
  font-size: 9px;
  text-align: center;
}

@media (max-width: 1100px) {
  .admin-grid {
    grid-template-columns: minmax(0, 1.4fr) minmax(240px, 0.6fr);
  }

  .operation-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 800px) {
  .admin-grid {
    grid-template-columns: 1fr;
  }

  .admin-identity {
    min-height: 260px;
  }
}

@media (max-width: 560px) {
  .health-list {
    padding: 4px 14px;
  }

  .health-row {
    align-items: flex-start;
    flex-wrap: wrap;
  }

  .component-copy {
    flex-basis: calc(100% - 56px);
  }

  .health-status {
    margin-left: 47px;
  }

  .health-foot {
    align-items: flex-start;
    flex-direction: column;
    padding: 12px 14px;
  }

  .operation-grid {
    grid-template-columns: 1fr;
  }

  .panel-heading > div {
    align-items: flex-start;
    flex-direction: column;
    gap: 3px;
  }
}
</style>
