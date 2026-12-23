<!--
  SessionPanel.vue

  Shown above the game when the page was opened with ?user=<id>&session=<code>.
  Displays the study session (code, collaboration mode, who is playing) and the
  goal words with their progress. Agents get their own list, where players can
  type a goal for each one. Also reports join and combine errors.
-->

<script setup lang="ts">
import {computed} from 'vue'
import {storeToRefs} from 'pinia'
import AgentRow from '@/components/AgentRow.vue'
import {useSessionStore} from '@/stores/useSessionStore'
import {useUserStore} from '@/stores/useUserStore'

const sessionStore = useSessionStore()
const {session, members, goal, error, joining, active, allGoalsFound} = storeToRefs(sessionStore)
const {username, sessionCode} = storeToRefs(useUserStore())

const modeLabel = computed(() => {
  if (!session.value?.sharedPool) return 'Everyone has their own words'
  return 'Shared word pool'
      + (session.value.sharedCanvas ? ' + canvas' : '')
      + (session.value.chatEnabled ? ' + chat' : '')
})

const humans = computed(() => members.value.filter(m => m.actorType === 'human'))
const agents = computed(() => members.value.filter(m => m.actorType === 'agent'))

const foundCount = computed(() => goal.value.filter(g => g.found).length)
</script>

<template>
  <section class="mb-3 bg-white shadow border border-gray-200 rounded-lg px-4 py-3" data-testid="session-panel">
    <p v-if="joining" class="text-gray-500">Joining session <strong>{{ sessionCode }}</strong>…</p>

    <div v-else-if="!active" class="text-red-700" role="alert">
      <p class="font-semibold">Could not join session “{{ sessionCode }}”.</p>
      <p class="text-sm">{{ error ?? 'Unknown error' }}. You are playing on your own; ask the researcher for a new link.</p>
    </div>

    <template v-else>
      <div class="flex flex-wrap items-center gap-x-4 gap-y-2">
        <span class="font-semibold">
          Session <span class="text-lime-700">{{ session?.code }}</span>
        </span>
        <span class="text-sm text-gray-600">{{ modeLabel }}</span>

        <span v-if="!session?.sharedPool" class="text-sm text-gray-500" data-testid="session-members">
          {{ members.length }} {{ members.length === 1 ? 'player' : 'players' }} in this session
        </span>
        <ul v-else class="flex flex-wrap gap-1.5" data-testid="session-members">
          <li
              v-for="member in humans"
              :key="member.participant"
              class="text-sm px-2 py-0.5 rounded-full border"
              :class="member.participant === username ? 'border-lime-400 bg-lime-50 text-lime-800' : 'border-gray-300 bg-gray-50 text-gray-700'"
          >
            {{ member.participant }}<span v-if="member.participant === username"> (you)</span>
          </li>
        </ul>
      </div>

      <div v-if="session?.sharedPool && agents.length" class="mt-3 pt-3 border-t border-gray-200" data-testid="session-agents">
        <h2 class="font-semibold">{{ agents.length === 1 ? 'Agent' : 'Agents' }}</h2>
        <ul class="mt-1 space-y-2">
          <AgentRow v-for="agent in agents" :key="agent.participant" :member="agent"></AgentRow>
        </ul>
      </div>

      <div v-if="goal.length" class="mt-3 pt-3 border-t border-gray-200" data-testid="session-goals">
        <div class="flex flex-wrap items-baseline gap-x-3">
          <h2 class="font-semibold">{{ goal.length === 1 ? 'Goal word' : 'Goal words' }}</h2>
          <span class="text-sm text-gray-600">{{ foundCount }} of {{ goal.length }} found</span>
          <span v-if="allGoalsFound" class="text-sm font-semibold text-lime-700">🎉 All found!</span>
        </div>
        <ul class="flex flex-wrap gap-2 mt-2">
          <li
              v-for="entry in goal"
              :key="entry.word"
              class="px-3 py-1 rounded-lg border font-medium"
              :class="entry.found ? 'border-lime-400 bg-lime-100 text-lime-900' : 'border-gray-300 bg-gray-50 text-gray-600'"
              :data-found="entry.found"
          >
            <span aria-hidden="true">{{ entry.found ? '✓' : '○' }}</span>
            {{ entry.word }}
            <span v-if="entry.found && entry.foundBy && entry.foundBy !== username" class="text-sm font-normal">
              (found by {{ entry.foundBy }})
            </span>
          </li>
        </ul>
      </div>

      <p v-if="error" class="mt-2 text-sm text-red-700" role="alert">{{ error }}</p>
    </template>
  </section>
</template>

<style scoped>
</style>
