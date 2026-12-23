import axios from 'axios'
import {API_BASE} from '@/api'
import type {GoalEntry, SessionInfo, SessionMember} from '@/stores/useSessionStore'

export interface MemberDetails extends SessionMember {
    goalsFound?: number // only with separate inventories
}

export interface SessionDetails extends SessionInfo {
    createdAt: string
    members: MemberDetails[]
    goal: GoalEntry[] | null // the team's progress; null with separate inventories
    wordCount: number | null
    messageCount: number
}

export interface NewSession {
    code: string
    collabMode: SessionInfo['collabMode']
    sharedCanvas: boolean
    goalWords: string[]
    agents: number
}

// Kept for this browser tab only, so the password is not left behind on a shared computer
const STORAGE_KEY = 'infinitecats-session-page'
let password = ''
try {
    password = sessionStorage.getItem(STORAGE_KEY) ?? ''
} catch {
    // storage blocked: the password has to be typed again after a reload
}

export const hasPassword = () => password !== ''

export function setPassword(value: string) {
    password = value
    try {
        if (value) sessionStorage.setItem(STORAGE_KEY, value)
        else sessionStorage.removeItem(STORAGE_KEY)
    } catch {
        // see above
    }
}

async function call<T>(method: 'get' | 'post', path = '', data?: unknown): Promise<T> {
    const response = await axios.request<T>({
        method, data,
        url: `${API_BASE}/api/sessions${path}`,
        headers: {Authorization: `Bearer ${password}`},
    })
    return response.data
}

const sessionPath = (code: string, action: string) => `/${encodeURIComponent(code)}/${action}`

export const listSessions = async () => (await call<{sessions: SessionDetails[]}>('get')).sessions
export const createSession = (session: NewSession) => call<SessionDetails>('post', '', session)
export const setGoalWords = (code: string, goalWords: string[]) =>
    call<SessionDetails>('post', sessionPath(code, 'goals'), {goalWords})
export const addAgent = (code: string) => call<SessionDetails>('post', sessionPath(code, 'agents'), {})

/** "Dragon, Volcano" -> ["Dragon", "Volcano"] */
export const splitWords = (text: string) => text.split(/[,\n]/).map(w => w.trim()).filter(Boolean)
