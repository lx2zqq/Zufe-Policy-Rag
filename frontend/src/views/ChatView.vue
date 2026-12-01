<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'

import type { QaMode, QaSessionSummary } from '@/api/qa'
import AgentTracePanel from '@/components/AgentTracePanel.vue'
import ChatComposer from '@/components/ChatComposer.vue'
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

const auth = useAuthStore()
const chat = useChatStore()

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
]

const clarificationSlotLabels: Record<string, string> = {
  grade: '年级',
  student_type: '学生类别',
  topic: '事项',
}

const draft = ref('')
const threadRef = ref<HTMLElement | null>(null)
const sessionDrawer = ref(false)
const sourcePanelOpen = ref(false)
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
    return '新对话'
  }
  return (
    chat.sessions.find((session) => session.id === chat.currentSessionId)?.title ??
    '历史会话'
  )
})

watch(
  () => lastAssistantId.value,
  (id) => {
    selectedAssistantId.value = id
    activeCitationIndex.value = null
  },
  { immediate: true },
)

watch(
  () => sourceCitations.value.length,
  (count) => {
    if (!count) {
      sourcePanelOpen.value = false
      activeCitationIndex.value = null
      return
    }
    // 窄屏不自动覆盖阅读区，用户点击 [n] 或“原文依据”时再展开。
    if (window.matchMedia('(min-width: 1101px)').matches) {
      sourcePanelOpen.value = true
    }
  },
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
    const last = chat.messages[chat.messages.length - 1]
    if (last?.status === 'streaming') {
      scrollToBottom(true)
    }
  },
)

watch(
  () => chat.messages[chat.messages.length - 1]?.status,
  (status, previous) => {
    if (status === 'complete' && previous === 'streaming' && stickToBottom.value) {
      scrollToLatestAnswer()
    }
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

function scrollToLatestAnswer(behavior: ScrollBehavior = 'smooth'): void {
  void nextTick(() => {
    const rows = threadRef.value?.querySelectorAll<HTMLElement>('.assistant-row')
    const last = rows?.[rows.length - 1]
    last?.scrollIntoView({ behavior, block: 'start' })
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

function updateDraft(value: string): void {
  draft.value = value
}

function updateGrade(value: string): void {
  chat.grade = value
}

function updateStudentType(value: string): void {
  chat.studentType = value
}

function updateMode(value: QaMode): void {
  chat.setMode(value)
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
}

function useExample(prompt: string): void {
  if (chat.streaming) {
    return
  }
  stickToBottom.value = true
  void chat.send(prompt)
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
  sourcePanelOpen.value = true
}

function selectCitationFromPanel(index: number): void {
  activeCitationIndex.value = index
}

function openSourcePanel(): void {
  if (sourceCitations.value.length) {
    sourcePanelOpen.value = true
  }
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
  return slot ? clarificationSlotLabels[slot] ?? slot : '信息'
}

async function chooseClarification(message: ChatMessage, option: string): Promise<void> {
  if (chat.streaming) {
    return
  }
  delete clarifyInputs[message.localId]
  stickToBottom.value = true
  await chat.answerClarification(message, option)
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
  sourcePanelOpen.value = false
  await nextTick()
}

async function openSession(sessionId: number): Promise<void> {
  sessionDrawer.value = false
  await chat.openSession(sessionId)
  stickToBottom.value = true
  scrollToLatestAnswer('auto')
}

async function removeSession(session: QaSessionSummary): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除会话「${session.title}」及其全部问答记录？`,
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

function tokenTitle(message: ChatMessage): string {
  return `Token ↑ ${formatTokenCount(message.promptTokens)} · ↓ ${formatTokenCount(message.completionTokens)}`
}
</script>

<template>
  <section class="chat-page">
    <header class="chat-topbar">
      <div class="topbar-left">
        <button
          class="icon-button"
          type="button"
          title="历史会话"
          aria-label="历史会话"
          @click="sessionDrawer = true"
        >
          <svg viewBox="0 0 20 20" aria-hidden="true">
            <path
              d="M10 5.2V10l3.1 1.9M3.2 10a6.8 6.8 0 1 0 1.6-4.4"
              fill="none"
              stroke="currentColor"
              stroke-linecap="round"
              stroke-width="1.4"
            />
            <path d="M3 3.2v3.3h3.3" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
          </svg>
        </button>
        <button
          class="icon-button"
          type="button"
          title="新对话"
          aria-label="新对话"
          @click="createSession"
        >
          <svg viewBox="0 0 20 20" aria-hidden="true">
            <path d="M10 4.5v11M4.5 10h11" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.4" />
          </svg>
        </button>
        <span v-if="chat.messages.length" class="topbar-session">{{ activeSessionTitle }}</span>
      </div>

      <div class="topbar-right">
        <span v-if="chat.streaming" class="topbar-live">
          <i aria-hidden="true"></i>
          生成中
        </span>
      </div>
    </header>

    <div class="chat-layout">
      <main class="chat-main">
        <div
          ref="threadRef"
          class="chat-scroll"
          :class="{ 'is-empty': !chat.messages.length }"
          @scroll="handleThreadScroll"
        >
          <div v-if="!chat.messages.length" class="empty-state">
            <h1>有什么浙财政策想查？</h1>

            <ChatComposer
              class="empty-composer"
              :model-value="draft"
              :grade="chat.grade"
              :student-type="chat.studentType"
              :mode="chat.mode"
              :streaming="chat.streaming"
              :grades="gradeOptions"
              :student-types="studentTypes"
              large
              @update:model-value="updateDraft"
              @update:grade="updateGrade"
              @update:student-type="updateStudentType"
              @update:mode="updateMode"
              @send="sendQuestion"
              @stop="chat.stop"
            />

            <div class="example-list">
              <button
                v-for="prompt in examplePrompts"
                :key="prompt"
                type="button"
                :disabled="chat.streaming"
                @click="useExample(prompt)"
              >
                {{ prompt }}
              </button>
            </div>
          </div>

          <div v-else class="conversation">
            <div
              v-for="message in chat.messages"
              :key="message.localId"
              class="turn"
              :class="`is-${message.role}`"
            >
              <template v-if="message.role === 'user'">
                <p class="user-text">{{ message.content }}</p>
              </template>

              <template v-else>
                <div
                  class="assistant-row"
                  @click="selectMessage(message)"
                >
                  <span class="assistant-mark" aria-hidden="true">浙</span>
                  <div class="assistant-main">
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

                    <RichAnswer
                      v-if="message.content"
                      :content="message.content"
                      :citations="message.citations"
                      @cite="handleCite(message, $event)"
                    />

                    <div
                      v-if="message.status === 'streaming' && !message.content"
                      class="streaming-line"
                    >
                      <i aria-hidden="true"></i>
                      正在检索…
                    </div>
                    <span
                      v-if="message.status === 'streaming' && message.content"
                      class="stream-cursor"
                      aria-hidden="true"
                    ></span>

                    <p v-if="message.status === 'aborted'" class="stream-note">
                      已停止生成。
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
                      <span class="clarify-label">
                        补充{{ clarificationLabel(message) }}
                      </span>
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

                    <details v-if="message.warnings.length" class="warning-note">
                      <summary>提示 {{ message.warnings.length }}</summary>
                      <ul>
                        <li v-for="(warning, warningIndex) in message.warnings" :key="warningIndex">
                          {{ warning }}
                        </li>
                      </ul>
                    </details>

                    <footer v-if="message.status === 'complete'" class="answer-foot">
                      <div class="answer-meta">
                        <span :title="tokenTitle(message)">
                          {{ formatLatency(message.latencyMs) }}
                        </span>
                        <span v-if="message.hasVersionConflict" class="meta-warn">
                          版本冲突
                        </span>
                        <span v-if="message.isAbstained" class="meta-muted">已拒答</span>
                        <span v-if="message.degraded" class="meta-muted">降级</span>
                      </div>

                      <div class="answer-actions">
                        <button
                          v-if="message.citations.length"
                          type="button"
                          class="text-action"
                          @click.stop="openSourcePanel"
                        >
                          原文依据 {{ message.citations.length }}
                        </button>
                        <span v-if="message.feedback" class="feedback-done">
                          {{ RATING_LABELS[message.feedback] }}
                        </span>
                        <template v-else-if="message.recordId">
                          <button
                            type="button"
                            class="text-action"
                            :disabled="helpfulSubmittingId === message.localId"
                            @click.stop="submitHelpful(message)"
                          >
                            有用
                          </button>
                          <button
                            type="button"
                            class="text-action"
                            @click.stop="openFeedback(message)"
                          >
                            无用
                          </button>
                        </template>
                      </div>
                    </footer>
                  </div>
                </div>
              </template>
            </div>

            <p v-if="chat.sessionLoading" class="thread-status">载入中…</p>
            <p v-if="chat.sessionError" class="thread-status is-error">
              {{ chat.sessionError }}
            </p>
            <div class="scroll-tail" aria-hidden="true"></div>
          </div>
        </div>

        <div v-if="chat.messages.length" class="composer-dock">
          <div class="composer-wrap">
            <ChatComposer
              :model-value="draft"
              :grade="chat.grade"
              :student-type="chat.studentType"
              :mode="chat.mode"
              :streaming="chat.streaming"
              :grades="gradeOptions"
              :student-types="studentTypes"
              @update:model-value="updateDraft"
              @update:grade="updateGrade"
              @update:student-type="updateStudentType"
              @update:mode="updateMode"
              @send="sendQuestion"
              @stop="chat.stop"
            />
          </div>
        </div>
      </main>

      <aside
        class="source-panel"
        :class="{ open: sourcePanelOpen && sourceCitations.length > 0 }"
        aria-label="原文依据"
      >
        <header class="source-panel-head">
          <span>原文依据 · {{ sourceCitations.length }}</span>
          <button
            type="button"
            class="close-button"
            title="收起"
            aria-label="收起原文依据"
            @click="sourcePanelOpen = false"
          >
            <svg viewBox="0 0 12 12" aria-hidden="true">
              <path d="m3 3 6 6M9 3 3 9" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.2" />
            </svg>
          </button>
        </header>
        <div class="source-panel-body">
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
      size="320px"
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
        @close="sessionDrawer = false"
      />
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
  height: calc(100vh - var(--nav-height));
  overflow: hidden;
  background: var(--surface);
}

.chat-topbar {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  height: 48px;
  padding: 0 14px 0 10px;
}

.topbar-left,
.topbar-right {
  display: flex;
  gap: 4px;
  align-items: center;
  min-width: 0;
}

.icon-button {
  display: grid;
  width: 34px;
  height: 34px;
  padding: 0;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 9px;
  cursor: pointer;
  place-items: center;
  transition:
    color 0.18s ease,
    background-color 0.18s ease;
}

.icon-button:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.icon-button svg {
  width: 17px;
  height: 17px;
}

.topbar-session {
  max-width: 280px;
  margin-left: 6px;
  overflow: hidden;
  color: var(--ink-faint);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.topbar-live {
  display: inline-flex;
  gap: 6px;
  align-items: center;
  color: var(--ink-faint);
  font-size: 11px;
}

.topbar-live i {
  width: 5px;
  height: 5px;
  background: var(--indigo);
  border-radius: 50%;
  animation: live-pulse 1s ease-in-out infinite;
}

.chat-layout {
  display: flex;
  flex: 1;
  min-height: 0;
}

.chat-main {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.chat-scroll {
  flex: 1;
  padding: 6px clamp(16px, 3vw, 32px) 34px;
  overflow-y: auto;
}

.chat-scroll.is-empty {
  display: flex;
  padding-bottom: 8vh;
}

.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  width: 100%;
  max-width: 760px;
  margin: auto;
  padding: 0 4px;
}

.empty-state h1 {
  margin: 0 0 22px;
  color: var(--ink);
  font-size: clamp(24px, 2.3vw, 30px);
  font-weight: 500;
  letter-spacing: -0.025em;
  text-align: center;
}

.empty-composer {
  width: 100%;
}

.example-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  justify-content: center;
  width: 100%;
  margin-top: 16px;
}

.example-list button {
  max-width: 100%;
  padding: 6px 12px;
  overflow: hidden;
  color: var(--ink-faint);
  text-overflow: ellipsis;
  white-space: nowrap;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 999px;
  font-size: 12px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    border-color 0.18s ease,
    background-color 0.18s ease;
}

.example-list button:hover:not(:disabled) {
  color: var(--indigo);
  background: var(--indigo-faint);
  border-color: rgba(30, 58, 95, 0.22);
}

.example-list button:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.conversation {
  width: 100%;
  max-width: 760px;
  padding: 18px 0 4px;
  margin: 0 auto;
}

.turn + .turn {
  margin-top: 28px;
}

.turn.is-user {
  display: flex;
  justify-content: flex-end;
}

.user-text {
  max-width: 85%;
  padding: 9px 14px;
  margin: 0;
  color: var(--ink);
  background: #f1f3f5;
  border-radius: 18px 18px 4px 18px;
  font-size: 15px;
  line-height: 1.7;
  white-space: pre-wrap;
}

.assistant-row {
  display: flex;
  gap: 12px;
  align-items: flex-start;
}

.assistant-mark {
  display: grid;
  flex: 0 0 auto;
  width: 23px;
  height: 23px;
  margin-top: 3px;
  color: #fff;
  background: var(--indigo);
  border-radius: 7px;
  font-size: 10px;
  font-weight: 600;
  place-items: center;
}

.assistant-main {
  flex: 1;
  min-width: 0;
}

.streaming-line {
  display: flex;
  gap: 8px;
  align-items: center;
  padding: 4px 0;
  color: var(--ink-faint);
  font-size: 13px;
}

.streaming-line i {
  width: 6px;
  height: 6px;
  background: var(--indigo);
  border-radius: 50%;
  animation: live-pulse 1s ease-in-out infinite;
}

.stream-cursor {
  display: inline-block;
  width: 2px;
  height: 14px;
  margin-left: 2px;
  vertical-align: -2px;
  background: var(--indigo);
  animation: cursor-blink 0.9s steps(2, start) infinite;
}

.stream-note {
  padding: 7px 10px;
  margin: 12px 0 0;
  color: var(--ink-faint);
  background: var(--surface-muted);
  border-radius: 8px;
  font-size: 12px;
}

.stream-note.is-error {
  color: var(--cinnabar);
  background: var(--cinnabar-faint);
}

.clarify-box {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  padding: 10px 12px;
  margin-top: 14px;
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.clarify-label {
  color: var(--ink-faint);
  font-size: 12px;
}

.clarify-options {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.clarify-options button {
  padding: 4px 10px;
  color: var(--ink-soft);
  background: var(--surface-muted);
  border: 1px solid transparent;
  border-radius: 999px;
  font-size: 12px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    background-color 0.18s ease;
}

.clarify-options button:hover:not(:disabled) {
  color: var(--indigo);
  background: var(--indigo-soft);
}

.clarify-options button:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.clarify-input {
  display: flex;
  flex: 1;
  gap: 6px;
  align-items: center;
  min-width: 220px;
}

.warning-note {
  margin-top: 12px;
  color: var(--ink-faint);
  font-size: 11px;
}

.warning-note summary {
  cursor: pointer;
}

.warning-note ul {
  padding-left: 17px;
  margin: 6px 0 0;
  line-height: 1.7;
}

.answer-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
  padding-top: 9px;
  margin-top: 10px;
}

.answer-meta,
.answer-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
}

.answer-meta {
  color: var(--ink-muted);
  font-size: 11px;
}

.meta-warn {
  color: var(--cinnabar);
}

.meta-muted {
  color: var(--ink-muted);
}

.answer-actions {
  gap: 2px;
}

.text-action {
  padding: 3px 6px;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 6px;
  font-size: 11px;
  cursor: pointer;
  transition:
    color 0.18s ease,
    background-color 0.18s ease;
}

.text-action:hover:not(:disabled) {
  color: var(--indigo);
  background: var(--indigo-faint);
}

.text-action:disabled {
  cursor: wait;
  opacity: 0.5;
}

.feedback-done {
  padding: 3px 4px;
  color: var(--ink-muted);
  font-size: 11px;
}

.thread-status {
  padding: 10px 0;
  margin: 0;
  color: var(--ink-faint);
  font-size: 12px;
  text-align: center;
}

.thread-status.is-error {
  color: var(--cinnabar);
}

.scroll-tail {
  height: 12px;
}

.composer-dock {
  flex: 0 0 auto;
  padding: 8px clamp(16px, 3vw, 32px) 18px;
  background: linear-gradient(180deg, rgba(255, 255, 255, 0) 0%, var(--surface) 32%);
}

.composer-wrap {
  max-width: 760px;
  margin: 0 auto;
}

.source-panel {
  display: flex;
  flex: 0 0 0;
  flex-direction: column;
  width: 0;
  min-height: 0;
  overflow: hidden;
  background: var(--surface);
  border-left: 1px solid transparent;
  opacity: 0;
  transition:
    flex-basis 0.25s ease,
    width 0.25s ease,
    opacity 0.2s ease;
}

.source-panel.open {
  flex-basis: 360px;
  width: 360px;
  border-left-color: var(--line);
  opacity: 1;
}

.source-panel-head {
  display: flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: space-between;
  padding: 16px 14px 11px 16px;
  color: var(--ink);
  border-bottom: 1px solid var(--line);
  font-size: 13px;
  font-weight: 600;
}

.close-button {
  display: grid;
  width: 26px;
  height: 26px;
  padding: 0;
  color: var(--ink-faint);
  background: transparent;
  border: 0;
  border-radius: 7px;
  cursor: pointer;
  place-items: center;
}

.close-button:hover {
  color: var(--ink);
  background: var(--surface-muted);
}

.close-button svg {
  width: 10px;
  height: 10px;
}

.source-panel-body {
  flex: 1;
  padding: 12px;
  overflow-y: auto;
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

@media (max-width: 1100px) {
  .source-panel {
    position: fixed;
    top: var(--nav-height);
    right: 0;
    bottom: 0;
    z-index: 40;
    flex-basis: auto;
    width: min(360px, 92vw);
    border-left: 1px solid var(--line);
    box-shadow: var(--shadow-pop);
    opacity: 0;
    pointer-events: none;
    transform: translateX(100%);
    transition:
      transform 0.25s ease,
      opacity 0.2s ease;
  }

  .source-panel.open {
    width: min(360px, 92vw);
    opacity: 1;
    pointer-events: auto;
    transform: translateX(0);
  }
}

@media (max-width: 760px) {
  .chat-topbar {
    height: 44px;
    padding: 0 8px;
  }

  .topbar-session {
    max-width: 150px;
  }

  .chat-scroll {
    padding: 4px 14px 28px;
  }

  .empty-state h1 {
    margin-bottom: 18px;
    font-size: 23px;
  }

  .example-list {
    gap: 6px;
    justify-content: flex-start;
  }

  .example-list button {
    max-width: 100%;
    padding: 6px 10px;
    font-size: 11px;
  }

  .conversation {
    padding-top: 12px;
  }

  .turn + .turn {
    margin-top: 24px;
  }

  .user-text {
    max-width: 92%;
    font-size: 14px;
  }

  .assistant-row {
    gap: 9px;
  }

  .assistant-mark {
    width: 21px;
    height: 21px;
    border-radius: 6px;
    font-size: 9px;
  }

  .composer-dock {
    padding: 6px 12px 12px;
  }

  .answer-foot {
    align-items: flex-start;
    flex-direction: column;
  }

  .clarify-input {
    min-width: 100%;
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
  color: var(--ink);
  font-family: var(--font-sans);
  font-size: 15px;
  font-weight: 600;
}
</style>
