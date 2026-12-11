<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { errorMessage, exportReport, postJson } from '../api'
import type { ReportState } from '../types'
import ConflictBox from './ConflictBox.vue'
import MarkdownLite from './MarkdownLite.vue'

const props = defineProps<{ question: string }>()
const emit = defineEmits<{ (event: 'painted'): void }>()

const data = ref<ReportState | null>(null)
const error = ref('')
const comment = ref('')
const busy = ref(false)
const pending = ref<'' | 'approve' | 'reject'>('')
const exporting = ref(false)

const threadId = computed(() => data.value?.thread_id || '')
const waiting = computed(() => data.value?.status === 'waiting_approval')
const done = computed(() => data.value?.status === 'ok')
const badgeClass = computed(() => [
  'badge',
  done.value ? 'ok' : (waiting.value ? '' : 'muted'),
])
const badgeText = computed(() => {
  if (error.value && !data.value) return '生成失败'
  if (!data.value) return '生成中'
  if (waiting.value) {
    const round = data.value.approval?.round || 1
    return '待审批' + (round > 1 ? `（第 ${round} 轮）` : '')
  }
  if (done.value) return '已完成'
  if (data.value.status === 'degraded') return '已降级（数字溯源未通过）'
  return data.value.status || '处理中'
})
const metaText = computed(() => {
  const current = data.value
  if (!current) return '正在查询依据和数据，起草月报后请你审批'
  let text = `数据事实 ${current.facts_count || 0} 条 · 引用条文 ${(current.citations || []).length} 条 · 工具调用 ${(current.tool_calls || []).length} 次`
  const verify = current.verify
  if (verify && verify.status) {
    text += ` · 校验：${verify.status === 'pass' ? '通过' : '存在未溯源数字'}（核对 ${verify.checked || 0} 个数字）`
  }
  return text
})
const issues = computed(() => data.value?.verify?.issues || [])
const draftText = computed(() => data.value?.approval?.draft || data.value?.draft || '')

async function decide(approved: boolean): Promise<void> {
  if (!approved && !comment.value.trim()) {
    error.value = '打回时请填写意见'
    return
  }
  busy.value = true
  pending.value = approved ? 'approve' : 'reject'
  error.value = ''
  try {
    data.value = await postJson<ReportState>('/api/report/approve', {
      thread_id: threadId.value,
      approved,
      comment: comment.value.trim(),
    })
  } catch (err) {
    error.value = errorMessage(err, '审批失败')
  } finally {
    busy.value = false
    pending.value = ''
  }
}

async function download(): Promise<void> {
  exporting.value = true
  error.value = ''
  try {
    await exportReport(threadId.value)
  } catch (err) {
    error.value = errorMessage(err, '导出失败')
  } finally {
    exporting.value = false
  }
}

onMounted(async () => {
  try {
    data.value = await postJson<ReportState>('/api/report', { question: props.question })
    emit('painted')
  } catch (err) {
    error.value = errorMessage(err, '生成失败')
  }
})
</script>

<template>
  <div class="report-card">
    <div class="rc-head">
      <span :class="badgeClass">{{ badgeText }}</span>
      <span class="hint">{{ metaText }}</span>
    </div>

    <ConflictBox :items="data?.conflicts" />

    <div v-if="issues.length" class="conflict">
      <b>数字溯源未通过 {{ issues.length }} 处：</b>
      <div v-for="(issue, index) in issues.slice(0, 5)" :key="index" class="row">
        · {{ issue.number }} —— {{ (issue.context || '').slice(0, 60) }}
      </div>
    </div>

    <div v-if="draftText" class="draft"><MarkdownLite :source="draftText" /></div>

    <div v-if="waiting">
      <textarea v-model="comment" rows="2" placeholder="审批意见（打回时必填，报告会按意见重写）" />
      <div class="row-actions">
        <button class="ghost" :disabled="busy" @click="decide(false)">
          {{ pending === 'reject' ? '重写中…' : '打回重写' }}
        </button>
        <button class="primary" :disabled="busy" @click="decide(true)">
          {{ pending === 'approve' ? '校验中…' : '通过并校验' }}
        </button>
      </div>
    </div>

    <div v-if="error" class="err">{{ error }}</div>

    <div class="rc-actions" :style="{ display: done && threadId ? 'flex' : 'none' }">
      <button class="ghost" :disabled="exporting" @click="download">
        {{ exporting ? '导出中…' : '导出 Word' }}
      </button>
    </div>
  </div>
</template>
