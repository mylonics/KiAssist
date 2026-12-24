/**
 * The search for a part.  Kept outside the view, so that the results are still
 * there after a look at one of them.
 */
import { ref, shallowRef } from 'vue';
import type { BackendEvent, FoundPart, PartOrder, PartSearch } from '../types/backend';
import type { ImportedComponent } from '../types/importer';
import { onEvent } from '../shared/backend';
import { getApi, normalizeError, PROGRESS_POLL_INTERVAL_MS } from './useApi';

const isOpen = ref(false);
const words = ref('');
/** In US dollars; empty for any price. */
const maxPrice = ref<number | ''>('');
const quantity = ref(1);
const order = ref<PartOrder>('common');

const busy = ref(false);
/** A search can be stopped, the loading of a part cannot. */
const canStop = ref(false);
const stage = ref('');
const error = ref('');
const result = shallowRef<PartSearch | null>(null);
/** The LCSC numbers of the parts to compare, in the order they were chosen. */
const compared = ref<string[]>([]);

function handleEvent(event: BackendEvent) {
  if (event.type === 'job' && busy.value) stage.value = event.stage;
  if (event.type === 'project') { // what the user has is something else there
    result.value = null;
    compared.value = [];
  }
}
onEvent(handleEvent);

/** Run something slow; one at a time. */
async function run(first: string, work: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  stage.value = first;
  error.value = '';
  try {
    await work();
  } catch (reason) {
    error.value = normalizeError(reason);
  } finally {
    busy.value = false;
    stage.value = '';
  }
}

async function search() {
  const api = getApi();
  if (!api || busy.value || !words.value.trim()) return;
  canStop.value = true;
  await run('Looking at what you have', async () => {
    const found = await api.find_parts(words.value, maxPrice.value || null, quantity.value || 1, order.value);
    if (found.parts) {
      result.value = found.parts;
      compared.value = [];
    } else if (!found.cancelled) {
      error.value = found.error || 'The search did not work.';
    }
  });
  canStop.value = false;
}

async function showInKiCad(references: string[]) {
  error.value = '';
  const shown = await getApi()?.show_in_kicad(references).catch(reason => ({ success: false, error: normalizeError(reason) }));
  if (shown && !shown.success) error.value = shown.error || 'KiCad could not show it.';
}

/** Load the symbol, footprint and 3D model of a part, without writing anything yet. */
async function load(part: FoundPart, show: (component: ImportedComponent, warnings: string[]) => void) {
  const api = getApi();
  if (!api) return;
  await run(`Loading ${part.mpn}`, async () => {
    const timer = setInterval(async () => {
      const progress = await api.importer_import_progress().catch(() => null);
      if (progress?.status) stage.value = `Loading ${part.mpn}: ${progress.status.replace(/…$/, '')}`;
    }, PROGRESS_POLL_INTERVAL_MS);
    try {
      const loaded = await api.importer_import_by_part(part.mpn, '', part.lcsc);
      if (loaded.success && loaded.component) show(loaded.component, loaded.warnings ?? []);
      else error.value = loaded.error || `There is no symbol or footprint for ${part.mpn}.`;
    } finally {
      clearInterval(timer);
    }
  });
}

export function usePartSearch() {
  return {
    isOpen, words, maxPrice, quantity, order, busy, canStop, stage, error, result, compared, search, load, showInKiCad,
    open: () => { isOpen.value = true; },
    close: () => { isOpen.value = false; },
    stop: () => getApi()?.cancel_design_job(),
  };
}
