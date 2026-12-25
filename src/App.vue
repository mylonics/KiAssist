<script setup lang="ts">
/** The main window: its pages, and the log for developers beside them. */
import { onMounted, watch } from 'vue';
import AppRail from './components/AppRail.vue';
import ChatPage from './components/chat/ChatPage.vue';
import DesignView from './components/DesignView.vue';
import DeveloperLog from './components/DeveloperLog.vue';
import LibrariesPage from './components/LibrariesPage.vue';
import PartsPage from './components/parts/PartsPage.vue';
import SettingsPage from './components/settings/SettingsPage.vue';
import StartPage from './components/StartPage.vue';
import { moveOldSettings } from './composables/oldSettings';
import { waitForApi } from './composables/useApi';
import { useKiCadSetup } from './composables/useKiCadSetup';
import { useProviders } from './composables/useProviders';
import { useWindow } from './composables/useWindow';

const { page, forDevelopers } = useWindow();
const setup = useKiCadSetup();
const providers = useProviders();

const STARTED = 'kiassist-started';
/** The first start shows what there is to set up, unless all of it is there. */
onMounted(async () => {
  if (!await waitForApi()) return;
  void moveOldSettings();
  await Promise.all([setup.check(), providers.loadProviders()]);
  if (localStorage.getItem(STARTED) || page.value !== 'chat') return;
  if (setup.ready.value && providers.currentProviderInfo.value?.ready) localStorage.setItem(STARTED, 'yes');
  else page.value = 'start';
});
watch(page, (_now, before) => { if (before === 'start') localStorage.setItem(STARTED, 'yes'); });
</script>

<template>
  <div :class="['window', { 'with-log': forDevelopers }]">
    <AppRail />
    <main>
      <!-- The chat stays, so that a reply goes on while another page is shown. -->
      <ChatPage v-show="page === 'chat'" />
      <PartsPage v-if="page === 'parts'" />
      <DesignView v-else-if="page === 'design'" />
      <LibrariesPage v-else-if="page === 'libraries'" />
      <SettingsPage v-else-if="page === 'settings'" />
      <StartPage v-else-if="page === 'start'" />
    </main>
    <DeveloperLog v-if="forDevelopers" />
  </div>
</template>
