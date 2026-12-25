<script setup lang="ts">
/** The pages of the window, the project they are about, and its chats. */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useChat } from '../composables/useChat';
import { useDesign } from '../composables/useDesign';
import { useKiCadSetup } from '../composables/useKiCadSetup';
import { useObserved } from '../composables/useObserved';
import { useProject, type Project } from '../composables/useProject';
import { useProviders } from '../composables/useProviders';
import { useWindow, type Page } from '../composables/useWindow';
import { errorsOf } from '../shared/findings';
import ChatList from './chat/ChatList.vue';

const PAGES: { id: Page; name: string; icon: string }[] = [
  { id: 'chat', name: 'Chat', icon: 'M2.5 3.5h11v7h-6l-3 2.5v-2.5h-2z' },
  { id: 'parts', name: 'Parts', icon: 'M4.5 4.5h7v7h-7zM6.5 4.5v-2M9.5 4.5v-2M6.5 13.5v-2M9.5 13.5v-2' },
  { id: 'design', name: 'Design', icon: 'M2.5 4l1.2 1.2L6 3M8 4.2h5.5M2.5 10.5l1.2 1.2L6 9.5M8 10.7h5.5' },
  { id: 'libraries', name: 'Libraries', icon: 'M3 3v10M6 3v10M9 3.2l3.6 9.4' },
  { id: 'settings', name: 'Settings', icon: 'M2.5 5h6M11.5 5h2M2.5 11h2M7.5 11h6M10 3.4v3.2M6 9.4v3.2' },
];
const SHOWN_RECENT = 6;

const { page, showChat } = useWindow();
const { project, others, loaded, error, choose, browse, describing, waiting, describe } = useProject();
const { status: setup, ready } = useKiCadSetup();
const { review } = useDesign();
const errors = computed(() => errorsOf(review.value?.findings ?? []).length);

/** How many steps of the first start are left; they can be done at any time. */
const { providersLoaded, providerReady, currentProviderInfo } = useProviders();
const stepsLeft = computed(() => [
  setup.value && !ready.value,
  providersLoaded.value && !providerReady.value && !currentProviderInfo.value?.agent?.checking,
  loaded.value && !project.value,
].filter(Boolean).length);

// ------------------------------------- what the chat does while another page is shown
const chat = useObserved(useChat());
/** How the last reply ended that the user has not seen. */
const unseen = ref<'' | 'answered' | 'failed'>('');
watch(() => chat.value.run, (run) => {
  if (!run) return; // the reply is part of the chat now
  if (!run.done) unseen.value = '';
  else if (page.value !== 'chat' && !run.cancelled) unseen.value = run.error ? 'failed' : 'answered';
});
watch(page, (now) => { if (now === 'chat') unseen.value = ''; });
const hint = computed(() => {
  const { occupied, busy, elsewhere } = chat.value;
  const run = busy ? chat.value.run : elsewhere;
  if (page.value === 'chat') return '';
  if (occupied && (run?.approval || run?.question) || describing.value === 'questioning') return 'waits for you';
  return occupied || waiting.value ? 'working' : unseen.value;
});

async function newChat() {
  // An empty chat is a new one already.
  if (chat.value.history.length || chat.value.run) await chat.value.newChat();
  showChat();
}

/** One sentence about what KiCad does with the project. */
const state = computed(() => {
  const now = project.value;
  if (describing.value === 'extracting') return 'Reading the design…';
  if (describing.value === 'refining') return 'Thinking of questions…';
  if (describing.value === 'generating') return 'Writing the description…';
  if (!now) return loaded.value ? 'Open one to begin' : 'Looking for KiCad…';
  if (now.busy) return 'KiCad waits for an answer to one of its dialogs';
  if (now.schematicOpen && now.boardOpen) return 'Schematic and board are open in KiCad';
  if (now.schematicOpen) return 'The schematic is open in KiCad';
  if (now.boardOpen) return 'The board is open in KiCad';
  return now.open ? 'Open in KiCad' : 'Not open in KiCad';
});
const inKiCad = computed(() => Boolean(project.value?.open));

const menuOpen = ref(false);
const allRecent = ref(false);
const area = ref<HTMLElement | null>(null);

function take(next: Project) {
  choose(next);
  menuOpen.value = false;
}
function run(action: () => unknown) {
  menuOpen.value = false;
  void action();
}
function closeMenu(event: Event) {
  if (event instanceof KeyboardEvent ? event.key === 'Escape' : !area.value?.contains(event.target as Node)) menuOpen.value = false;
}
onMounted(() => {
  document.addEventListener('pointerdown', closeMenu);
  document.addEventListener('keydown', closeMenu);
});
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', closeMenu);
  document.removeEventListener('keydown', closeMenu);
});
</script>

<template>
  <nav class="rail" aria-label="KiAssist">
    <p class="brand"><img src="/kiassist.svg" alt="" width="20" height="20"> <b>KiAssist</b></p>
    <div ref="area" class="project">
      <button type="button" class="name" aria-haspopup="true" :aria-expanded="menuOpen" :title="project?.path" @click="menuOpen = !menuOpen">
        <b>{{ project?.name ?? 'No project' }}</b>
        <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 6.5l4 4 4-4" /></svg>
      </button>
      <p :title="state"><i :class="['dot', { off: !inKiCad, busy: waiting }]" aria-hidden="true" /> <span class="state">{{ state }}</span></p>
      <button v-if="stepsLeft && page !== 'start'" type="button" class="link" @click="page = 'start'">Finish setup, {{ stepsLeft }} left</button>
      <p v-if="error" class="problem" role="alert">{{ error }}</p>

      <div v-if="menuOpen" class="menu">
        <template v-if="others.open.length">
          <h4>Open in KiCad</h4>
          <button v-for="one in others.open" :key="one.path" type="button" :title="one.path" @click="take(one)">{{ one.name }}</button>
        </template>
        <template v-if="others.recent.length">
          <h4>Recent</h4>
          <button
            v-for="one in allRecent ? others.recent : others.recent.slice(0, SHOWN_RECENT)" :key="one.path"
            type="button" :title="one.path" @click="take(one)"
          >{{ one.name }}</button>
          <button v-if="!allRecent && others.recent.length > SHOWN_RECENT" type="button" class="quiet" @click="allRecent = true">
            {{ others.recent.length - SHOWN_RECENT }} more
          </button>
        </template>
        <hr v-if="others.open.length || others.recent.length">
        <button type="button" @click="run(browse)">Open another project…</button>
        <button v-if="project" type="button" :disabled="waiting || describing === 'questioning'" @click="run(describe); page = 'chat'">
          Describe this project…
          <small class="quiet">KiAssist reads the design and asks what it is for, so that answers fit it</small>
        </button>
      </div>
    </div>

    <template v-for="entry in PAGES" :key="entry.id">
      <!-- A small window has no room for them; the page of the chat shows them there. -->
      <section v-if="entry.id === 'settings'" class="chats" aria-label="Chats">
        <header class="row"><h4>Chats</h4><button type="button" class="link" @click="newChat">New chat</button></header>
        <div class="scrolls"><ChatList @open="showChat" /></div>
      </section>
      <button type="button" :class="['page-link', entry.id]" :aria-current="page === entry.id ? 'page' : undefined" @click="page = entry.id">
        <svg viewBox="0 0 16 16" aria-hidden="true"><path :d="entry.icon" /></svg><span>{{ entry.name }}</span>
        <span v-if="entry.id === 'chat' && hint" :class="['hint', hint]" role="status">{{ hint }}</span>
        <span v-if="entry.id === 'design' && errors" class="count" :title="`${errors} ${errors === 1 ? 'error' : 'errors'}`">{{ errors }}</span>
      </button>
    </template>
  </nav>
</template>

<style scoped>
.rail {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-height: 0;
  padding: 10px 8px;
  border-inline-end: 1px solid var(--line);
  background: var(--raised);
}
.brand {
  display: flex;
  gap: 7px;
  align-items: center;
  padding: 0 8px 8px;
}
.brand img {
  display: block;
}
.project {
  position: relative;
  margin-bottom: 10px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line);
}
.project > p,
.project > .link {
  padding-inline: 8px;
  font-size: 12px;
  line-height: 1.4;
}
.project > p {
  color: var(--muted);
}
.project > .problem {
  color: var(--bad);
  overflow-wrap: anywhere;
}
.project button,
.page-link {
  border: 0;
  background: none;
  text-align: start;
}
.project button:hover:not(:disabled, .link),
.page-link:hover:not([aria-current]) {
  background: color-mix(in srgb, var(--ink) 6%, transparent);
}
svg {
  flex: none;
  width: 16px;
  height: 16px;
  fill: none;
  stroke: currentcolor;
  stroke-width: 1.5;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.name {
  display: flex;
  gap: 4px;
  align-items: center;
  width: 100%;
  padding: 5px 8px;
}
.name b {
  min-width: 0;
  overflow: hidden;
  font-size: 14px;
  text-overflow: ellipsis;
}
.name svg {
  margin-inline-start: auto;
}
.page-link {
  display: flex;
  gap: 9px;
  align-items: center;
  padding: 7px 8px;
}
.page-link[aria-current] {
  background: var(--tint);
  color: var(--accent);
  font-weight: 600;
}
/* The chats take what the pages leave. */
.chats {
  display: grid;
  flex: 1;
  grid-template-rows: auto minmax(0, 1fr);
  min-height: 0;
  margin-top: 8px;
  padding-top: 10px;
  border-top: 1px solid var(--line);
}
.chats > header {
  justify-content: space-between;
  padding-inline: 8px;
}
.chats > .scrolls {
  margin-inline: -8px;
  padding: 4px 8px 6px;
  overflow: hidden auto;
}
.count,
.hint {
  margin-inline-start: auto;
  padding: 0 6px;
  border-radius: 8px;
  background: var(--bad);
  color: var(--bg);
  font-size: 11px;
  font-weight: 600;
}
.hint {
  flex: none;
  padding-inline: 5px;
  background: var(--accent);
  color: var(--on-accent);
}
.hint.working {
  background: none;
  color: var(--muted);
  font-weight: 400;
}
.hint.failed {
  background: var(--bad);
  color: var(--bg);
}
.menu {
  position: absolute;
  z-index: 20;
  inset-block-start: 34px;
  inset-inline-start: 0;
  display: grid;
  width: 264px;
  max-height: calc(100vh - 80px);
  padding: 6px;
  overflow-y: auto;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--bg);
  box-shadow: 0 6px 24px rgb(0 0 0 / 0.18);
}
.menu h4 {
  padding: 6px 8px 2px;
}
.menu button {
  padding: 6px 8px;
  overflow-wrap: anywhere;
}
.menu small {
  display: block;
  font-size: 12px;
}
.menu hr {
  width: 100%;
  margin: 6px 0;
  border: 0;
  border-top: 1px solid var(--line);
}
/* In a small window each page is its icon with its name below. */
@media (max-width: 900px) {
  .rail {
    padding-inline: 4px;
  }
  .brand {
    justify-content: center;
    padding-inline: 0;
  }
  .brand b,
  .state {
    position: absolute;
    clip-path: inset(50%);
  }
  .project > p,
  .project > .link {
    width: 100%;
    padding-inline: 2px;
    font-size: 11px;
    text-align: center;
  }
  .name {
    gap: 0;
    padding: 4px 2px;
  }
  .name b {
    font-size: 12px;
    white-space: nowrap;
  }
  .name svg {
    width: 12px;
  }
  .chats {
    display: none;
  }
  .settings {
    margin-top: auto;
  }
  .page-link {
    position: relative;
    flex-direction: column;
    gap: 2px;
    padding: 7px 2px;
    font-size: 11px;
  }
  .count,
  .hint {
    flex: 0 1 auto;
    margin: 0;
    line-height: 1.4;
    text-align: center;
  }
  .count {
    position: absolute;
    inset: 3px 6px auto auto;
  }
}
</style>
