import {computed, ref, watch} from 'vue'
import {defineStore} from 'pinia'
import axios from 'axios'
import {API_BASE} from '@/api'
import {useUserStore} from './useUserStore'
import {useResourcesStore} from './useResourcesStore'

export interface SessionInfo {
    code: string
    collabMode: 'none' | 'shared_pool' | 'shared_pool_chat'
    goalWords: string[]
    sharedPool: boolean
    chatEnabled: boolean
    sharedCanvas: boolean
}

export interface AgentStatus {
    // 'offline': runs outside the backend and is not connected. 'error': its model could not be reached.
    state: 'idle' | 'working' | 'offline' | 'error'
    // The goal a player gave this agent in plain language, if any
    goal: string | null
    goalBy: string | null
    goalActive: boolean
}

export interface SessionMember {
    participant: string
    actorType: 'human' | 'agent'
    agent?: AgentStatus
}

export interface SessionMessage {
    id: number
    participant: string
    actorType: 'human' | 'agent'
    text: string
    createdAt?: string
}

export interface GoalEntry {
    word: string
    found: boolean
    foundBy: string | null
    foundAt: string | null
}

interface SessionWord {
    id: number
    name: string
    emoji: string
    foundBy: string | null
}

interface SessionState {
    session: SessionInfo
    members: SessionMember[]
    words: SessionWord[]
    messages: SessionMessage[]
    goal: GoalEntry[]
    cursor: {word: number, message: number}
}

export interface CombineResult {
    result: string
    emoji: string
    isDiscovery: boolean
    isNew: boolean
    goalReached: boolean
    goal: GoalEntry[]
}

const POLL_MS = 2000
const TEAMMATE_HIGHLIGHT_MS = 8000

export function errorMessage(e: unknown): string {
    if (axios.isAxiosError(e)) {
        return e.response?.data?.error ?? e.message
    }
    return e instanceof Error ? e.message : String(e)
}

/**
 * A study session: participants who play under the same goals, optionally with a
 * shared word pool and a chat. Active only when the page was opened with
 * ?user=<id>&session=<code> and the server accepted the join.
 */
export const useSessionStore = defineStore('session', () => {
    const userStore = useUserStore()
    const resourcesStore = useResourcesStore()

    const session = ref<SessionInfo | null>(null)
    const members = ref<SessionMember[]>([])
    const messages = ref<SessionMessage[]>([])
    const goal = ref<GoalEntry[]>([])
    const error = ref<string | null>(null)
    const joining = ref(false)

    const cursor = {word: 0, message: 0}
    let pollTimer: ReturnType<typeof setInterval> | null = null
    let polling = false

    const active = computed(() => session.value !== null)
    const allGoalsFound = computed(() => goal.value.length > 0 && goal.value.every(g => g.found))

    // During play, errors are about one action ("someone else just used that card"), so they fade.
    // A failed join stays visible.
    let errorTimer: ReturnType<typeof setTimeout> | undefined
    watch(error, message => {
        clearTimeout(errorTimer)
        if (message && active.value) {
            errorTimer = setTimeout(() => { error.value = null }, 6000)
        }
    })

    const base = () => `${API_BASE}/api/session/${encodeURIComponent(userStore.sessionCode ?? '')}`

    function addWords(words: SessionWord[], initial: boolean) {
        const me = userStore.username
        for (const word of words) {
            const existing = resourcesStore.resources.find(r => r.title.toLowerCase() === word.name.toLowerCase())
            if (existing) {
                existing.foundBy = existing.foundBy ?? word.foundBy
                continue
            }
            const fromTeammate = !initial && word.foundBy !== null && word.foundBy !== me
            resourcesStore.addResource({
                title: word.name,
                emoji: word.emoji,
                foundBy: word.foundBy,
                isFromTeammate: fromTeammate,
            })
            if (fromTeammate) {
                // read the entry back through the store so the change is reactive
                const added = resourcesStore.resources[resourcesStore.resources.length - 1]
                setTimeout(() => { added.isFromTeammate = false }, TEAMMATE_HIGHLIGHT_MS)
            }
        }
    }

    function applyState(state: SessionState, initial = false) {
        session.value = state.session
        members.value = state.members
        goal.value = state.goal
        addWords(state.words, initial)
        for (const message of state.messages) {
            if (!messages.value.some(m => m.id === message.id)) {
                messages.value.push(message)
            }
        }
        cursor.word = Math.max(cursor.word, state.cursor.word)
        cursor.message = Math.max(cursor.message, state.cursor.message)
    }

    async function join() {
        if (!userStore.hasSessionLink || joining.value) return
        joining.value = true
        error.value = null
        try {
            const response = await axios.post(`${API_BASE}/api/session/join`, {
                code: userStore.sessionCode,
                participant: userStore.username,
            })
            applyState(response.data, true)
            startPolling()
        } catch (e) {
            session.value = null
            error.value = errorMessage(e)
        } finally {
            joining.value = false
        }
    }

    async function poll() {
        if (!active.value || polling) return
        polling = true
        try {
            const response = await axios.get(`${base()}/state`, {
                params: {participant: userStore.username, sinceWord: cursor.word, sinceMessage: cursor.message},
            })
            applyState(response.data)
        } catch (e) {
            console.error('Session poll failed:', errorMessage(e))
        } finally {
            polling = false
        }
    }

    function startPolling() {
        stopPolling()
        pollTimer = setInterval(poll, POLL_MS)
    }

    function stopPolling() {
        if (pollTimer) {
            clearInterval(pollTimer)
            pollTimer = null
        }
    }

    /** Combine two words through the session. Rejects with a readable message on failure. */
    async function combine(first: string, second: string): Promise<CombineResult> {
        try {
            const response = await axios.post(`${base()}/combine`, {
                participant: userStore.username, first, second,
            })
            const data: CombineResult = response.data
            goal.value = data.goal
            error.value = null
            return data
        } catch (e) {
            error.value = errorMessage(e)
            throw e
        }
    }

    async function sendMessage(text: string) {
        const trimmed = text.trim()
        if (!trimmed || !active.value) return
        try {
            await axios.post(`${base()}/messages`, {participant: userStore.username, text: trimmed})
            await poll()
        } catch (e) {
            error.value = errorMessage(e)
        }
    }

    /** Give an agent a goal in plain language; empty text tells it to stop. Returns whether it worked. */
    async function setAgentGoal(agent: string, text: string): Promise<boolean> {
        try {
            const response = await axios.post(`${base()}/agents/${encodeURIComponent(agent)}/instruction`, {
                participant: userStore.username, text,
            })
            const index = members.value.findIndex(m => m.participant === agent)
            if (index >= 0) members.value[index] = response.data
            error.value = null
            return true
        } catch (e) {
            error.value = errorMessage(e)
            return false
        }
    }

    return {
        session, members, messages, goal, error, joining, active, allGoalsFound,
        join, poll, stopPolling, combine, sendMessage, setAgentGoal,
    }
})
