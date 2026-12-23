<!--
  SessionsView.vue

  Quick session making page at /sessions: create study sessions, share their links, change goal
  words and add agents. Protected by SESSION_PAGE_PWD on the backend.
-->

<script setup lang="ts">
import {computed, onBeforeUnmount, onMounted, reactive, ref, watch} from 'vue'
import axios from 'axios'
import SessionCard from '@/components/SessionCard.vue'
import {errorMessage, type SessionInfo} from '@/stores/useSessionStore'
import {createSession, hasPassword, listSessions, setPassword, splitWords, type SessionDetails} from '@/sessionPageApi'

const REFRESH_MS = 3000

const signedIn = ref(false)
const passwordInput = ref('')
const checking = ref(false)
const sessions = ref<SessionDetails[]>([])
const loginError = ref<string | null>(null)
const createError = ref<string | null>(null)
const refreshError = ref<string | null>(null)
const creating = ref(false)

const modes: {value: SessionInfo['collabMode'], label: string, hint: string}[] = [
  {value: 'shared_pool_chat', label: 'Shared words + chat', hint: 'One word list for everyone, and a team chat'},
  {value: 'shared_pool', label: 'Shared words', hint: 'One word list for everyone, no chat'},
  {value: 'none', label: 'Separate words', hint: 'Same goals, but everyone plays alone'},
]
const form = reactive({code: '', collabMode: modes[0].value, sharedCanvas: false, goalWords: '', agents: 1})
const shared = computed(() => form.collabMode !== 'none')

let timer: ReturnType<typeof setInterval> | undefined
let changes = 0 // goes up when a card changes, so an older list does not overwrite it

async function refresh() {
  const before = changes
  try {
    const list = await listSessions()
    if (before === changes) sessions.value = list
    signedIn.value = true
    refreshError.value = null
  } catch (e) {
    const status = axios.isAxiosError(e) ? e.response?.status : undefined
    if (status === 401 || status === 503 || !signedIn.value) {
      signedIn.value = false
      loginError.value = errorMessage(e)
      if (status === 401) setPassword('')
    } else {
      refreshError.value = `Not up to date: ${errorMessage(e)}`
    }
  }
}

async function signIn() {
  if (!passwordInput.value || checking.value) return
  checking.value = true
  loginError.value = null
  setPassword(passwordInput.value)
  await refresh()
  if (signedIn.value) passwordInput.value = ''
  checking.value = false
}

function signOut() {
  setPassword('')
  signedIn.value = false
  sessions.value = []
}

async function create() {
  if (creating.value) return
  creating.value = true
  createError.value = null
  try {
    const session = await createSession({
      code: form.code.trim(),
      collabMode: form.collabMode,
      sharedCanvas: shared.value && form.sharedCanvas,
      goalWords: splitWords(form.goalWords),
      agents: shared.value ? Number(form.agents) || 0 : 0,
    })
    changes += 1
    sessions.value = [session, ...sessions.value]
    form.code = '' // keep the other settings: the next session is often the same condition
  } catch (e) {
    createError.value = errorMessage(e)
  } finally {
    creating.value = false
  }
}

function update(session: SessionDetails) {
  changes += 1
  sessions.value = sessions.value.map(s => s.code === session.code ? session : s)
}

watch(signedIn, value => {
  clearInterval(timer)
  if (value) timer = setInterval(refresh, REFRESH_MS)
})
onMounted(() => { if (hasPassword()) refresh() })
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <div class="max-w-4xl mx-auto pb-12">
    <form v-if="!signedIn" class="max-w-sm mx-auto mt-12 bg-white shadow border border-gray-200 rounded-lg px-6 py-5" @submit.prevent="signIn">
      <h1 class="text-2xl font-bold">Quick session making page</h1>
      <label class="block mt-4">
        <span class="text-sm text-gray-600">Password</span>
        <input v-model="passwordInput" type="password" autocomplete="current-password" class="mt-1 w-full border border-gray-300 rounded-lg px-3 py-2">
      </label>
      <p v-if="loginError" class="mt-2 text-sm text-red-700" role="alert">{{ loginError }}</p>
      <button type="submit" :disabled="!passwordInput || checking" class="mt-4 w-full px-4 py-2 rounded-lg font-semibold bg-stone-700 text-white hover:bg-lime-600 disabled:bg-gray-300 disabled:text-gray-500 transition">
        {{ checking ? 'Checking…' : 'Open' }}
      </button>
    </form>

    <template v-else>
      <div class="flex items-baseline justify-between">
        <h1 class="text-2xl font-bold">Quick session making page</h1>
        <button type="button" class="text-sm font-semibold text-gray-600 hover:underline" @click="signOut">Lock this page</button>
      </div>

      <form class="mt-4 bg-white shadow border border-gray-200 rounded-lg px-4 py-4 space-y-4" data-testid="new-session" @submit.prevent="create">
        <h2 class="font-semibold">New session</h2>

        <fieldset>
          <legend class="text-sm text-gray-600">How people play together</legend>
          <div class="mt-1 grid gap-2 sm:grid-cols-3">
            <label
                v-for="mode in modes"
                :key="mode.value"
                class="flex gap-2 border rounded-lg px-3 py-2 cursor-pointer"
                :class="form.collabMode === mode.value ? 'border-lime-500 bg-lime-50' : 'border-gray-300'"
            >
              <input v-model="form.collabMode" type="radio" name="mode" :value="mode.value" class="mt-1">
              <span><span class="font-medium">{{ mode.label }}</span><span class="block text-sm text-gray-600">{{ mode.hint }}</span></span>
            </label>
          </div>
        </fieldset>

        <label class="block">
          <span class="text-sm text-gray-600">Goal words, separated by commas (optional)</span>
          <input v-model="form.goalWords" type="text" placeholder="Dragon, Volcano" class="mt-1 w-full border border-gray-300 rounded-lg px-3 py-2">
        </label>

        <div class="flex flex-wrap items-end gap-x-6 gap-y-4">
          <label class="block">
            <span class="text-sm text-gray-600">Session code</span>
            <input v-model="form.code" type="text" maxlength="40" placeholder="Leave empty for a random one" class="mt-1 block w-64 max-w-full border border-gray-300 rounded-lg px-3 py-2">
          </label>
          <label class="block" :class="{'opacity-50': !shared}">
            <span class="text-sm text-gray-600">AI agents</span>
            <input v-model.number="form.agents" type="number" min="0" max="10" :disabled="!shared" class="mt-1 block w-20 border border-gray-300 rounded-lg px-3 py-2">
          </label>
          <label class="flex items-center gap-2 pb-2" :class="{'opacity-50': !shared}">
            <input v-model="form.sharedCanvas" type="checkbox" :disabled="!shared" class="w-4 h-4">
            <span>Shared canvas</span>
          </label>
        </div>

        <p v-if="!shared" class="text-sm text-gray-600">Agents and the shared canvas need a shared word list.</p>
        <p v-if="createError" class="text-sm text-red-700" role="alert">{{ createError }}</p>
        <button type="submit" :disabled="creating" class="px-4 py-2 rounded-lg font-semibold bg-stone-700 text-white hover:bg-lime-600 disabled:bg-gray-300 transition">
          {{ creating ? 'Creating…' : 'Create session' }}
        </button>
      </form>

      <p v-if="refreshError" class="mt-4 text-sm text-red-700" role="alert">{{ refreshError }}</p>
      <p v-if="!sessions.length" class="mt-6 text-gray-500">No sessions yet.</p>
      <ul class="mt-4 space-y-4">
        <SessionCard v-for="session in sessions" :key="session.code" :session="session" @updated="update"></SessionCard>
      </ul>
    </template>
  </div>
</template>
