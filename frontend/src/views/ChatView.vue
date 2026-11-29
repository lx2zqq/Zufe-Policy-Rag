<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'

import type { QaMode, QaSessionSummary } from '@/api/qa'
import AgentTracePanel from '@/components/AgentTracePanel.vue'
import FeedbackDialog from '@/components/FeedbackDialog.vue'
import RichAnswer from '@/components/RichAnswer.vue'
import SessionSidebar from '@/components/SessionSidebar.vue'
import SourcePanel from '@/components/SourcePanel.vue'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import type { ChatMessage } from '@/stores/chat'
import {
  RATING_LABELS,
  errorMessage,
  formatLatency,
  formatTokenCount,
} from '@/utils/display'

interface ModeOption {
  value: QaMode
  short: string
}

const auth = useAuthStore()
const chat = useChatStore()

const modeOptions: ModeOption[] = [
  { value: 'G3', short: 'Agent' },
  { value: 'G2', short: 'RAG' },
  { value: 'G1', short: '向量' },
  { value: 'G0', short: '模型' },
]

const baseGrades = ['2023', '2024', '2025', '2026']
const gradeOptions = computed(() => {
  const values = new Set(baseGrades)
  if (auth.user?.grade) {
    values.add(auth.user.grade)
  }
  return Array.from(values).sort()
})

const studentTypes = ['本科生', '硕士研究生', '博士研究生']

const examplePrompts = [
  '勤工助学管理办法 2020 版还能用吗？',
  '本科生缓考怎么申请，需要什么材料？',
  '2026-2027学年校历有哪些安排？',
  '奖学金申请需要满足哪些条件？',
]

const modeHints: Record<QaMode, string> = {
  G3: 'Agent 多步编排 · 工具调用与回退',
  G2: '版本感知混合检索 · 固定流水线',
  G1: '纯向量召回 · 无版本过滤',
  G0: '纯模型基线 · 不使用检索证据',
}

const clarificationSlotLabels: Record<string, string> = {
  grade: '年级',
  student_type: '学生类别',
  topic: '政策事项',
}

const draft = ref('')
const threadRef = ref<HTMLElement | null>(null)
const sessionDrawer = ref(false)
const sourceDrawer = ref(false)
const selectedAssistantId = ref<string | null>(null)
const activeCitationIndex = ref<number | null>(null)
const feedbackVisible = ref(false)
const feedbackTarget = ref<ChatMessage | null>(null)
const helpfulSubmittingId = ref<string | null>(null)
const clarifyInputs = reactive<Record<string, string>>({})
const stickToBottom = ref(true)

const lastAssistantId = computed(() => {
  const assistants = chat.messages.filter((message) => message.role === 'assistant')
  return assistants.length ? assistants[assistants.length - 1].localId : null
})

const selectedAssistant = computed(
  () =>
    chat.messages.find(
      (message) =>
        message.role === 'assistant' && message.localId === selectedAssistantId.value,
    ) ?? null,
)

const sourceCitations = computed(() =>
  [...(selectedAssistant.value?.citations ?? [])].sort(
    (left, right) => left.index - right.index,
  ),
)

const activeSessionTitle = computed(() => {
  if (!chat.currentSessionId) {
    return '新会话'
  }
  return (
    chat.sessions.find((session) => session.id === chat.currentSessionId)?.title ??
    '历史会话'
  )
})

const assistantCount = computed(
  () => chat.messages.filter((message) => message.role === 'assistant').length,
)

const currentModeHint = computed(() => modeHints[chat.mode])

watch(
  () => lastAssistantId.value,
  (id) => {
    selectedAssistantId.value = id
    activeCitationIndex.value = null
  },
  { immediate: true },
)

watch(
  () => {
    const last = chat.messages[chat.messages.length - 1]
    return [
      last?.localId,
      last?.content.length ?? 0,
      last?.traceSteps.length ?? 0,
      last?.status,
    ]
  },
  () => {
    // 流式过程中持续贴底，避免新增证据与 Token 被固定高度的输入框遮住。
    scrollToBottom(true)
  },
)

onMounted(() => {
  chat.initializeSlots(
    auth.user?.grade ?? null,
    auth.user?.student_type ?? '本科生',
    auth.user?.id ?? '',
  )
  void chat.loadSessions()
})

function scrollToBottom(force = false): void {
  if (!force && !stickToBottom.value) {
    return
  }
  void nextTick(() => {
    const element = threadRef.value
    if (element) {
      element.scrollTop = element.scrollHeight
    }
  })
}

function handleThreadScroll(): void {
  const element = threadRef.value
  if (!element) {
    return
  }
  stickToBottom.value =
    element.scrollHeight - element.scrollTop - element.clientHeight < 140
}

function handleComposerKeydown(event: Event | KeyboardEvent): void {
  const keyboardEvent = event as KeyboardEvent
  if (
    keyboardEvent.key === 'Enter' &&
    !keyboardEvent.shiftKey &&
    !keyboardEvent.isComposing
  ) {
    keyboardEvent.preventDefault()
    void sendQuestion()
  }
}

async function sendQuestion(): Promise<void> {
  if (chat.streaming) {
    return
  }
  const question = draft.value.trim()
  if (!question) {
    return
  }
  draft.value = ''
  stickToBottom.value = true
  await chat.send(question)
  scrollToBottom(true)
}

function useExample(prompt: string): void {
  if (chat.streaming) {
    return
  }
  stickToBottom.value = true
  void chat.send(prompt)
}

function handlePrimaryAction(): void {
  if (chat.streaming) {
    chat.stop()
    return
  }
  void sendQuestion()
}

function selectMessage(message: ChatMessage): void {
  if (selectedAssistantId.value !== message.localId) {
    selectedAssistantId.value = message.localId
    activeCitationIndex.value = null
  }
}

function handleCite(message: ChatMessage, index: number): void {
  selectMessage(message)
  activeCitationIndex.value = index
  if (window.matchMedia('(max-width: 1320px)').matches) {
    sourceDrawer.value = true
  }
}

function selectCitationFromPanel(index: number): void {
  activeCitationIndex.value = index
}

function clarificationResolved(message: ChatMessage): boolean {
  const index = chat.messages.findIndex((item) => item.localId === message.localId)
  if (index < 0) {
    return false
  }
  return chat.messages.slice(index + 1).some((item) => item.role === 'user')
}

function clarificationLabel(message: ChatMessage): string {
  const slot = message.clarification?.missing_slot ?? message.clarificationSlot
  return slot ? clarificationSlotLabels[slot] ?? slot : '关键信息'
}

async function chooseClarification(message: ChatMessage, option: string): Promise<void> {
  if (chat.streaming) {
    return
  }
  delete clarifyInputs[message.localId]
  stickToBottom.value = true
  await chat.answerClarification(message, option)
  scrollToBottom(true)
}

function submitClarificationInput(message: ChatMessage): void {
  const value = clarifyInputs[message.localId]?.trim()
  if (!value) {
    return
  }
  void chooseClarification(message, value)
}

async function createSession(): Promise<void> {
  chat.newSession()
  sessionDrawer.value = false
  selectedAssistantId.value = null
  activeCitationIndex.value = null
  await nextTick()
}

async function openSession(sessionId: number): Promise<void> {
  sessionDrawer.value = false
  await chat.openSession(sessionId)
  stickToBottom.value = true
  scrollToBottom(true)
}

async function removeSession(session: QaSessionSummary): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除会话「${session.title}」及其全部问答记录？该操作不可撤销。`,
      '删除会话',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  try {
    await chat.removeSession(session.id)
    ElMessage.success('会话已删除')
    if (chat.currentSessionId === null) {
      selectedAssistantId.value = null
      activeCitationIndex.value = null
    }
  } catch (error) {
    ElMessage.error(errorMessage(error, '会话删除失败'))
  }
}

async function submitHelpful(message: ChatMessage): Promise<void> {
  if (!message.recordId || message.feedback || helpfulSubmittingId.value) {
    return
  }
  helpfulSubmittingId.value = message.localId
  try {
    await chat.submitFeedback(message, 'helpful')
    ElMessage.success('已记录为有用')
  } catch (error) {
    ElMessage.error(errorMessage(error, '反馈提交失败'))
  } finally {
    helpfulSubmittingId.value = null
  }
}

function openFeedback(message: ChatMessage): void {
  if (!message.recordId || message.feedback) {
    return
  }
  feedbackTarget.value = message
  feedbackVisible.value = true
}

function handleFeedbackSubmitted(): void {
  if (feedbackTarget.value) {
    feedbackTarget.value.feedback = 'unhelpful'
  }
}
</script>

<template>
  <section class="page chat-page">
    <header class="page-head chat-head">
      <div>
        <span class="folio">01 / 智能问答</span>
        <h1>把问题，落在条款上。</h1>
        <p class="page-subtitle">
          检索公开政策与时效通知，逐条给出可回溯的原文依据与 Agent 执行轨迹。
        </p>
      </div>
      <span class="phase-chip">Phase 5 · 全链路联调</span>
    </header>

    <div class="control-bar surface">
      <div class="control-group">
        <span class="control-label">年级</span>
        <el-select v-model="chat.grade" size="small" class="slot-select" placeholder="未指定">
          <el-option label="未指定" value="" />
          <el-option
            v-for="grade in gradeOptions"
            :key="grade"
            :label="`${grade}级`"
            :value="grade"
          />
        </el-select>
      </div>

      <div class="control-group">
        <span class="control-label">学生类别</span>
        <el-select v-model="chat.studentType" size="small" class="slot-select">
          <el-option
            v-for="studentType in studentTypes"
            :key="studentType"
            :label="studentType"
            :value="studentType"
          />
        </el-select>
      </div>

      <div class="control-group is-mode">
        <span class="control-label">问答模式</span>
        <div class="mode-switch" role="group" aria-label="问答模式">
          <button
            v-for="item in modeOptions"
            :key="item.value"
            type="button"
            class="mode-button"
            :class="{ active: chat.mode === item.value }"
            :disabled="chat.streaming"
            @click="chat.setMode(item.value)"
          >
            <span>{{ item.value }}</span>
            <small>{{ item.short }}</small>
          </button>
        </div>
      </div>

      <span class="mode-hint">{{ currentModeHint }}</span>

      <div class="mobile-tools">
        <button type="button" @click="sessionDrawer = true">会话</button>
        <button type="button" @click="sourceDrawer = true">证据</button>
      </div>
    </div>

    <div class="chat-frame">
      <aside class="history surface">
        <SessionSidebar
          :sessions="chat.sessions"
          :active-id="chat.currentSessionId"
          :loading="chat.sessionsLoading"
          :error="chat.sessionsError"
          @create="createSession"
          @select="openSession"
          @remove="removeSession"
        />
      </aside>

      <section class="conversation surface">
        <div class="conversation-top">
          <div class="conversation-title">
            <strong>{{ activeSessionTitle }}</strong>
            <small>
              {{ assistantCount }} 轮问答
              <template v-if="chat.streaming"> · 正在生成</template>
            </small>
          </div>
          <div class="conversation-meta">
            <span class="status-tag is-active">{{ chat.mode }}</span>
            <span class="panel-kicker">
              {{ chat.grade ? `${chat.grade}级` : '年级未指定' }} · {{ chat.studentType }}
            </span>
          </div>
        </div>

        <div ref="threadRef" class="thread" @scroll="handleThreadScroll">
          <div v-if="!chat.messages.length" class="empty-chat">
            <div class="ask-seal" aria-hidden="true">问</div>
            <h2>从一个具体问题开始</h2>
            <p>
              系统会先解析版本与槽位，再检索政策条款和时效通知。每条结论都能回到原文。
            </p>

            <div class="prompt-list" aria-label="示例问题">
              <button
                v-for="prompt in examplePrompts"
                :key="prompt"
                type="button"
                class="prompt-chip"
                :disabled="chat.streaming"
                @click="useExample(prompt)"
              >
                {{ prompt }}
              </button>
            </div>
          </div>

          <template v-else>
            <div class="thread-date"><span>本轮会话</span></div>

            <div
              v-for="message in chat.messages"
              :key="message.localId"
              class="turn"
              :class="`is-${message.role}`"
            >
              <template v-if="message.role === 'user'">
                <div class="user-question">
                  <span class="turn-seal">问</span>
                  <p>{{ message.content }}</p>
                </div>
              </template>

              <template v-else>
                <article class="answer-card" @click="selectMessage(message)">
                  <header class="answer-head">
                    <span class="turn-seal is-answer">答</span>
                    <span class="answer-mode">{{ message.mode ?? chat.mode }}</span>
                    <span v-if="message.status === 'streaming'" class="live-indicator">
                      <i aria-hidden="true"></i>
                      生成中
                    </span>
                    <span v-else-if="message.status === 'aborted'" class="answer-state">
                      已停止
                    </span>
                    <span
                      v-else-if="message.status === 'error'"
                      class="answer-state is-error"
                    >
                      生成失败
                    </span>
                    <span v-else-if="message.isAbstained" class="answer-state is-abstain">
                      已拒答
                    </span>
                  </header>

                  <AgentTracePanel
                    v-if="
                      message.traceSteps.length ||
                      message.status === 'streaming' ||
                      message.fallbackReason
                    "
                    :steps="message.traceSteps"
                    :fallback-reason="message.fallbackReason"
                    :live="message.status === 'streaming'"
                  />

                  <div class="answer-body">
                    <RichAnswer
                      v-if="message.content"
                      :content="message.content"
                      :citations="message.citations"
                      @cite="handleCite(message, $event)"
                    />

                    <div
                      v-if="message.status === 'streaming' && !message.content"
                      class="streaming-state"
                    >
                      <i aria-hidden="true"></i>
                      正在检索证据并组织回答…
                    </div>
                    <span
                      v-if="message.status === 'streaming' && message.content"
                      class="stream-cursor"
                      aria-hidden="true"
                    ></span>

                    <p v-if="message.status === 'aborted'" class="stream-note">
                      已停止生成，保留当前内容。可继续提问或新建会话。
                    </p>
                    <p
                      v-if="message.status === 'error' && message.error"
                      class="stream-note is-error"
                    >
                      {{ message.error }}
                    </p>

                    <div
                      v-if="message.clarification && !clarificationResolved(message)"
                      class="clarify-box"
                    >
                      <p class="clarify-label">
                        需要补充{{ clarificationLabel(message) }}后继续
                      </p>
                      <div
                        v-if="message.clarification.options.length"
                        class="clarify-options"
                      >
                        <button
                          v-for="option in message.clarification.options"
                          :key="option"
                          type="button"
                          :disabled="chat.streaming"
                          @click.stop="chooseClarification(message, option)"
                        >
                          {{ option }}
                        </button>
                      </div>
                      <div v-else class="clarify-input">
                        <el-input
                          v-model="clarifyInputs[message.localId]"
                          size="small"
                          maxlength="60"
                          placeholder="输入补充信息"
                          @keydown.enter.prevent="submitClarificationInput(message)"
                        />
                        <el-button
                          size="small"
                          type="primary"
                          :disabled="!clarifyInputs[message.localId]?.trim()"
                          @click.stop="submitClarificationInput(message)"
                        >
                          继续
                        </el-button>
                      </div>
                    </div>

                    <details v-if="message.warnings.length" class="warning-box">
                      <summary>系统提示 {{ message.warnings.length }} 条</summary>
                      <ul>
                        <li v-for="(warning, warningIndex) in message.warnings" :key="warningIndex">
                          {{ warning }}
                        </li>
                      </ul>
                    </details>

                    <footer v-if="message.status === 'complete'" class="answer-foot">
                      <div class="foot-meta">
                        <span class="mode-chip">{{ message.mode ?? chat.mode }}</span>
                        <span>{{ formatLatency(message.latencyMs) }}</span>
                        <span>
                          ↑ {{ formatTokenCount(message.promptTokens) }} ·
                          ↓ {{ formatTokenCount(message.completionTokens) }}
                        </span>
                        <span v-if="message.hasVersionConflict" class="status-tag is-pending">
                          版本冲突
                        </span>
                        <span v-if="message.isAbstained" class="status-tag is-repealed">
                          已拒答
                        </span>
                        <span v-if="message.degraded" class="status-tag is-expired">
                          降级模式
                        </span>
                      </div>

                      <div v-if="message.recordId" class="foot-actions">
                        <span v-if="message.feedback" class="feedback-done">
                          已反馈 · {{ RATING_LABELS[message.feedback] }}
                        </span>
                        <template v-else>
                          <button
                            type="button"
                            class="feedback-button"
                            :disabled="helpfulSubmittingId === message.localId"
                            @click.stop="submitHelpful(message)"
                          >
                            有用
                          </button>
                          <button
                            type="button"
                            class="feedback-button"
                            @click.stop="openFeedback(message)"
                          >
                            无用
                          </button>
                        </template>
                      </div>
                    </footer>
                  </div>
                </article>
              </template>
            </div>
          </template>

          <p v-if="chat.sessionLoading" class="thread-status">正在载入历史记录…</p>
          <p v-if="chat.sessionError" class="thread-status is-error">
            {{ chat.sessionError }}
          </p>
        </div>

        <div class="composer">
          <div class="composer-box">
            <el-input
              v-model="draft"
              type="textarea"
              :rows="2"
              resize="none"
              maxlength="2000"
              :placeholder="
                chat.streaming
                  ? '正在生成回答，可点击“停止”中断'
                  : '输入政策问题，Enter 发送，Shift + Enter 换行'
              "
              @keydown="handleComposerKeydown"
            />
            <button
              class="send-button"
              :class="{ 'is-stop': chat.streaming }"
              type="button"
              :disabled="!chat.streaming && !draft.trim()"
              :aria-label="chat.streaming ? '停止生成' : '发送问题'"
              @click="handlePrimaryAction"
            >
              <span>{{ chat.streaming ? '停止' : '发送' }}</span>
              <i aria-hidden="true">{{ chat.streaming ? '■' : '↗' }}</i>
            </button>
          </div>
          <p>回答仅呈现公开制度原文，不替代学校有关部门的正式解释。</p>
        </div>
      </section>

      <aside class="sources surface">
        <div class="panel-heading">
          <h3>原文溯源</h3>
          <span
            class="status-tag"
            :class="sourceCitations.length ? 'is-active' : ''"
          >
            {{ sourceCitations.length ? `${sourceCitations.length} 条证据` : '待命中' }}
          </span>
        </div>
        <div class="source-body">
          <SourcePanel
            :citations="sourceCitations"
            :active-index="activeCitationIndex"
            @select="selectCitationFromPanel"
          />
        </div>
      </aside>
    </div>

    <el-drawer
      v-model="sessionDrawer"
      direction="ltr"
      size="300px"
      :with-header="false"
      class="chat-drawer"
    >
      <SessionSidebar
        :sessions="chat.sessions"
        :active-id="chat.currentSessionId"
        :loading="chat.sessionsLoading"
        :error="chat.sessionsError"
        @create="createSession"
        @select="openSession"
        @remove="removeSession"
      />
    </el-drawer>

    <el-drawer
      v-model="sourceDrawer"
      direction="rtl"
      size="360px"
      title="原文溯源"
      class="chat-drawer"
    >
      <div class="drawer-scroll">
        <SourcePanel
          :citations="sourceCitations"
          :active-index="activeCitationIndex"
          @select="selectCitationFromPanel"
        />
      </div>
    </el-drawer>

    <FeedbackDialog
      v-model="feedbackVisible"
      :record-id="feedbackTarget?.recordId ?? null"
      @submitted="handleFeedbackSubmitted"
    />
  </section>
</template>

<style scoped>
.chat-page {
  display: flex;
  flex-direction: column;
}

.chat-head {
  margin-bottom: 20px;
}

.control-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 14px 22px;
  padding: 11px 16px;
  margin-bottom: 12px;
  box-shadow: none;
}

.control-group {
  display: flex;
  align-items: center;
  gap: 8px;
}

.control-label {
  color: var(--ink-faint);
  font-size: 9px;
  font-weight: 600;
  letter-spacing: 0.1em;
  white-space: nowrap;
}

.slot-select {
  width: 116px;
}

.mode-switch {
  display: flex;
  gap: 2px;
  padding: 3px;
  background: rgba(25, 36, 31, 0.045);
  border-radius: 999px;
}

.mode-button {
  display: flex;
  align-items: baseline;
  gap: 4px;
  padding: 4px 9px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 999px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    background-color 0.18s ease;
}

.mode-button span {
  font-family: Georgia, serif;
  font-size: 10px;
  font-weight: 700;
}

.mode-button small {
  font-size: 8px;
  letter-spacing: 0.03em;
}

.mode-button:hover:not(:disabled) {
  color: var(--ink-soft);
}

.mode-button.active {
  color: var(--surface-strong);
  background: var(--ink);
}

.mode-button:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.mode-hint {
  color: var(--ink-faint);
  font-size: 9px;
  letter-spacing: 0.02em;
}

.mobile-tools {
  display: none;
  gap: 6px;
  margin-left: auto;
}

.mobile-tools button {
  padding: 5px 9px;
  color: var(--ink-soft);
  background: var(--surface-strong);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 10px;
  cursor: pointer;
}

.chat-frame {
  display: grid;
  grid-template-columns: 228px minmax(0, 1fr) 306px;
  gap: 12px;
  min-height: 560px;
  height: clamp(560px, calc(100vh - 322px), 900px);
}

.history,
.conversation,
.sources {
  min-height: 0;
  overflow: hidden;
}

.history {
  background: rgba(245, 240, 230, 0.72);
}

.conversation {
  display: flex;
  flex-direction: column;
  background: rgba(255, 253, 248, 0.92);
}

.conversation-top {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  min-height: 52px;
  padding: 9px 18px;
  border-bottom: 1px solid var(--line);
}

.conversation-title {
  display: flex;
  flex-direction: column;
  min-width: 0;
  line-height: 1.35;
}

.conversation-title strong {
  overflow: hidden;
  font-family: var(--font-display);
  font-size: 14px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.conversation-title small {
  color: var(--ink-faint);
  font-size: 9px;
}

.conversation-meta {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  gap: 9px;
}

.thread {
  position: relative;
  flex: 1;
  padding: 18px clamp(16px, 2.6vw, 34px) 24px;
  overflow: auto;
  background:
    radial-gradient(circle at 50% 30%, rgba(170, 134, 82, 0.05), transparent 32%),
    repeating-linear-gradient(
      0deg,
      transparent 0,
      transparent 35px,
      rgba(25, 36, 31, 0.02) 36px
    );
}

.thread-date {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 18px;
  color: var(--ink-faint);
  font-size: 9px;
  letter-spacing: 0.12em;
}

.thread-date::before,
.thread-date::after {
  flex: 1;
  height: 1px;
  content: '';
  background: var(--line);
}

.empty-chat {
  max-width: 540px;
  margin: clamp(38px, 7vh, 78px) auto 0;
  text-align: center;
}

.ask-seal {
  display: grid;
  width: 62px;
  height: 62px;
  margin: 0 auto 20px;
  color: var(--cinnabar);
  background: rgba(159, 49, 40, 0.035);
  border: 1px solid rgba(159, 49, 40, 0.25);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 28px;
  place-items: center;
  box-shadow: inset 0 0 0 5px rgba(159, 49, 40, 0.025);
}

.empty-chat h2 {
  margin: 0;
  font-family: var(--font-display);
  font-size: clamp(23px, 2.3vw, 29px);
  font-weight: 600;
  letter-spacing: -0.02em;
}

.empty-chat > p {
  max-width: 440px;
  margin: 11px auto 0;
  color: var(--ink-faint);
  font-size: 12px;
  line-height: 1.9;
}

.prompt-list {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin-top: 26px;
}

.prompt-chip {
  padding: 7px 11px;
  color: var(--ink-soft);
  background: rgba(251, 248, 241, 0.72);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 11px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    border-color 0.18s ease,
    background-color 0.18s ease;
}

.prompt-chip:hover:not(:disabled) {
  color: var(--cinnabar);
  background: var(--surface-strong);
  border-color: rgba(159, 49, 40, 0.35);
}

.prompt-chip:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.turn {
  margin-bottom: 18px;
}

.turn.is-user {
  display: flex;
  justify-content: flex-end;
}

.user-question {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  max-width: 78%;
  padding: 10px 13px;
  background: rgba(25, 36, 31, 0.045);
  border: 1px solid var(--line);
  border-radius: 2px;
}

.user-question p {
  margin: 0;
  color: var(--ink);
  font-size: 13px;
  line-height: 1.75;
  white-space: pre-wrap;
}

.turn-seal {
  display: grid;
  flex: 0 0 auto;
  width: 22px;
  height: 22px;
  color: var(--surface-strong);
  background: var(--ink);
  border-radius: 50%;
  font-family: var(--font-display);
  font-size: 10px;
  place-items: center;
}

.turn-seal.is-answer {
  background: var(--cinnabar);
}

.answer-card {
  padding: 13px 15px 12px;
  background: rgba(255, 253, 248, 0.84);
  border: 1px solid var(--line);
  border-left: 2px solid rgba(159, 49, 40, 0.24);
  border-radius: 2px;
  cursor: default;
}

.answer-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.answer-mode {
  color: var(--ink-faint);
  font-family: Georgia, serif;
  font-size: 9px;
  font-weight: 700;
  letter-spacing: 0.06em;
}

.live-indicator {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--cinnabar);
  font-size: 9px;
  font-weight: 600;
}

.live-indicator i {
  width: 5px;
  height: 5px;
  background: currentColor;
  border-radius: 50%;
  animation: live-pulse 1s ease-in-out infinite;
}

.answer-state {
  padding: 1px 6px;
  color: var(--ink-faint);
  background: rgba(25, 36, 31, 0.05);
  border-radius: 999px;
  font-size: 8px;
}

.answer-state.is-error {
  color: var(--cinnabar);
  background: rgba(159, 49, 40, 0.08);
}

.answer-state.is-abstain {
  color: #9b631f;
  background: rgba(170, 134, 82, 0.12);
}

.answer-body {
  padding-left: 30px;
}

.streaming-state {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 0;
  color: var(--ink-faint);
  font-size: 11px;
}

.streaming-state i {
  width: 6px;
  height: 6px;
  background: var(--cinnabar-soft);
  border-radius: 50%;
  animation: live-pulse 1s ease-in-out infinite;
}

.stream-cursor {
  display: inline-block;
  width: 2px;
  height: 14px;
  margin-left: 2px;
  vertical-align: -2px;
  background: var(--cinnabar);
  animation: cursor-blink 0.9s steps(2, start) infinite;
}

.stream-note {
  padding: 7px 10px;
  margin: 10px 0 0;
  color: var(--ink-faint);
  background: rgba(25, 36, 31, 0.035);
  border-left: 2px solid var(--line-strong);
  font-size: 10px;
  line-height: 1.7;
}

.stream-note.is-error {
  color: var(--cinnabar);
  background: rgba(159, 49, 40, 0.04);
  border-left-color: var(--cinnabar);
}

.clarify-box {
  padding: 11px 12px;
  margin-top: 12px;
  background: rgba(170, 134, 82, 0.07);
  border: 1px solid rgba(170, 134, 82, 0.24);
}

.clarify-label {
  margin: 0 0 8px;
  color: #8a5a1c;
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.03em;
}

.clarify-options {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.clarify-options button {
  padding: 5px 10px;
  color: var(--ink);
  background: var(--surface-strong);
  border: 1px solid rgba(170, 134, 82, 0.38);
  border-radius: 999px;
  font-size: 10px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    background-color 0.18s ease;
}

.clarify-options button:hover:not(:disabled) {
  color: var(--surface-strong);
  background: #9b631f;
}

.clarify-options button:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.clarify-input {
  display: flex;
  gap: 7px;
  align-items: center;
}

.warning-box {
  margin-top: 11px;
  color: var(--ink-faint);
  font-size: 9px;
}

.warning-box summary {
  cursor: pointer;
  letter-spacing: 0.04em;
}

.warning-box ul {
  padding-left: 16px;
  margin: 6px 0 0;
  line-height: 1.7;
}

.answer-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 14px;
  padding-top: 10px;
  margin-top: 12px;
  border-top: 1px solid var(--line);
}

.foot-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 9px;
  color: var(--ink-faint);
  font-size: 9px;
}

.foot-meta .status-tag {
  padding: 1px 6px;
  font-size: 8px;
}

.mode-chip {
  padding: 1px 6px;
  color: var(--ink-soft);
  background: rgba(25, 36, 31, 0.06);
  border-radius: 2px;
  font-family: Georgia, serif;
  font-size: 8px;
  font-weight: 700;
}

.foot-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.feedback-button {
  padding: 3px 8px;
  color: var(--ink-faint);
  background: transparent;
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 9px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    border-color 0.18s ease;
}

.feedback-button:hover:not(:disabled) {
  color: var(--cinnabar);
  border-color: var(--cinnabar-soft);
}

.feedback-button:disabled {
  cursor: wait;
  opacity: 0.5;
}

.feedback-done {
  color: var(--moss);
  font-size: 9px;
}

.thread-status {
  padding: 8px 0;
  margin: 0;
  color: var(--ink-faint);
  font-size: 10px;
  text-align: center;
}

.thread-status.is-error {
  color: var(--cinnabar);
}

.composer {
  flex: 0 0 auto;
  padding: 12px 18px 14px;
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
  padding: 11px 86px 11px 13px;
  background: var(--surface-strong);
  box-shadow: 0 0 0 1px var(--line) inset;
  font-size: 12px;
}

.send-button {
  position: absolute;
  right: 9px;
  bottom: 10px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 5px 9px;
  color: var(--surface-strong);
  background: var(--cinnabar);
  border: 0;
  border-radius: 2px;
  font-size: 10px;
  cursor: pointer;
  transition:
    background-color 0.18s ease,
    opacity 0.18s ease;
}

.send-button:hover:not(:disabled) {
  background: var(--cinnabar-deep);
}

.send-button:disabled {
  cursor: not-allowed;
  opacity: 0.35;
}

.send-button.is-stop {
  background: var(--ink);
}

.send-button i {
  font-size: 11px;
  font-style: normal;
}

.composer > p {
  margin: 6px 0 0;
  color: var(--ink-faint);
  font-size: 9px;
  text-align: center;
}

.sources {
  display: flex;
  flex-direction: column;
  background: rgba(245, 240, 230, 0.72);
}

.sources .panel-heading {
  flex: 0 0 auto;
}

.source-body {
  flex: 1;
  padding: 14px 13px;
  overflow: auto;
}

.drawer-scroll {
  height: 100%;
  padding: 14px;
  overflow: auto;
}

@keyframes live-pulse {
  0%,
  100% {
    opacity: 0.25;
  }
  50% {
    opacity: 1;
  }
}

@keyframes cursor-blink {
  0% {
    opacity: 1;
  }
  100% {
    opacity: 0;
  }
}

@media (max-width: 1320px) {
  .chat-frame {
    grid-template-columns: 220px minmax(0, 1fr);
  }

  .sources {
    display: none;
  }

  .mobile-tools {
    display: flex;
  }
}

@media (max-width: 900px) {
  .chat-frame {
    grid-template-columns: 1fr;
    height: auto;
    min-height: 600px;
  }

  .history {
    display: none;
  }

  .conversation {
    min-height: 620px;
  }

  .control-bar {
    gap: 10px 16px;
  }

  .mode-hint {
    width: 100%;
    order: 5;
  }
}

@media (max-width: 620px) {
  .control-group {
    flex: 1 1 140px;
  }

  .slot-select {
    width: 100%;
  }

  .control-group.is-mode {
    flex-basis: 100%;
  }

  .mode-switch {
    flex: 1;
  }

  .mode-button {
    flex: 1;
    justify-content: center;
  }

  .conversation-top {
    align-items: flex-start;
    flex-direction: column;
    gap: 5px;
  }

  .thread {
    padding: 15px 12px 20px;
  }

  .user-question {
    max-width: 92%;
  }

  .answer-body {
    padding-left: 0;
  }

  .composer {
    padding: 10px 12px 12px;
  }
}
</style>

<style>
.chat-drawer .el-drawer__body {
  padding: 0;
  overflow: hidden;
}

.chat-drawer .el-drawer__header {
  padding: 16px 18px 12px;
  margin-bottom: 0;
  color: var(--ink);
  border-bottom: 1px solid var(--line);
}

.chat-drawer .el-drawer__title {
  font-family: var(--font-display);
  font-size: 17px;
  color: var(--ink);
}
</style>
