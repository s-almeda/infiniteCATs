import {ref, type Ref} from 'vue'
import {defineStore} from 'pinia'
import {useLocalStorage} from "@vueuse/core";
import {useUserStore} from './useUserStore';
import {API_BASE} from "@/api";

export interface ResourceStoreEntry {
    title: string
    emoji: string
    isNewDiscovery?: boolean
    // Study sessions: who made the word first, and a short-lived "just arrived from a teammate" flag
    foundBy?: string | null
    isFromTeammate?: boolean
}

const BASE_RESOURCES: ResourceStoreEntry[] = [
    {title: 'Fire', emoji: '🔥'},
    {title: 'Water', emoji: '💧'},
    {title: 'Earth', emoji: '🌍'},
    {title: 'Air', emoji: '💨'},
]

export const useResourcesStore = defineStore('resources', () => {
    const userStore = useUserStore();
    
    // Generate storage key based on username (or "anonymous" if no user)
    const getStorageKey = () => {
        const username = userStore.username || 'anonymous';
        return `opencraft/resources/${username}`;
    };
    
    // In a study session the server owns the inventory (it may be shared with teammates),
    // so nothing is kept in localStorage; the session store fills this list.
    const resources: Ref<ResourceStoreEntry[]> = userStore.hasSessionLink
            ? ref(BASE_RESOURCES.map(r => ({...r})))
            : useLocalStorage<ResourceStoreEntry[]>(getStorageKey(), BASE_RESOURCES.map(r => ({...r})));
    
    const combinationCount = ref(0);
    
    function addResource(box: ResourceStoreEntry) {
        resources.value.push(box)
    }
    
    function triggerCombinationEvent() {
        combinationCount.value++;
    }

    async function loadUserMaterials(username: string) {
        try {
            const response = await fetch(`${API_BASE}/api/user-materials?username=${username}`)
            
            if (!response.ok) {
                console.error('Failed to load user materials:', response.status)
                return
            }
            
            const { materials } = await response.json()
            
            // Merge with existing materials (avoid duplicates)
            materials.forEach((mat: any) => {
                if (!resources.value.find(r => r.title === mat.name)) {
                    resources.value.push({ title: mat.name, emoji: mat.emoji })
                }
            })
        } catch (error) {
            console.error('Error loading user materials:', error)
        }
    }

    return { resources, addResource, combinationCount, triggerCombinationEvent, loadUserMaterials }
})
