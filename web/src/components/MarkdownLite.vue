<script setup lang="ts">
import { computed } from 'vue'
import { parseMarkdown, type MdBlock } from '../markdown'

const props = defineProps<{ source: string }>()

const blocks = computed<MdBlock[]>(() => parseMarkdown(props.source || ''))

function headingClass(level: number): string {
  return `md-h md-h${Math.min(level, 4)}`
}
</script>

<template>
  <div class="md">
    <template v-for="(block, index) in blocks" :key="index">
      <div v-if="block.kind === 'heading'" :class="headingClass(block.level)">
        {{ block.text }}
      </div>

      <ul v-else-if="block.kind === 'list'" class="md-list">
        <li v-for="(item, i) in block.items" :key="i">{{ item }}</li>
      </ul>

      <table v-else-if="block.kind === 'table'" class="md-table">
        <thead>
          <tr>
            <th v-for="(cell, i) in block.header" :key="i">{{ cell }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row, r) in block.rows" :key="r">
            <td v-for="(cell, c) in row" :key="c">{{ cell }}</td>
          </tr>
        </tbody>
      </table>

      <p v-else class="md-p">{{ block.text }}</p>
    </template>
  </div>
</template>
