<script setup lang="ts">
/** Asks what to do with a new part while a different one is open. */
import { computed, onMounted, ref } from 'vue';
import type { ImportedComponent } from '../types/importer';
import { partContents, partLabel } from '../importer/combineParts';

const props = defineProps<{ open: ImportedComponent; added: ImportedComponent }>();
const emit = defineEmits<{
  (e: 'replace'): void;
  (e: 'combine'): void;
  (e: 'cancel'): void;
}>();

const openLabel = computed(() => partLabel(props.open));
const addedLabel = computed(() => partLabel(props.added));
const addedContents = computed(() => partContents(props.added).join(', ').replace(/, ([^,]*)$/, ' and $1'));

const dialog = ref<HTMLDialogElement | null>(null);
onMounted(() => dialog.value?.showModal());
</script>

<template>
  <dialog ref="dialog" class="conflict" aria-labelledby="conflict-title" @cancel.prevent="emit('cancel')">
    <h2 id="conflict-title">{{ openLabel }} is still open</h2>
    <p>
      You imported <strong>{{ addedLabel }}</strong><template v-if="addedContents"> with its {{ addedContents }}</template>.
      It does not look like the same part.
    </p>
    <div class="choices">
      <button class="choice primary" autofocus @click="emit('replace')">
        <span class="choice-title">Open {{ addedLabel }}</span>
        <span class="choice-detail">Closes {{ openLabel }}. Anything not saved to a library is lost.</span>
      </button>
      <button v-if="addedContents" class="choice" @click="emit('combine')">
        <span class="choice-title">Use its {{ addedContents }} for {{ openLabel }}</span>
        <span class="choice-detail">Keeps the name and part numbers of {{ openLabel }}.</span>
      </button>
      <button class="choice" @click="emit('cancel')">
        <span class="choice-title">Keep {{ openLabel }}</span>
        <span class="choice-detail">Discards the new import.</span>
      </button>
    </div>
  </dialog>
</template>

<style scoped>
.conflict {
  max-width: 26rem;
  margin: auto;
  padding: 1.25rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-lg);
  background: var(--bg-primary);
  color: var(--text-primary);
  box-shadow: var(--shadow-md);
}
.conflict::backdrop {
  background: rgba(0, 0, 0, 0.4);
}
h2 {
  margin: 0 0 0.5rem;
  font-size: 1rem;
  overflow-wrap: anywhere;
}
p {
  margin: 0 0 1rem;
  font-size: 0.875rem;
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
.choices {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}
.choice {
  display: flex;
  flex-direction: column;
  gap: 0.125rem;
  padding: 0.625rem 0.75rem;
  text-align: left;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-secondary);
  color: var(--text-primary);
  cursor: pointer;
  overflow-wrap: anywhere;
}
.choice:hover {
  border-color: var(--accent-color);
}
.choice:focus-visible {
  outline: 2px solid var(--accent-color);
  outline-offset: 2px;
}
.choice.primary {
  border-color: var(--accent-color);
}
.choice-title {
  font-size: 0.875rem;
  font-weight: 600;
}
.choice-detail {
  font-size: 0.8125rem;
  color: var(--text-secondary);
}
</style>
