import { ref, computed } from 'vue'
import { defineStore } from 'pinia'

export const useUserStore = defineStore('user', () => {
  // Parse username from URL ?user=name parameter
  const urlParams = new URLSearchParams(window.location.search)
  const username = ref<string | null>(urlParams.get('user'))

  // Boolean to check if user exists
  const isLoggedIn = computed(() => username.value !== null && username.value !== '')

  // Study session code from ?session=code. A session needs a participant ID too.
  const sessionCode = ref<string | null>(urlParams.get('session') || null)
  const hasSessionLink = computed(() => isLoggedIn.value && sessionCode.value !== null)

  return { username, isLoggedIn, sessionCode, hasSessionLink }
})
