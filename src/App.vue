<script setup lang="ts">
/** The main window: its pages, and the log for developers beside them. */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import AppRail from './components/AppRail.vue';
import ChatPage from './components/chat/ChatPage.vue';
import DesignView from './components/DesignView.vue';
import DeveloperLog from './components/DeveloperLog.vue';
import LibrariesPage from './components/LibrariesPage.vue';
import PartsPage from './components/parts/PartsPage.vue';
import SettingsPage from './components/settings/SettingsPage.vue';
import StartPage from './components/StartPage.vue';
import SwitchProject from './components/SwitchProject.vue';
import { moveOldSettings } from './composables/oldSettings';
import { waitForApi } from './composables/useApi';
import { provideAround } from './composables/useAround';
import { useBeside } from './composables/useBeside';
import { useBoard } from './composables/useBoard';
import { useChat } from './composables/useChat';
import { useDesign } from './composables/useDesign';
import { useKiCadSetup } from './composables/useKiCadSetup';
import { useObserved } from './composables/useObserved';
import { partsPage } from './composables/usePartsPage';
import { useProviders } from './composables/useProviders';
import { useWindow } from './composables/useWindow';
import { onEvent } from './shared/backend';

const { page, forDevelopers, logEntry, ask, openSettings } = useWindow();
const { tab } = useDesign();
const { openChange } = useBeside();
provideAround({
  chatShown: computed(() => page.value === 'chat'), forDevelopers, ask,
  openSettings: provider => openSettings('assistant', provider),
  showDrawn(name) {
    page.value = 'parts';
    void partsPage.openDrawn(name);
  },
  draftBoard() {
    tab.value = 'board';
    page.value = 'design';
    void useBoard().draftUpdate();
  },
  review: () => openChange(),
  openChat: () => { page.value = 'chat'; },
  showLog: (id) => { logEntry.value = { id }; },
});
/** The dock asked for the settings. */
onBeforeUnmount(onEvent((event) => { if (event.type === 'settings') openSettings('assistant', event.provider); }));
const setup = useKiCadSetup();
const providers = useProviders();

/** Something was asked from another page while a reply runs, so it waits. */
const chat = useObserved(useChat());
const waiting = computed(() => chat.value.asked);
const said = ref(false);
let timer: ReturnType<typeof setTimeout> | undefined;
watch(waiting, (now, before) => {
  clearTimeout(timer);
  said.value = now > before && page.value !== 'chat';
  if (said.value) timer = setTimeout(() => { said.value = false; }, 6_000);
});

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
    <SwitchProject />
    <p v-if="said && page !== 'chat'" class="said" role="status">
      The assistant does this after the running reply.
      <button type="button" class="link" @click="page = 'chat'">Go to the chat</button>
    </p>
  </div>
</template>

<style scoped>
.said {
  position: fixed;
  z-index: 30;
  inset-block-end: 20px;
  inset-inline-start: 50%;
  display: flex;
  gap: 12px;
  padding: 10px 14px;
  translate: -50%;
  border: 1px solid var(--edge);
  border-radius: 8px;
  background: var(--bg);
  box-shadow: 0 6px 24px rgb(0 0 0 / 0.18);
}
</style>
