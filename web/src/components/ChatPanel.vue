<script setup lang="ts">
import { nextTick, reactive, ref } from 'vue'
import { errorMessage, plainText, streamSSE } from '../api'
import type { ChatMessage, ChatRole, Citation, ConflictItem, SseEvent } from '../types'
import ConflictBox from './ConflictBox.vue'
import ReportCard from './ReportCard.vue'

interface UiMessage {
  id: number
  role: 'user' | 'assistant'
  text: string
  thinking: boolean
  conflicts: ConflictItem[]
  citations: Citation[]
  reportQuestion?: string
}

const props = defineProps<{ role: ChatRole }>()

const msgsEl = ref<HTMLElement | null>(null)
const messages = ref<UiMessage[]>([])
const history = ref<ChatMessage[]>([])
const question = ref('')
const busy = ref(false)
const error = ref('')
const activeCitation = ref<Citation | null>(null)
let nextId = 1
// 与后端 chat.py 的历史窗口保持一致（history[-6:]）：多发没用，还会撞 max_messages
const MAX_HISTORY_MESSAGES = 6

function scheduleScroll(): void {
  void nextTick(() => {
    const container = msgsEl.value
    if (container) container.scrollTop = container.scrollHeight
  })
}

function addUser(text: string): void {
  messages.value.push(reactive<UiMessage>({
    id: nextId++,
    role: 'user',
    text,
    thinking: false,
    conflicts: [],
    citations: [],
  }))
  scheduleScroll()
}

function addAssistant(): UiMessage {
  const message = reactive<UiMessage>({
    id: nextId++,
    role: 'assistant',
    text: '',
    thinking: true,
    conflicts: [],
    citations: [],
  })
  messages.value.push(message)
  scheduleScroll()
  return message
}

function asConflicts(items: unknown): ConflictItem[] {
  return Array.isArray(items) ? (items as ConflictItem[]) : []
}

function asCitations(items: unknown): Citation[] {
  return Array.isArray(items) ? (items as Citation[]) : []
}

function citationLabel(citation: Citation): string {
  return `《${citation.doc_name}》${citation.item_no || citation.section_path || ''}`
}

async function send(): Promise<void> {
  const text = question.value.trim()
  if (!text || busy.value) return

  busy.value = true
  error.value = ''
  question.value = ''
  addUser(text)

  const slot = addAssistant()
  // 后端只取最近 6 条历史（chat.py 里 history[-6:]），整段发上去只会撞 max_messages。
  // 这里按同样的窗口裁剪，既不多传，也不会因为聊得久了被 413 卡死。
  const outgoing = history.value
    .slice(-MAX_HISTORY_MESSAGES)
    .concat([{ role: 'user', content: text }])
  let answerText = ''
  let redirected = false

  const failSlot = (message: string): void => {
    error.value = message
    slot.thinking = false
    if (!slot.text) slot.text = '（本次请求失败，可重新发送）'
  }

  const onEvent = (event: SseEvent): void => {
    if (event.type === 'token') {
      answerText += event.text || ''
      slot.thinking = false
      slot.text = answerText
    } else if (event.type === 'conflict') {
      slot.conflicts = asConflicts(event.items)
    } else if (event.type === 'citation') {
      slot.citations = asCitations(event.items)
    } else if (event.type === 'redirect') {
      redirected = true
      slot.thinking = false
      slot.text = '正在为你生成月报，完成后会请你审批…'
      slot.citations = []
      slot.reportQuestion = event.question || text
    } else if (event.type === 'error') {
      failSlot(event.message || '服务异常')
    }
    scheduleScroll()
  }

  try {
    await streamSSE('/api/chat', { messages: outgoing, role: props.role }, onEvent)
  } catch (err) {
    failSlot(errorMessage(err))
  } finally {
    busy.value = false
    if (answerText && !redirected) {
      history.value.push(
        { role: 'user', content: text },
        { role: 'assistant', content: answerText },
      )
    }
    scheduleScroll()
  }
}
</script>

<template>
  <div class="card">
    <div ref="msgsEl" class="msgs">
      <div v-if="messages.length === 0" id="empty-tip" class="hint">
        试试：<br />
        · 里表温差限值是多少<br />
        · 3号坝段最近浇筑了多少方<br />
        · 生成2026年11月3号坝段混凝土质量月报
      </div>

      <div v-for="message in messages" :key="message.id" class="msg" :class="message.role">
        <div class="avatar">{{ message.role === 'user' ? '我' : 'AI' }}</div>
        <div class="bubble">
          <template v-if="message.role === 'assistant'">
            <ConflictBox :items="message.conflicts" />

            <div :class="{ thinking: message.thinking }">{{ plainText(message.text) }}</div>

            <div v-if="message.citations.length" class="cite">
              <span class="hint">引用条文（点击查看）</span>
              <button
                v-for="(citation, index) in message.citations"
                :key="index"
                type="button"
                class="cite-chip"
                @click="activeCitation = citation"
              >{{ citationLabel(citation) }}</button>
            </div>

            <ReportCard
              v-if="message.reportQuestion"
              :question="message.reportQuestion"
              @painted="message.text = ''"
            />
          </template>
          <template v-else>{{ message.text }}</template>
        </div>
      </div>
    </div>

    <div class="composer">
      <textarea
        v-model="question"
        rows="2"
        placeholder="输入问题，Enter 发送（Shift+Enter 换行）"
        @keydown.enter.exact.prevent="send"
      />
      <button class="primary" :disabled="busy" @click="send">发送</button>
    </div>
    <div v-if="error" class="err">{{ error }}</div>

    <div v-if="activeCitation" class="modal-backdrop" @click.self="activeCitation = null">
      <div class="citation-modal">
        <div class="modal-head">
          <b>条文原文</b>
          <button type="button" class="ghost" @click="activeCitation = null">关闭</button>
        </div>
        <div class="modal-title">{{ citationLabel(activeCitation) }}</div>
        <div class="modal-body">{{ activeCitation.text || '（暂无条文原文）' }}</div>
        <div class="hint">以上为检索命中的条文摘录，可在回答中按出处核对。</div>
      </div>
    </div>
  </div>
</template>
