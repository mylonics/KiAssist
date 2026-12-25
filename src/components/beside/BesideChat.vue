<script setup lang="ts">
/** The chat, and beside it what it is about.  In a narrow window this covers the chat. */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useBeside, type BesidePage } from '../../composables/useBeside';
import { useChat } from '../../composables/useChat';
import { useObserved } from '../../composables/useObserved';
import ReviewQuestion from '../review/ReviewQuestion.vue';
import DatasheetPage from './DatasheetPage.vue';
import PlacedChange from './PlacedChange.vue';
import SidePage from './SidePage.vue';
import SimulationPage from './SimulationPage.vue';

const chat = useObserved(useChat());
const { possible, page, draftId, sheet, simulation, sideId, openChange, clear } = useBeside();
onMounted(() => { possible.value = true; });
onBeforeUnmount(() => { possible.value = false; });

const request = computed(() => {
  const approval = chat.value.run?.approval;
  return approval?.changes.some(change => change.draft) ? approval : null;
});
/** The user sent comments, and a corrected change comes. */
const corrected = ref(false);
const pages = computed(() => {
  const all: [BesidePage, string, boolean][] = [
    ['change', 'Change', Boolean(request.value || draftId.value || corrected.value)],
    ['sheet', 'Datasheet', Boolean(sheet.value)], ['curves', 'Simulation', Boolean(simulation.value)],
    ['side', 'Side question', Boolean(sideId.value)],
  ];
  return all.filter(([, , there]) => there);
});
function leaveChange() {
  corrected.value = false;
  draftId.value = '';
  if (page.value === 'change') page.value = pages.value.find(([name]) => name !== 'change')?.[0] ?? null;
}
watch([() => request.value?.id, () => chat.value.busy], ([id, busy], [before]) => {
  if (id && id !== before) {
    corrected.value = false;
    // The one that waits is what matters now.
    draftId.value = '';
  } else if (!id && !draftId.value && !(corrected.value && busy)) leaveChange();
});
watch([() => chat.value.sessionId, () => chat.value.project], ([session, project], [oldSession, oldProject]) => {
  if ((oldSession && session !== oldSession) || project !== oldProject) clear();
});

// The answer is part of the chat now, and stays there.
watch(() => chat.value.side?.assistant_message_id, (saved) => { if (saved && sideId.value === chat.value.side?.stream_id) sideId.value = saved; });
/** The reply asks something that the chat shows, which can be covered. */
const asks = computed(() => Boolean(chat.value.run?.question || (chat.value.run?.approval && !request.value)));

const close = () => { page.value = null; };
const area = ref<HTMLElement | null>(null);
/** What had the focus when it was opened. */
let opener: Element | null = null;
watch(page, async (now, before) => {
  if (now && before) return;
  const had = document.activeElement;
  const wasIn = area.value?.contains(had);
  if (now) opener = had;
  await nextTick();
  const back = area.value?.querySelector<HTMLElement>('.back');
  // The chat is covered, and with it what had the focus.
  if (back && getComputedStyle(back).display !== 'none') back.focus();
  else if (!now && wasIn && opener?.isConnected) (opener as HTMLElement).focus();
});
</script>

<template>
  <div class="around">
    <div :class="['room', { open: page }]">
      <slot />
      <section v-if="page" ref="area" class="beside" aria-label="Beside the chat" @keydown.esc="close">
        <header class="row">
          <button type="button" class="back" @click="close">Back to the chat</button>
          <nav class="tabs" aria-label="What to show">
            <button v-for="[name, title] in pages" :key="name" type="button" :aria-pressed="page === name" @click="page = name">
              {{ title }}<span v-if="name === 'change' && request && page !== name" class="badge">waits for you</span>
            </button>
          </nav>
          <button type="button" class="link close" @click="close">Close</button>
        </header>
        <p v-if="asks" class="notice covered" role="status">The assistant waits for you in the chat. <button type="button" class="link" @click="close">Go there</button></p>
        <template v-if="page === 'change'">
          <p v-if="request && draftId" class="notice">Another change waits for your answer. <button type="button" class="link" @click="openChange()">Show it</button></p>
          <PlacedChange v-if="draftId" :key="draftId" :draft-id="draftId" />
          <div v-else-if="request" class="change"><ReviewQuestion :key="request.id" :request="request" beside @answer="corrected = $event" /></div>
          <p v-else class="quiet still">The assistant corrects the change…</p>
        </template>
        <DatasheetPage v-if="sheet" v-show="page === 'sheet'" :place="sheet" @turn="sheet = { ...sheet, page: $event }" />
        <SidePage v-if="sideId" v-show="page === 'side'" :id="sideId" />
        <SimulationPage v-if="simulation" v-show="page === 'curves'" :id="simulation" :key="simulation" />
      </section>
    </div>
  </div>
</template>

<style scoped>
.around {
  display: grid;
  min-height: 0;
  container: around / inline-size;
}
.room {
  display: grid;
  grid-template: minmax(0, 1fr) / minmax(0, 1fr);
  min-height: 0;
}
.room > * {
  grid-area: 1 / 1;
}
/* Hidden, but as large as before, so that it keeps its place. */
.room.open > :slotted(*) {
  visibility: hidden;
}
.beside {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}
.beside > header {
  flex-wrap: wrap;
  padding: 8px 10px;
  border-bottom: 1px solid var(--line);
}
.covered {
  margin-top: 10px;
}
.still {
  padding: 14px;
}
.close {
  display: none;
  margin-inline-start: auto;
}
@container around (min-width: 820px) {
  .room.open {
    grid-template-columns: minmax(360px, 5fr) minmax(0, 6fr);
  }
  .room.open > :slotted(*) {
    visibility: visible;
  }
  .beside {
    grid-area: 1 / 2;
    border-inline-start: 1px solid var(--line);
  }
  .back,
  .covered {
    display: none;
  }
  .close {
    display: block;
  }
}
</style>
