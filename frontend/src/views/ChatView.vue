<script setup lang="ts">
import { computed } from 'vue'

import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()

const slotLabel = computed(() => {
  const grade = auth.user?.grade ? `${auth.user.grade}级` : '年级未设置'
  return `${grade} · ${auth.user?.student_type ?? '本科生'}`
})

const prompts = ['缓考申请需要哪些材料？', '勤工助学 2020 与 2025 版有何差异？', '2026–2027 学年校历何时公布？']
</script>

<template>
  <section class="page chat-page">
    <header class="page-head">
      <div>
        <span class="folio">01 / 智能问答</span>
        <h1>把问题，落在条款上。</h1>
        <p class="page-subtitle">检索公开政策与时效通知，逐条给出可回溯的原文依据。</p>
      </div>
      <span class="phase-chip">Phase 1 · 工作台骨架</span>
    </header>

    <div class="chat-frame">
      <aside class="history surface">
        <div class="panel-heading">
          <h2>会话</h2>
          <span class="panel-kicker">记录</span>
        </div>

        <div class="history-body">
          <div class="new-session">
            <span aria-hidden="true">＋</span>
            新建会话
          </div>

          <p class="history-label">今天</p>
          <div class="history-item active">
            <span>新会话</span>
            <small>等待提问</small>
          </div>
          <div class="history-item is-muted">
            <span>历史会话</span>
            <small>暂无</small>
          </div>
        </div>

        <div class="history-foot">会话存取将在 Phase 4 接入</div>
      </aside>

      <section class="conversation surface">
        <div class="conversation-top">
          <span class="slot-pill">
            <i aria-hidden="true"></i>
            {{ slotLabel }}
          </span>

          <div class="mode-track" aria-label="问答模式">
            <span class="active">G3</span>
            <span>G2</span>
            <span>G1</span>
            <span>G0</span>
          </div>
        </div>

        <div class="thread">
          <div class="thread-date"><span>今日</span></div>

          <div class="empty-chat">
            <div class="ask-seal" aria-hidden="true">问</div>
            <h2>从一个具体问题开始</h2>
            <p>问答与流式输出将在 Phase 3–5 接入。当前版本已完成认证、数据库与基础页面框架。</p>

            <div class="prompt-list" aria-label="问题示例">
              <span v-for="prompt in prompts" :key="prompt">{{ prompt }}</span>
            </div>
          </div>
        </div>

        <div class="composer">
          <div class="composer-box">
            <el-input
              type="textarea"
              :rows="2"
              disabled
              resize="none"
              placeholder="问答接口将在后续阶段接入"
            />
            <button class="send-button" type="button" disabled aria-label="发送问题">
              <span>发送</span>
              <i aria-hidden="true">↗</i>
            </button>
          </div>
          <p>回答仅呈现公开制度原文，不替代学校有关部门的正式解释。</p>
        </div>
      </section>

      <aside class="sources surface">
        <div class="panel-heading">
          <h3>原文溯源</h3>
          <span class="status-tag">待命中</span>
        </div>

        <div class="source-body">
          <div class="source-empty">
            <span class="bracket-mark" aria-hidden="true">[1]</span>
            <strong>证据待引用</strong>
            <p>回答生成后，点击正文中的引用徽标即可在此定位原文条款。</p>
          </div>

          <div class="source-preview" aria-hidden="true">
            <div class="preview-top">
              <span class="skeleton-line short"></span>
              <span class="skeleton-line tag"></span>
            </div>
            <span class="skeleton-line"></span>
            <span class="skeleton-line"></span>
            <span class="skeleton-line medium"></span>
          </div>

          <div class="source-kinds">
            <span>正式政策</span>
            <span>时效通知</span>
            <span>办事指南</span>
            <span>校历</span>
          </div>
        </div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.chat-page {
  display: flex;
  flex-direction: column;
}

.chat-frame {
  display: grid;
  grid-template-columns: 214px minmax(0, 1fr) 278px;
  gap: 12px;
  min-height: 590px;
  height: clamp(590px, calc(100vh - 245px), 840px);
}

.history,
.conversation,
.sources {
  min-height: 0;
  overflow: hidden;
}

.history {
  display: flex;
  flex-direction: column;
  background: rgba(245, 240, 230, 0.72);
}

.history-body {
  flex: 1;
  padding: 14px 12px;
  overflow: auto;
}

.new-session {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 11px;
  color: var(--ink-soft);
  border: 1px dashed var(--line-strong);
  border-radius: 2px;
  font-size: 12px;
  font-weight: 600;
}

.new-session span {
  color: var(--cinnabar);
  font-size: 15px;
  line-height: 1;
}

.history-label {
  margin: 26px 4px 9px;
  color: var(--ink-faint);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.12em;
}

.history-item {
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 9px 10px 9px 14px;
  border-radius: 2px;
}

.history-item::before {
  position: absolute;
  top: 12px;
  bottom: 12px;
  left: 4px;
  width: 2px;
  content: '';
  background: transparent;
}

.history-item span {
  overflow: hidden;
  color: var(--ink-soft);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.history-item small {
  color: var(--ink-faint);
  font-size: 10px;
}

.history-item.active {
  background: rgba(255, 253, 248, 0.82);
}

.history-item.active::before {
  background: var(--cinnabar);
}

.history-item.active span {
  color: var(--ink);
  font-weight: 600;
}

.history-item.is-muted {
  opacity: 0.5;
}

.history-foot {
  padding: 13px 16px;
  color: var(--ink-faint);
  border-top: 1px solid var(--line);
  font-size: 10px;
  line-height: 1.6;
}

.conversation {
  display: flex;
  flex-direction: column;
  background: rgba(255, 253, 248, 0.92);
}

.conversation-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  min-height: 56px;
  padding: 10px 18px;
  border-bottom: 1px solid var(--line);
}

.slot-pill {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  color: var(--ink-soft);
  font-size: 11px;
  font-weight: 600;
}

.slot-pill i {
  width: 6px;
  height: 6px;
  background: var(--moss);
  border-radius: 50%;
}

.mode-track {
  display: flex;
  padding: 3px;
  background: rgba(25, 36, 31, 0.045);
  border-radius: 999px;
}

.mode-track span {
  min-width: 31px;
  padding: 3px 7px;
  color: var(--ink-faint);
  border-radius: 999px;
  font-family: Georgia, serif;
  font-size: 9px;
  font-weight: 700;
  text-align: center;
}

.mode-track .active {
  color: var(--surface-strong);
  background: var(--ink);
}

.thread {
  position: relative;
  flex: 1;
  padding: 22px clamp(20px, 3vw, 42px);
  overflow: auto;
  background:
    radial-gradient(circle at 50% 36%, rgba(170, 134, 82, 0.06), transparent 31%),
    repeating-linear-gradient(
      0deg,
      transparent 0,
      transparent 35px,
      rgba(25, 36, 31, 0.022) 36px
    );
}

.thread-date {
  display: flex;
  align-items: center;
  gap: 12px;
  color: var(--ink-faint);
  font-size: 9px;
  letter-spacing: 0.12em;
  text-align: center;
}

.thread-date::before,
.thread-date::after {
  flex: 1;
  height: 1px;
  content: '';
  background: var(--line);
}

.empty-chat {
  max-width: 530px;
  margin: clamp(45px, 9vh, 100px) auto 0;
  text-align: center;
}

.ask-seal {
  display: grid;
  width: 68px;
  height: 68px;
  margin: 0 auto 22px;
  color: var(--cinnabar);
  background: rgba(159, 49, 40, 0.035);
  border: 1px solid rgba(159, 49, 40, 0.25);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 31px;
  place-items: center;
  box-shadow: inset 0 0 0 5px rgba(159, 49, 40, 0.025);
}

.empty-chat h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: clamp(24px, 2.4vw, 31px);
  font-weight: 600;
  letter-spacing: -0.02em;
}

.empty-chat > p {
  max-width: 440px;
  margin: 12px auto 0;
  color: var(--ink-faint);
  font-size: 12px;
  line-height: 1.9;
}

.prompt-list {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin-top: 28px;
}

.prompt-list span {
  padding: 7px 11px;
  color: var(--ink-soft);
  background: rgba(251, 248, 241, 0.72);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 11px;
}

.composer {
  padding: 14px 18px 16px;
  border-top: 1px solid var(--line);
  background: rgba(251, 248, 241, 0.86);
}

.composer-box {
  position: relative;
  display: flex;
  align-items: flex-end;
  gap: 10px;
}

.composer :deep(.el-textarea__inner) {
  min-height: 58px !important;
  padding: 12px 94px 12px 13px;
  background: var(--surface-strong);
  box-shadow: 0 0 0 1px var(--line) inset;
  font-size: 12px;
}

.send-button {
  position: absolute;
  right: 30px;
  bottom: 11px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 9px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  font-size: 10px;
}

.send-button i {
  font-size: 13px;
  font-style: normal;
}

.composer > p {
  margin: 7px 0 0;
  color: var(--ink-faint);
  font-size: 9px;
  text-align: center;
}

.sources {
  display: flex;
  flex-direction: column;
  background: rgba(245, 240, 230, 0.72);
}

.source-body {
  flex: 1;
  padding: 20px 16px;
  overflow: auto;
}

.source-empty {
  padding: 8px 6px 22px;
}

.bracket-mark {
  display: inline-block;
  margin-bottom: 10px;
  color: var(--cinnabar);
  font-family: Georgia, serif;
  font-size: 16px;
}

.source-empty strong {
  display: block;
  font-family: var(--font-display);
  font-size: 16px;
  font-weight: 600;
}

.source-empty p {
  margin: 7px 0 0;
  color: var(--ink-faint);
  font-size: 11px;
  line-height: 1.8;
}

.source-preview {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 15px;
  background: rgba(255, 253, 248, 0.6);
  border: 1px solid var(--line);
  border-radius: 2px;
}

.preview-top {
  display: flex;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 2px;
}

.skeleton-line.short {
  width: 52%;
}

.skeleton-line.medium {
  width: 72%;
}

.skeleton-line.tag {
  width: 20%;
}

.source-kinds {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 18px;
}

.source-kinds span {
  padding: 3px 7px;
  color: var(--ink-faint);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 9px;
}

@media (max-width: 1230px) {
  .chat-frame {
    grid-template-columns: 200px minmax(0, 1fr);
  }

  .sources {
    display: none;
  }
}

@media (max-width: 840px) {
  .chat-frame {
    grid-template-columns: 1fr;
    height: auto;
    min-height: 620px;
  }

  .history {
    display: none;
  }

  .conversation {
    min-height: 620px;
  }
}

@media (max-width: 560px) {
  .conversation-top {
    align-items: flex-start;
    flex-direction: column;
    gap: 9px;
  }

  .thread {
    padding: 18px 14px;
  }

  .empty-chat {
    margin-top: 36px;
  }

  .empty-chat h2 {
    font-size: 25px;
  }

  .prompt-list {
    flex-direction: column;
    align-items: stretch;
  }

  .composer {
    padding: 12px;
  }
}
</style>
