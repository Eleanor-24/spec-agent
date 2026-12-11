<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { errorMessage } from '../api'
import type { StatsPayload } from '../types'

const stats = ref<StatsPayload | null>(null)
const error = ref('')

const cards = computed(() => {
  const current = stats.value
  if (!current) return []
  return [
    { value: `${current.knowledge.documents} / ${current.knowledge.chunks}`, label: '文档 / 条文块' },
    { value: String(current.usage.last_24h.calls), label: '近 24h 调用' },
    { value: `¥${current.usage.last_24h.cost_yuan}`, label: '近 24h 成本' },
    {
      value: `${Math.round((current.quality.history.verify_pass_rate || 0) * 100)}%`,
      label: '数字溯源通过率',
    },
    {
      value: `${Math.round(((current.cache && current.cache.hit_rate) || 0) * 100)}%`,
      label: '缓存命中率',
    },
  ]
})

const stages = computed(() => stats.value?.usage.by_stage || [])
const tools = computed(() => stats.value?.tools.by_tool || [])
const stageMax = computed(() =>
  Math.max(...stages.value.map((item) => item.cost_yuan), 0.0001))
const toolMax = computed(() =>
  Math.max(...tools.value.map((item) => item.calls), 1))

function barWidth(value: number, max: number): string {
  return `${Math.max(2, (value / max) * 100)}%`
}

onMounted(async () => {
  try {
    const resp = await fetch('/api/stats')
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
    stats.value = (await resp.json()) as StatsPayload
  } catch (err) {
    error.value = errorMessage(err, '用量加载失败')
  }
})
</script>

<template>
  <div class="card">
    <div v-if="!stats && !error" class="hint">加载中…</div>
    <div class="cards">
      <div v-for="(item, index) in cards" :key="index" class="metric">
        <div class="v">{{ item.value }}</div>
        <div class="l">{{ item.label }}</div>
      </div>
    </div>

    <h3 style="font-size:13px;margin:0 0 10px">成本构成（按阶段）</h3>
    <div id="stat-stages">
      <div v-for="item in stages" :key="item.stage" class="bar">
        <span class="lb">{{ item.stage }}</span>
        <span class="tk"><span class="fl" :style="{ width: barWidth(item.cost_yuan, stageMax) }" /></span>
        <span class="vl">¥{{ item.cost_yuan.toFixed(4) }}</span>
      </div>
    </div>

    <h3 style="font-size:13px;margin:16px 0 10px">工具调用分布</h3>
    <div id="stat-tools">
      <div v-for="item in tools" :key="item.tool" class="bar">
        <span class="lb">{{ item.tool }}</span>
        <span class="tk"><span class="fl" :style="{ width: barWidth(item.calls, toolMax) }" /></span>
        <span class="vl">{{ item.calls }}</span>
      </div>
    </div>

    <div v-if="error" class="err">{{ error }}</div>
  </div>
</template>
