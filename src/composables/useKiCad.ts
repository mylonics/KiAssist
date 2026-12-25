/** What is open and selected in KiCad. */
import { computed, shallowRef } from 'vue';
import type { KiCadDocument, KiCadSelection } from '../types/backend';
import { onEvent, watchKiCad } from '../shared/backend';

const documents = shallowRef<KiCadDocument[]>([]);
const selection = shallowRef<KiCadSelection | null>(null);
/** The references of the parts that are selected. */
const references = computed(() => {
  const parts = (selection.value?.items ?? []).filter(item => item.kind === 'symbol' || item.kind === 'footprint');
  return [...new Set(parts.map(item => item.reference ?? ''))].filter(reference => reference && !reference.startsWith('#'));
});
const schematicOpen = computed(() => documents.value.some(document => document.kind === 'schematic'));

let watching = false;

export function useKiCad() {
  if (!watching) {
    watching = true;
    watchKiCad();
    onEvent((event) => {
      if (event.type === 'disconnected') selection.value = null;
      if (event.type !== 'kicad') return;
      documents.value = event.documents;
      if (JSON.stringify(event.selection) !== JSON.stringify(selection.value)) selection.value = event.selection;
    });
  }
  return { documents, selection, references, schematicOpen };
}
