<script setup lang="ts">
import {useDrop} from "vue3-dnd";
import {ItemTypes} from "@/components/ItemTypes";
import type { DragItem } from "@/components/interfaces";
import {useBoxesStore} from "@/stores/useBoxesStore";
import axios from "axios";
import {API_BASE} from "@/api";
import {useResourcesStore} from "@/stores/useResourcesStore";
import {useUserStore} from "@/stores/useUserStore";
import {useSessionStore} from "@/stores/useSessionStore";
import {useCanvasStore} from "@/stores/useCanvasStore";
import {storeToRefs} from "pinia";
import {twMerge} from "tailwind-merge";

const props = defineProps<{
  title: string;
  emoji: string;
  id: string;
  size: 'small' | 'large';
}>()

const store = useBoxesStore()
const {removeBox, addBox} = store
const {resources} = storeToRefs(useResourcesStore())
const {addResource, triggerCombinationEvent} = useResourcesStore()
const {username, isLoggedIn} = storeToRefs(useUserStore())
const sessionStore = useSessionStore()
const canvasStore = useCanvasStore()

const duplicateCard = () => {
  const random = Math.random() * 40 - 20 // random offset 
  canvasStore.addBox({
    title: props.title,
    emoji: props.emoji,
    left: Math.round(store.boxes[props.id].left + 30 + random),
    top: Math.round(store.boxes[props.id].top + 30 + random)
  })
}

const addToResources = (title: string, emoji: string, isDiscovery: boolean) => {
  if(!resources.value.find((resource: { title: string; }) => resource.title === title)){
    addResource({title, emoji, isNewDiscovery: isDiscovery})
  }
}

const [collectedProps, drop] = useDrop<DragItem, void, { isOver: boolean }>(() => ({
  accept: ItemTypes.BOX,
  collect: (monitor) => ({
    // True only when dragging over this card (not the card itself)
    isOver: !!(monitor.isOver() && (monitor.getItem() as DragItem | null)?.id !== props.id),
  }),
  drop(item: DragItem) {
    if (item.id !== props.id) {
      const droppedId = item?.id;
      const secondTitle = store.boxes[droppedId]?.title ?? item?.title
      // On a shared canvas, a teammate may have used either card during the drag
      if (!store.boxes[props.id] || !secondTitle) return

      if (canvasStore.shared) {
        // The server merges the cards, so two players cannot use the same one
        canvasStore.merge(props.id, droppedId ?? null, secondTitle).then(data => {
          addToResources(data.result, data.emoji, data.isDiscovery)
          triggerCombinationEvent()
        }).catch(error => console.error('Merge failed:', error))
        return
      }

      if(droppedId){
        removeBox(droppedId);
      }
      store.boxes[props.id].loading = true
      let resultAnswer = store.boxes[props.id].title
      let resultEmoji = store.boxes[props.id].emoji
      let isDiscovery = false

      // Merge items: call backend and update state with result.
      // In a study session the merge goes through the session, which checks the
      // shared inventory and goal words; otherwise it is the free-play endpoint.
      const firstTitle = store.boxes[props.id].title
      const request: Promise<{result: string, emoji: string, isDiscovery?: boolean}> = sessionStore.active
        ? sessionStore.combine(firstTitle, secondTitle)
        : axios.post(`${API_BASE}/`, {
            first: firstTitle,
            second: secondTitle,
            username: isLoggedIn.value ? username.value : null
          }).then(response => response.data)

      request.then(data => {
          console.log('Sending to backend:', { first: firstTitle, second: secondTitle });
          resultAnswer = data.result !== '' ? data.result : store.boxes[props.id].title
          resultEmoji = data.emoji !== '' ? data.emoji : store.boxes[props.id].emoji
          isDiscovery = data.isDiscovery || false

        addBox({
          title: resultAnswer,
          emoji: resultEmoji,
          left: store.boxes[props.id].left,
          top: store.boxes[props.id].top
        })
        
        addToResources(resultAnswer, resultEmoji, isDiscovery)
        removeBox(props.id);
        
        // Trigger graph update after combination
        triggerCombinationEvent();
      }).catch(error => {
        console.error('Error calling backend:', error)
        // Give the card back instead of leaving it stuck on "Loading"
        if (store.boxes[props.id]) {
          store.boxes[props.id].loading = false
        }
      })
    }
  },
}));
</script>
<template>
  <div :ref="drop"
       @dblclick="props.size === 'large' && duplicateCard()"
       :class="twMerge(props.size === 'large' ? 'text-2xl space-x-2.5 py-2.5 px-4' : 'space-x-1.5 px-3 py-1','border-gray-200 bg-white shadow hover:bg-gray-100 cursor-pointer transition inline-flex items-center whitespace-nowrap font-medium border rounded-lg', collectedProps.isOver && props.size === 'large' && 'scale-110 bg-gradient-to-t from-lime-200 to-transparent')">
    <span>
      {{ emoji }}
    </span>
    <span>
      {{ title }}
    </span>
  </div>
</template>

<style scoped>

</style>