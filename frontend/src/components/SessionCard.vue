<!--
  SessionCard.vue

  One session on the quick session making page: join link, who is in it, goal words, and
  buttons to change the goal words or add an agent.
-->

<script setup lang="ts">
import {computed, ref} from 'vue'
import {errorMessage} from '@/stores/useSessionStore'
import {addAgent, setGoalWords, splitWords, type SessionDetails} from '@/sessionPageApi'

const props = defineProps<{ session: SessionDetails }>()
const emit = defineEmits<{ updated: [session: SessionDetails] }>()

const personName = ref('')
const copied = ref(false)
const editing = ref(false)
const draft = ref('')
const busy = ref(false)
const error = ref<string | null>(null)

const humans = computed(() => props.session.members.filter(m => m.actorType === 'human'))
const agents = computed(() => props.session.members.filter(m => m.actorType === 'agent'))
const mode = computed(() => {
  if (!props.session.sharedPool) return 'Separate words'
  return 'Shared words' + (props.session.sharedCanvas ? ' + canvas' : '') + (props.session.chatEnabled ? ' + chat' : '')
})
const created = computed(() => new Date(props.session.createdAt).toLocaleString([], {dateStyle: 'medium', timeStyle: 'short'}))

// Without a name, people type their participant ID on the welcome screen
const joinLink = computed(() => {
  const name = personName.value.trim()
  return `${window.location.origin}/?${name ? `user=${encodeURIComponent(name)}&` : ''}session=${encodeURIComponent(props.session.code)}`
})

const count = (n: number, noun: string) => `${n} ${noun}${n === 1 ? '' : 's'}`

const agentLabel = (state?: string) =>
  ({working: 'working', idle: 'waiting for a goal', error: 'ran into a problem'})[state ?? ''] ?? 'not connected'

const copyLink = async () => {
  try {
    await navigator.clipboard.writeText(joinLink.value)
    copied.value = true
    setTimeout(() => { copied.value = false }, 1500)
  } catch {
    error.value = 'Could not copy. Select the link and copy it by hand.'
  }
}

const run = async (action: () => Promise<SessionDetails>) => {
  if (busy.value) return false
  busy.value = true
  error.value = null
  try {
    emit('updated', await action())
    return true
  } catch (e) {
    error.value = errorMessage(e)
    return false
  } finally {
    busy.value = false
  }
}

const startEditing = () => {
  draft.value = props.session.goalWords.join(', ')
  editing.value = true
}
const saveGoals = async () => {
  if (await run(() => setGoalWords(props.session.code, splitWords(draft.value)))) editing.value = false
}
</script>

<template>
  <li class="bg-white shadow border border-gray-200 rounded-lg px-4 py-3" :data-session="session.code">
    <div class="flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <h3 class="text-lg font-semibold text-lime-700">{{ session.code }}</h3>
      <span class="text-sm text-gray-600">{{ mode }}</span>
      <span class="text-sm text-gray-500">{{ created }}</span>
      <span class="text-sm text-gray-500 ml-auto">
        <template v-if="session.wordCount !== null">{{ count(session.wordCount, 'word') }} made</template>
        <template v-if="session.chatEnabled"> · {{ count(session.messageCount, 'message') }}</template>
      </span>
    </div>

    <div class="mt-3 flex flex-wrap items-center gap-2">
      <input
          v-model="personName"
          type="text"
          class="w-full sm:w-60 border border-gray-300 rounded-lg px-3 py-1"
          placeholder="Participant ID (optional)"
          :aria-label="`Participant ID for the link to ${session.code}`"
      >
      <a :href="joinLink" target="_blank" rel="noopener" class="min-w-0 flex-1 text-sm text-blue-700 hover:underline break-all" data-testid="join-link">{{ joinLink }}</a>
      <button type="button" class="px-3 py-1 rounded-lg font-semibold bg-stone-700 text-white hover:bg-lime-600 transition" @click="copyLink">
        {{ copied ? 'Copied!' : 'Copy link' }}
      </button>
    </div>

    <dl class="mt-3 grid gap-x-4 gap-y-3 sm:grid-cols-[6rem_1fr]">
      <dt class="font-medium text-gray-700">Players</dt>
      <dd class="text-gray-700">
        <span v-if="!humans.length" class="text-gray-500">Nobody has joined yet</span>
        <span v-for="(person, i) in humans" :key="person.participant">
          {{ i ? ', ' : '' }}{{ person.participant }}<template v-if="person.goalsFound !== undefined && session.goalWords.length"> ({{ person.goalsFound }} of {{ session.goalWords.length }} found)</template>
        </span>
      </dd>

      <dt class="font-medium text-gray-700">Goal words</dt>
      <dd>
        <form v-if="editing" class="flex flex-wrap gap-2" @submit.prevent="saveGoals">
          <input
              v-model="draft"
              type="text"
              class="min-w-0 flex-1 border border-gray-300 rounded-lg px-3 py-1"
              placeholder="Dragon, Volcano"
              :aria-label="`Goal words for ${session.code}, separated by commas`"
          >
          <button type="submit" :disabled="busy" class="px-3 py-1 rounded-lg font-semibold bg-stone-700 text-white hover:bg-lime-600 transition">Save</button>
          <button type="button" class="px-3 py-1 rounded-lg font-semibold border border-gray-300 text-gray-700 hover:bg-gray-100 transition" @click="editing = false">Cancel</button>
        </form>
        <div v-else class="flex flex-wrap items-center gap-2">
          <span v-if="!session.goalWords.length" class="text-gray-500">None</span>
          <template v-if="session.goal">
            <span
                v-for="entry in session.goal"
                :key="entry.word"
                class="px-2 py-0.5 rounded-lg border text-sm"
                :class="entry.found ? 'border-lime-400 bg-lime-100 text-lime-900' : 'border-gray-300 bg-gray-50 text-gray-600'"
            >{{ entry.found ? '✓ ' : '' }}{{ entry.word }}<template v-if="entry.foundBy"> ({{ entry.foundBy }})</template></span>
          </template>
          <template v-else>
            <span v-for="word in session.goalWords" :key="word" class="px-2 py-0.5 rounded-lg border border-gray-300 bg-gray-50 text-gray-600 text-sm">{{ word }}</span>
          </template>
          <button type="button" class="text-sm font-semibold text-blue-700 hover:underline" @click="startEditing">Change</button>
        </div>
      </dd>

      <template v-if="session.sharedPool">
        <dt class="font-medium text-gray-700">Agents</dt>
        <dd class="space-y-1">
          <p v-for="agent in agents" :key="agent.participant" class="text-gray-700 break-words">
            🤖 {{ agent.participant }}
            <span class="text-sm text-gray-600">{{ agentLabel(agent.agent?.state) }}<template v-if="agent.agent?.goal">.
              {{ agent.agent.goalActive ? 'Goal' : 'Last goal' }}: “{{ agent.agent.goal }}” (from {{ agent.agent.goalBy }})</template></span>
          </p>
          <button type="button" :disabled="busy" class="text-sm font-semibold text-blue-700 hover:underline disabled:text-gray-400" @click="run(() => addAgent(session.code))">
            + Add an agent
          </button>
        </dd>
      </template>
    </dl>

    <p v-if="error" class="mt-2 text-sm text-red-700" role="alert">{{ error }}</p>
  </li>
</template>
