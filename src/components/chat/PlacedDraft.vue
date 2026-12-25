<script setup lang="ts">
/** A change that was put into the design, with a way to take it back. */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import type { DraftSummary } from '../../types/backend';
import { useBeside } from '../../composables/useBeside';
import { useChat } from '../../composables/useChat';
import { backend, onEvent } from '../../shared/backend';
import { headline } from '../../shared/drafts';
import DraftPreview from './DraftPreview.vue';

const props = defineProps<{ draftId: string }>();

const chat = useChat();
const { possible, openChange } = useBeside();
const draft = ref<DraftSummary | null>(null);
const open = ref(false);
const busy = ref(false);

async function load() {
  // Only the latest drafts are kept; an old chat may have none.
  const result = await backend.get_draft(props.draftId).catch(() => null);
  if (result?.draft) draft.value = result.draft;
}
onMounted(load);
onBeforeUnmount(onEvent((event) => {
  if (event.type === 'draft' || (event.type === 'tool' && event.step.name === 'kicad_undo' && !event.step.running)) void load();
}));

const undone = computed(() => draft.value?.state === 'undone');
async function undo() {
  busy.value = true;
  await chat.undo(props.draftId);
  busy.value = false;
}
</script>

<template>
  <section v-if="draft" class="card placed">
    <div class="row">
      <i :class="['dot', { off: undone }]" aria-hidden="true" />
      <button type="button" class="title" :aria-expanded="open" @click="open = !open">{{ headline(draft) }}</button>
      <button v-if="open && possible" type="button" @click="openChange(draftId)">Enlarge</button>
      <button v-if="!undone" type="button" :disabled="busy" @click="undo">Undo</button>
    </div>
    <DraftPreview v-if="open" :draft="draft" />
  </section>
</template>
