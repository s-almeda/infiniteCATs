<!--
  AgentRow.vue

  One agent in the session panel: what it is doing, the goal it was given, and a
  text box to give it a new one in plain language ("find Pizza").
-->

<script setup lang="ts">
import {computed, ref} from 'vue'
import {useSessionStore, type SessionMember} from '@/stores/useSessionStore'
import {useUserStore} from '@/stores/useUserStore'

const props = defineProps<{ member: SessionMember }>()

const sessionStore = useSessionStore()
const userStore = useUserStore()

const draft = ref('')
const saving = ref(false)

const status = computed(() => props.member.agent)
const stateLabel = computed(() => {
  switch (status.value?.state) {
    case 'working': return {text: 'working', dot: 'bg-lime-500 animate-pulse'}
    case 'idle': return {text: 'waiting for a goal', dot: 'bg-amber-400'}
    case 'error': return {text: 'ran into a problem, try setting the goal again', dot: 'bg-red-500'}
    default: return {text: 'not connected', dot: 'bg-gray-300'}
  }
})
const setBy = computed(() => status.value?.goalBy === userStore.username ? 'you' : status.value?.goalBy)

const submit = async (text: string) => {
  if (saving.value) return
  saving.value = true
  if (await sessionStore.setAgentGoal(props.member.participant, text)) {
    draft.value = ''
  }
  saving.value = false
}
</script>

<template>
  <li class="flex flex-wrap items-center gap-x-3 gap-y-1.5" :data-agent="member.participant" :data-state="status?.state">
    <span class="font-medium text-gray-800"><span title="AI agent">🤖 </span>{{ member.participant }}</span>
    <span class="inline-flex items-center gap-1.5 text-sm text-gray-600">
      <span class="w-2 h-2 rounded-full" :class="stateLabel.dot" aria-hidden="true"></span>{{ stateLabel.text }}
    </span>
    <span v-if="status?.goal" class="text-sm text-gray-600 min-w-0 break-words" data-testid="agent-goal">
      {{ status.goalActive ? 'Goal' : 'Last goal' }}:
      <strong class="font-medium text-gray-800">{{ status.goal }}</strong> (from {{ setBy }})
    </span>
    <form class="flex gap-2 w-full md:w-auto md:flex-1 md:min-w-[18rem]" @submit.prevent="draft.trim() && submit(draft)">
      <input
          v-model="draft"
          type="text"
          maxlength="500"
          :aria-label="`Goal for ${member.participant}`"
          placeholder="Give it a goal, e.g. find Pizza"
          class="min-w-0 flex-1 border border-gray-300 rounded-lg px-3 py-1"
      >
      <button
          type="submit"
          :disabled="!draft.trim() || saving"
          class="px-3 py-1 rounded-lg font-semibold transition whitespace-nowrap"
          :class="draft.trim() && !saving ? 'bg-stone-700 text-white hover:bg-lime-600' : 'bg-gray-300 text-gray-500 cursor-not-allowed'"
      >
        Set goal
      </button>
      <button
          v-if="status?.goalActive"
          type="button"
          class="px-3 py-1 rounded-lg font-semibold border border-gray-300 text-gray-700 hover:bg-gray-100 transition"
          @click="submit('')"
      >
        Stop
      </button>
    </form>
  </li>
</template>
