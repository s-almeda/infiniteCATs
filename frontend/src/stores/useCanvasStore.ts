import {computed, ref, watch} from 'vue'
import {defineStore} from 'pinia'
import axios from 'axios'
import {API_BASE} from '@/api'
import {useBoxesStore, type BoxStoreEntry} from './useBoxesStore'
import {useSessionStore, errorMessage, type CombineResult} from './useSessionStore'
import {useUserStore} from './useUserStore'

interface RemoteCard {
    id: string
    title: string
    emoji: string
    left: number
    top: number
    heldBy: string | null
    loading: boolean
    deleted: boolean
    version: number
}

type Op =
    | {type: 'add', id: string, title: string, left: number, top: number}
    | {type: 'move', id: string, left: number, top: number, dragging: boolean}

const SEND_EVERY_MS = 100        // while dragging, positions go out at most this often
const POLL_ACTIVE_MS = 175
const POLL_IDLE_MS = 1000        // nothing has changed for a while
const IDLE_AFTER_MS = 15000
const HELD_LABEL_MS = 3000       // hide "alice" on a card if no movement arrives for this long

const sleep = (ms: number) => new Promise(resolve => setTimeout(resolve, ms))

/**
 * All changes to the cards on the canvas go through here. In most games that just updates
 * the local boxes. In a session with a shared canvas, changes are also sent to the server,
 * and the other players' changes are polled and applied, including cards being dragged.
 *
 * A card that has local changes on their way to the server is not overwritten by what the
 * server says in the meantime; the cursor stays behind it, so the update is fetched again.
 */
export const useCanvasStore = defineStore('canvas', () => {
    const boxesStore = useBoxesStore()
    const sessionStore = useSessionStore()
    const userStore = useUserStore()
    const boxes = boxesStore.boxes

    const shared = computed(() => sessionStore.session?.sharedCanvas === true)
    const draggingId = ref<string | null>(null)

    const queue: Op[] = []
    const sending = new Set<string>()     // cards in the request that is under way
    const merging = new Set<string>()     // cards in a merge that is under way
    const heldTimers = new Map<string, ReturnType<typeof setTimeout>>()
    let flushing: Promise<void> | null = null
    let version = 0
    let lastChange = 0
    let pollRun = 0                       // increases to end the current polling loop

    const url = (path = '') => `${API_BASE}/api/session/${encodeURIComponent(userStore.sessionCode ?? '')}/canvas${path}`
    const newId = () => Array.from({length: 2}, () => Math.random().toString(36).slice(2, 10)).join('')

    function hasLocalChanges(id: string) {
        return id === draggingId.value || sending.has(id) || merging.has(id) || queue.some(op => op.id === id)
    }

    // ---- local changes

    function addBox(box: BoxStoreEntry) {
        const id = newId()
        boxes[id] = box
        if (shared.value) {
            enqueue({type: 'add', id, title: box.title, left: box.left, top: box.top})
        }
        return id
    }

    /** Put a card at its final position (after a drop). */
    function moveBox(id: string, left: number, top: number) {
        if (!boxes[id]) return
        Object.assign(boxes[id], {left, top, remote: false})
        if (shared.value) {
            enqueue({type: 'move', id, left, top, dragging: false})
        }
    }

    /** Tell the others where a card is while it is still being dragged. */
    function dragBox(id: string, left: number, top: number) {
        if (!shared.value || !boxes[id]) return
        draggingId.value = id
        enqueue({type: 'move', id, left, top, dragging: true})
    }

    /** The drag ended, with or without a drop: the card is where the local canvas has it. */
    function endDrag() {
        const id = draggingId.value
        draggingId.value = null
        if (id && boxes[id] && !merging.has(id)) {
            moveBox(id, boxes[id].left, boxes[id].top)
        }
    }

    function enqueue(op: Op) {
        lastChange = Date.now()
        // Only the newest position matters
        if (op.type === 'move') {
            const waiting = queue.findIndex(q => q.type === 'move' && q.id === op.id)
            if (waiting >= 0) queue.splice(waiting, 1)
        }
        queue.push(op)
        void flush()
    }

    /** Send waiting changes, one request at a time. Resolves when everything has been sent. */
    function flush(): Promise<void> {
        if (!flushing && (!queue.length || !shared.value)) return Promise.resolve()
        flushing ??= (async () => {
            while (queue.length && shared.value) {
                const ops = queue.splice(0, 50)
                ops.forEach(op => sending.add(op.id))
                try {
                    await axios.post(url(), {participant: userStore.username, ops})
                } catch (e) {
                    sessionStore.error = errorMessage(e)
                    version = 0 // our canvas may differ from the server's now: fetch all of it
                } finally {
                    sending.clear()
                }
                await sleep(SEND_EVERY_MS)
            }
            flushing = null
        })()
        return flushing
    }

    // ---- merging

    /**
     * Merge onto a card on the shared canvas. The server decides who gets to use the cards,
     * so this can fail when a teammate was faster; then the canvas goes back to what it was.
     */
    async function merge(targetId: string, droppedId: string | null, word: string): Promise<CombineResult> {
        const ids = droppedId ? [targetId, droppedId] : [targetId]
        ids.forEach(id => merging.add(id))
        if (droppedId) {
            for (let i = queue.length - 1; i >= 0; i--) {
                if (queue[i].id === droppedId && queue[i].type === 'move') queue.splice(i, 1)
            }
            delete boxes[droppedId]
        }
        boxes[targetId].loading = true
        try {
            await flush() // the cards may have been placed a moment ago
            const {data} = await axios.post<CombineResult>(url('/merge'), {
                participant: userStore.username,
                target: targetId,
                ...(droppedId ? {dropped: droppedId} : {word}),
            })
            sessionStore.goal = data.goal
            sessionStore.error = null
            if (boxes[targetId]) {
                Object.assign(boxes[targetId], {title: data.result, emoji: data.emoji, loading: false})
            }
            return data
        } catch (e) {
            sessionStore.error = errorMessage(e)
            version = 0
            if (boxes[targetId]) boxes[targetId].loading = false
            throw e
        } finally {
            ids.forEach(id => merging.delete(id))
            lastChange = Date.now()
        }
    }

    // ---- changes from the server

    function setHeldBy(id: string, heldBy: string | null) {
        clearTimeout(heldTimers.get(id))
        heldTimers.delete(id)
        const other = heldBy && heldBy !== userStore.username ? heldBy : null
        if (boxes[id]) boxes[id].heldBy = other
        if (other) {
            heldTimers.set(id, setTimeout(() => {
                heldTimers.delete(id)
                if (boxes[id]) boxes[id].heldBy = null
            }, HELD_LABEL_MS))
        }
    }

    function apply(state: {full: boolean, version: number, cards: RemoteCard[]}) {
        let next = state.version
        for (const card of state.cards) {
            if (hasLocalChanges(card.id)) {
                next = Math.min(next, card.version - 1)
                continue
            }
            if (card.deleted) {
                delete boxes[card.id]
                continue
            }
            const box = boxes[card.id]
            const moved = !box || box.left !== card.left || box.top !== card.top
            const fields = {title: card.title, emoji: card.emoji, left: card.left, top: card.top, loading: card.loading}
            if (box) {
                Object.assign(box, fields, moved ? {remote: true} : {})
            } else {
                boxes[card.id] = fields
            }
            setHeldBy(card.id, card.heldBy)
        }
        if (state.full) {
            const existing = new Set(state.cards.map(card => card.id))
            for (const id of Object.keys(boxes)) {
                if (!existing.has(id) && !hasLocalChanges(id)) delete boxes[id]
            }
        }
        if (next > version) lastChange = Date.now()
        // 0 asks for the full canvas; an empty canvas has version 0 too, which is fine
        version = Math.max(next, 0)
    }

    async function pollLoop(run: number) {
        while (run === pollRun) {
            const since = version
            try {
                const {data} = await axios.get(url(), {params: {participant: userStore.username, since}})
                // version was reset during the request: this answer is not the full canvas we now need
                if (run === pollRun && version === since) apply(data)
            } catch (e) {
                console.error('Canvas poll failed:', errorMessage(e))
                await sleep(POLL_IDLE_MS)
            }
            await sleep(Date.now() - lastChange < IDLE_AFTER_MS ? POLL_ACTIVE_MS : POLL_IDLE_MS)
        }
    }

    /** (Re)start following the shared canvas, from its complete current state. No-op without one. */
    function start() {
        stop()
        if (!shared.value) return
        version = 0
        lastChange = Date.now()
        void pollLoop(pollRun)
    }

    function stop() {
        pollRun += 1
    }

    watch(shared, isShared => {
        // Everyone starts from the server's canvas, not from the local starter card
        if (isShared) for (const id of Object.keys(boxes)) delete boxes[id]
        start()
    }, {immediate: true})

    return {shared, addBox, moveBox, dragBox, endDrag, merge, start, stop}
})
