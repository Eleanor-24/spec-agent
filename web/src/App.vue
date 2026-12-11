<script setup lang="ts">
import { ref } from 'vue'
import ChatPanel from './components/ChatPanel.vue'
import StatsPanel from './components/StatsPanel.vue'
import type { ChatRole } from './types'

const tab = ref<'chat' | 'stats'>('chat')
const role = ref<ChatRole>('default')
</script>

<template>
  <div class="app">
    <header>
      <div>
        <h1>spec-agent <span class="tag">RAG · AGENT</span></h1>
        <p>条文级检索 · 数字溯源 · 跨规范冲突提示 · 月报生成与审批</p>
      </div>
      <div class="role-picker">
        <label for="role">回答角色</label>
        <select id="role" v-model="role">
          <option value="default">标准助手</option>
          <option value="engineer">质量工程师</option>
          <option value="auditor">质量审计员</option>
          <option value="concise">极简模式</option>
        </select>
      </div>
    </header>

    <div class="tabs">
      <button class="tab" :class="{ active: tab === 'chat' }" @click="tab = 'chat'">对话</button>
      <button class="tab" :class="{ active: tab === 'stats' }" @click="tab = 'stats'">用量</button>
    </div>

    <section class="panel" :class="{ active: tab === 'chat' }" v-show="tab === 'chat'">
      <ChatPanel :role="role" />
    </section>
    <section class="panel" :class="{ active: tab === 'stats' }" v-show="tab === 'stats'">
      <StatsPanel v-if="tab === 'stats'" />
    </section>
  </div>
</template>
