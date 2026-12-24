/**
 * What the design view shows of the open project: its check and requirements.
 */
import { reactive, ref, shallowRef } from 'vue';
import type { ApiResult, BackendApi, BackendEvent, DesignReview } from '../types/backend';
import { onEvent } from '../shared/backend';
import { getApi, normalizeError } from './useApi';

export type DesignTab = 'check';

const isOpen = ref(false);
const tab = ref<DesignTab>('check');
const error = ref('');
/** The design changed after this was made. */
const outdated = reactive({ check: false });

const review = shallowRef<DesignReview | null>(null);
const requirements = shallowRef<{ id: string; text: string }[]>([]);

async function attempt<T extends ApiResult>(work: (api: BackendApi) => Promise<T>): Promise<T | null> {
  const api = getApi();
  if (!api) return null;
  error.value = '';
  try {
    const result = await work(api);
    if (!result.success && !result.cancelled) error.value = result.error || 'This did not work.';
    return result;
  } catch (reason) {
    error.value = normalizeError(reason);
    return null;
  }
}

async function loadCheck() {
  const found = await attempt(api => api.get_review());
  if (found?.review) {
    review.value = found.review;
    outdated.check = found.outdated;
  }
  requirements.value = (await getApi()?.get_requirements().catch(() => null))?.requirements ?? [];
}

function forget() {
  error.value = '';
  outdated.check = false;
}

async function open(at?: DesignTab) {
  if (at) tab.value = at;
  isOpen.value = true;
  await loadCheck();
}

function handleEvent(event: BackendEvent) {
  switch (event.type) {
    case 'state':
      if (isOpen.value) void loadCheck();
      break;
    case 'project':
      forget();
      review.value = null;
      if (isOpen.value) void loadCheck();
      break;
    case 'review':
      review.value = event.review;
      outdated.check = false;
      break;
    case 'draft': // was placed or taken back
      if (isOpen.value) void loadCheck();
      break;
  }
}
onEvent(handleEvent);

export function useDesign() {
  return {
    isOpen, tab, error, outdated, review, requirements, open, loadCheck,
    close: () => { isOpen.value = false; },
    startCheck: (withModel: boolean) => attempt(api => api.start_review(withModel)),
    stopCheck: () => attempt(api => api.cancel_review()),
    dismiss: (id: string, reason: string) => attempt(api => api.dismiss_finding(id, reason)),
    restore: (id: string) => attempt(api => api.restore_finding(id)),
    show: (references: string[], nets: string[] = [], ids: string[] = [], board: boolean | null = null) => (
      attempt(api => api.show_in_kicad(references, nets, ids, board))
    ),
    async removeRequirement(id: string) {
      await attempt(api => api.remove_requirement(id));
      await loadCheck();
    },
  };
}
