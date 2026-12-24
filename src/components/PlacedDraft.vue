<script setup lang="ts">
/** A change that was put into the design, with a way to take it back. */
import { computed, onMounted, onUnmounted, ref } from 'vue';
import type { DraftSummary } from '../types/backend';
import { getApi } from '../composables/useApi';
import { onEvent } from '../shared/backend';
import DraftPreview from './DraftPreview.vue';

const props = defineProps<{ draftId: string }>();

const draft = ref<DraftSummary | null>(null);
const open = ref(false);
const busy = ref(false);
const error = ref('');

async function load() {
  const result = await getApi()?.get_draft(props.draftId).catch(() => undefined);
  // Drafts live as long as the app; an old chat has none.
  if (result?.success && result.draft) draft.value = result.draft;
}
onMounted(load);
// Taken back in another window, or by the assistant.
onUnmounted(onEvent((event) => {
  if (event.type === 'draft' || (event.type === 'tool' && event.step.name === 'kicad_undo' && !event.step.running)) void load();
}));

const title = computed(() => {
  if (!draft.value) return '';
  const [first, ...more] = draft.value.changes;
  return more.length ? `${first} and ${more.length} more` : first;
});
const undone = computed(() => draft.value?.state === 'undone');

async function undo() {
  busy.value = true;
  error.value = '';
  const result = await getApi()?.undo_draft(props.draftId).catch((reason: unknown) => ({ success: false, error: String(reason) }));
  busy.value = false;
  if (result && !result.success) error.value = result.error ?? 'This could not be undone.';
  await load();
}
</script>

<template>
  <section v-if="draft" class="placed">
    <header>
      <span class="state">{{ undone ? 'Taken back' : 'In the design' }}</span>
      <button class="title" :aria-expanded="open" @click="open = !open">{{ title }}</button>
      <button v-if="!undone" class="undo" :disabled="busy" @click="undo">Undo</button>
    </header>
    <p v-if="error" role="alert">{{ error }}</p>
    <DraftPreview v-if="open" :draft="draft" />
  </section>
</template>

<style scoped>
.placed {
  margin: 0.5rem 0;
  padding: 0.5rem 0.75rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-primary);
  color: var(--text-primary);
  font-size: 0.875rem;
}
header {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: baseline;
}
.state {
  color: var(--text-secondary);
  font-size: 0.8125rem;
}
.title {
  flex: 1 1 10rem;
  padding: 0;
  border: 0;
  background: none;
  color: inherit;
  font: inherit;
  text-align: left;
  overflow-wrap: anywhere;
  cursor: pointer;
}
.title:hover {
  text-decoration: underline;
}
.undo {
  padding: 0.25rem 0.625rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-secondary);
  color: inherit;
  font-size: 0.8125rem;
  cursor: pointer;
}
.undo:disabled {
  opacity: 0.6;
  cursor: default;
}
p {
  margin: 0.375rem 0;
  color: #c4522b;
}
.draft {
  margin-top: 0.5rem;
}
button:focus-visible {
  outline: 2px solid var(--accent-color);
  outline-offset: 2px;
}
</style>
