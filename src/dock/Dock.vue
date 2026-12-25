<script setup lang="ts">
/** The dock: the chat beside KiCad, which knows what is selected there, and pages for parts, the board and the check. */
import { computed, ref, watch } from 'vue';
import BesideChat from '../components/beside/BesideChat.vue';
import ChatPane from '../components/chat/ChatPane.vue';
import DesignCheck from '../components/design/DesignCheck.vue';
import Notices from '../components/Notices.vue';
import { provideAround } from '../composables/useAround';
import { useBoard } from '../composables/useBoard';
import { useDesign } from '../composables/useDesign';
import { useObserved } from '../composables/useObserved';
import { place } from '../shared/backend';
import { nameOf } from '../shared/drafts';
import { errorsOf } from '../shared/findings';
import type { DockView } from '../types/backend';
import BoardActions from './BoardActions.vue';
import BoardPage from './BoardPage.vue';
import PartActions from './PartActions.vue';
import { parts } from './parts';
import PartsPage from './PartsPage.vue';
import { useDock } from './useDock';

const { view, earlier, chat, documents, projectName, otherProject, hasBoardPage, useProject, ask, openMainWindow, draftBoard } = useDock();
const board = useObserved(useBoard());
const { review, error } = useDesign();

provideAround({
  chatShown: computed(() => view.value === 'chat'), forDevelopers: ref(false), ask, draftBoard,
  openSettings: (provider = '') => openMainWindow(provider),
  review: () => void chat.value.review(),
  openChat() {
    earlier.value = false;
    view.value = 'chat';
  },
  showDrawn(name) {
    view.value = 'parts';
    void parts.openDrawn(name);
  },
});

watch([hasBoardPage, () => chat.value.project], ([has, project]) => { if (has && project) void board.value.read(); }, { immediate: true });

const pane = ref<InstanceType<typeof ChatPane> | null>(null);
function newChat() {
  view.value = 'chat';
  void pane.value?.newChat();
}

const VIEWS: [DockView, string][] = [['chat', 'Chat'], ['parts', 'Parts'], ['board', 'Board'], ['check', 'Check']];
/** What each page has to say while another one is shown. */
const hints = computed<Record<DockView, string>>(() => {
  const { occupied, busy } = chat.value;
  const run = busy ? chat.value.run : chat.value.elsewhere;
  const errors = errorsOf(review.value?.findings ?? []).length;
  return {
    chat: view.value === 'chat' || !occupied ? '' : run?.approval || run?.question ? 'waits for you' : '…',
    parts: '',
    board: board.value.count ? String(board.value.count) : '',
    check: review.value?.running ? '…' : errors ? String(errors) : '',
  };
});
const tabs = computed(() => VIEWS.filter(([name]) => name !== 'board' || hasBoardPage.value));
</script>

<template>
  <div class="dock">
    <header>
      <div class="row">
        <span class="project" :title="chat.project ?? ''">{{ projectName || 'No project' }}</span>
        <button type="button" @click="newChat">New chat</button>
        <button type="button" @click="openMainWindow()">Open KiAssist</button>
      </div>
      <div v-if="otherProject" class="row other">
        <span>KiCad shows {{ otherProject.project_name || nameOf(otherProject.file) }}.</span>
        <button type="button" :disabled="chat.occupied" @click="useProject(otherProject)">Work on it</button>
      </div>
      <nav class="tabs" aria-label="Pages">
        <button v-for="[name, title] in tabs" :key="name" type="button" :aria-pressed="view === name" @click="view = name">
          {{ title }}<span v-if="hints[name]" class="badge">{{ hints[name] }}</span>
        </button>
        <button v-if="view === 'chat'" type="button" class="end" :aria-pressed="earlier" @click="earlier = !earlier">Earlier chats</button>
      </nav>
    </header>

    <!-- The chat stays, so that a reply goes on while another page is shown. -->
    <BesideChat v-show="view === 'chat'"><ChatPane ref="pane" v-model:earlier="earlier">
      <template #empty>
        <p v-if="documents.length || place === 'panel'">Select something in KiCad and say what should happen with it, or ask about the design.</p>
        <p v-else>No design is open in KiCad, or its API is off. KiAssist’s settings under “KiCad” show how to connect.</p>
        <p class="quiet">You see every change before it goes into your design.</p>
      </template>
    </ChatPane></BesideChat>
    <template v-if="view !== 'chat'">
      <!-- Each page starts at its top. -->
      <main :key="view">
        <PartsPage v-if="view === 'parts'" />
        <BoardPage v-else-if="view === 'board'" />
        <div v-else class="check">
          <p v-if="error" class="problem" role="alert">{{ error }}</p>
          <DesignCheck v-if="chat.project" />
          <p v-else class="quiet">Open a project first.</p>
        </div>
      </main>
      <div>
        <p v-if="chat.asked" class="notice" role="status">
          The assistant does {{ chat.asked === 1 ? 'this' : `these ${chat.asked} things` }} after the running reply.
          <button type="button" class="link" @click="view = 'chat'">Go to the chat</button>
        </p>
        <Notices :model="view === 'check'" />
        <PartActions v-if="view === 'parts'" />
        <BoardActions v-else-if="view === 'board'" />
      </div>
    </template>
  </div>
</template>
