import { ref, computed } from 'vue'
import { defineStore } from 'pinia'
import {reactive} from "vue";

export interface BoxStoreEntry {
    top: number
    left: number
    title: string
    emoji: string
    loading?: boolean
    // Shared canvas only: the teammate who is dragging this card right now, and whether its
    // last move came from someone else (then the card glides to its new place)
    heldBy?: string | null
    remote?: boolean
}

export const useBoxesStore = defineStore('counter', () => {
  const boxes = reactive<{
    [key: string]: BoxStoreEntry
  }>({
    a: {top: 20, left: 80, title: 'Fire', emoji: '🔥'},
  })

  // Canvas pan offset: boxes store canvas-space coords, the whole layer is
  // translated by this amount when the user drags the background
  const pan = reactive({x: 0, y: 0})

  function addBox(box: BoxStoreEntry) {
    const randomId = Math.random().toString(36).substr(2, 5)
    boxes[randomId] = box
  }

  function removeBox(id: string) {
    delete boxes[id]
  }

  return { boxes, pan, removeBox, addBox}
})
