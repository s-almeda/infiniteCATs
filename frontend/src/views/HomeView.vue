<script setup lang="ts">
import Example from "@/components/Example.vue";
import ItemCard from "@/components/ItemCard.vue";
import Resource from "@/components/Resource.vue";
import AvaliableResources from "@/components/AvailableResources.vue";
import Container from "@/components/Container.vue";
import Graph from "@/components/Graph.vue";
import WelcomeModal from "@/components/WelcomeModal.vue";
import SessionPanel from "@/components/SessionPanel.vue";
import { computed, onMounted, onBeforeUnmount } from "vue";
import { useUserStore } from "@/stores/useUserStore";
import { useResourcesStore } from "@/stores/useResourcesStore";
import { useSessionStore } from "@/stores/useSessionStore";
import { useCanvasStore } from "@/stores/useCanvasStore";

const urlParams = new URLSearchParams(window.location.search);
const showGraph = computed(() => urlParams.get('graph') === 'true');

const userStore = useUserStore();
const resourcesStore = useResourcesStore();
const sessionStore = useSessionStore();
const canvasStore = useCanvasStore();

onMounted(async () => {
    if (userStore.hasSessionLink) {
        // Study session: the inventory, goals and chat come from the session
        await sessionStore.join();
        // Also needed when coming back from another page, where the canvas stopped syncing
        canvasStore.start();
    } else if (userStore.isLoggedIn && userStore.username) {
        await resourcesStore.loadUserMaterials(userStore.username);
    }
});

onBeforeUnmount(() => {
    sessionStore.stopPolling();
    canvasStore.stop();
});
</script>

<template>
  <WelcomeModal></WelcomeModal>
  <SessionPanel v-if="userStore.hasSessionLink"></SessionPanel>
  <Example></Example>
  <Graph v-if="showGraph"></Graph>
</template>
