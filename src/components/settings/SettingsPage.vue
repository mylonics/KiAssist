<script setup lang="ts">
/** The settings.  Each one is saved as it is changed. */
import { computed } from 'vue';
import { useWindow, type SettingsSection } from '../../composables/useWindow';
import AssistantSettings from './AssistantSettings.vue';
import DeveloperSettings from './DeveloperSettings.vue';
import KiCadSettings from './KiCadSettings.vue';
import NewPartSettings from './NewPartSettings.vue';
import RoutingSettings from './RoutingSettings.vue';

const { section } = useWindow();

const SECTIONS: { id: SettingsSection; name: string; view: object }[] = [
  { id: 'assistant', name: 'Assistant', view: AssistantSettings },
  { id: 'kicad', name: 'KiCad', view: KiCadSettings },
  { id: 'parts', name: 'New parts', view: NewPartSettings },
  { id: 'routing', name: 'Routing', view: RoutingSettings },
  { id: 'developers', name: 'For developers', view: DeveloperSettings },
];
const shown = computed(() => SECTIONS.find(entry => entry.id === section.value) ?? SECTIONS[0]);
</script>

<template>
  <div class="two settings">
    <nav aria-label="Settings">
      <button v-for="entry in SECTIONS" :key="entry.id" type="button" :aria-current="entry === shown ? 'true' : undefined" @click="section = entry.id">
        {{ entry.name }}
      </button>
    </nav>
    <div>
      <h2>{{ shown.name }}</h2>
      <component :is="shown.view" />
    </div>
  </div>
</template>

<style scoped>
.settings {
  grid-template-columns: 180px minmax(0, 1fr);
}
/* The width of a line that is read easily. */
.settings > div > * {
  max-width: 720px;
}
</style>
