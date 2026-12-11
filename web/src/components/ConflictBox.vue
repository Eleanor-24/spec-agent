<script setup lang="ts">
import type { ConflictItem } from '../types'

defineProps<{ items?: ConflictItem[] }>()

function formatValues(item: ConflictItem): string {
  return (item.values || [])
    .map((value) =>
      `${value.value}《${value.doc_name}》${value.item_no ? ' ' + value.item_no + '条' : ''}`)
    .join(' ／ ')
}
</script>

<template>
  <div v-if="items && items.length" class="conflict">
    <b>规范差异提示</b>
    <div v-for="(item, index) in items" :key="index" class="row">
      · {{ item.metric }}：{{ formatValues(item) }}
    </div>
  </div>
</template>
