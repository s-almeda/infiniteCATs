<!--
  SessionChat.vue

  Team chat for study sessions whose collaboration mode is "shared pool + chat".
  Agents' notes arrive in the same channel. New messages come in through the
  session store's polling.
-->

<script setup lang="ts">
import {nextTick, ref, watch} from 'vue'
import {storeToRefs} from 'pinia'
import {useSessionStore} from '@/stores/useSessionStore'
import {useUserStore} from '@/stores/useUserStore'

const sessionStore = useSessionStore()
const {messages} = storeToRefs(sessionStore)
const {username} = storeToRefs(useUserStore())

const draft = ref('')
const sending = ref(false)
const list = ref<HTMLElement | null>(null)

const send = async () => {
  if (!draft.value.trim() || sending.value) return
  sending.value = true
  const text = draft.value
  draft.value = ''
  await sessionStore.sendMessage(text)
  sending.value = false
}

// Keep the newest message in view
watch(() => messages.value.length, async () => {
  await nextTick()
  if (list.value) {
    list.value.scrollTop = list.value.scrollHeight
  }
})
</script>

<template>
  <section class="bg-white shadow border border-gray-200 rounded-lg px-4 py-3 flex flex-col" data-testid="session-chat">
    <h2 class="font-semibold">Team chat</h2>
    <ul ref="list" class="mt-2 flex-1 min-h-[6rem] max-h-[30vh] overflow-y-auto space-y-1.5 text-sm" aria-live="polite">
      <li v-if="!messages.length" class="text-gray-500">No messages yet. Share what you're trying.</li>
      <li v-for="message in messages" :key="message.id">
        <span class="font-semibold" :class="message.participant === username ? 'text-lime-700' : 'text-gray-700'">
          <span v-if="message.actorType === 'agent'" title="AI agent">🤖 </span>{{ message.participant }}:
        </span>
        <span class="break-words whitespace-pre-wrap">{{ message.text }}</span>
      </li>
    </ul>
    <form class="mt-2 flex gap-2" @submit.prevent="send">
      <input
          v-model="draft"
          type="text"
          maxlength="2000"
          aria-label="Message to your team"
          placeholder="Message your team…"
          class="min-w-0 flex-1 border border-gray-300 rounded-lg px-3 py-2"
      >
      <button
          type="submit"
          :disabled="!draft.trim() || sending"
          class="px-4 py-2 rounded-lg font-semibold transition"
          :class="draft.trim() && !sending ? 'bg-stone-700 text-white hover:bg-lime-600' : 'bg-gray-300 text-gray-500 cursor-not-allowed'"
      >
        Send
      </button>
    </form>
  </section>
</template>

<style scoped>
</style>
