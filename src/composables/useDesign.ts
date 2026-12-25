/**
 * What the design page shows: checks, supplies, parts, orders and versions of
 * the open project.  Shared by its tabs, so that changing tabs loses nothing.
 */
import { reactive, ref, shallowRef } from 'vue';
import type {
  ApiResult, BackendApi, BackendEvent, Bom, Comparison, DesignReview, DesignVersion, OrderCheck, OrderPackage, PartChoice,
  PinoutRow, PowerRail,
} from '../types/backend';
import { onEvent } from '../shared/backend';
import { getApi, normalizeError } from './useApi';

export type DesignTab = 'overview' | 'check' | 'board' | 'parts' | 'order' | 'versions' | 'supplies';

const tab = ref<DesignTab>('overview');
/** Something that takes a while is running; only one thing at a time. */
const busy = ref(false);
/** What it is doing. */
const stage = ref('');
const error = ref('');
/** The design changed after this was made. */
const outdated = reactive({ check: false, supplies: false, parts: false, order: false });

const review = shallowRef<DesignReview | null>(null);
/** Ids of findings that the user wants to have solved together. */
const chosen = ref<string[]>([]);
const requirements = shallowRef<{ id: string; text: string }[]>([]);

const rails = shallowRef<PowerRail[] | null>(null);
const parts = shallowRef<{ reference: string; value: string }[]>([]);
const pinoutOf = ref('');
const pins = shallowRef<PinoutRow[]>([]);

const boards = ref(5);
const bom = shallowRef<Bom | null>(null);
const savedAs = ref('');
/** The part numbers that were written last, and the change to take back. */
const written = shallowRef<{ references: string[]; draftId: string } | null>(null);

const orderCheck = shallowRef<OrderCheck | null>(null);
/** Why the user accepts what stands in the way, by its id. */
const accepted = ref<Record<string, string>>({});
const orderFiles = shallowRef<OrderPackage | null>(null);

const versions = shallowRef<DesignVersion[] | null>(null);
/** Why there are none, such as a project without Git. */
const noVersions = ref('');
const comparison = shallowRef<Comparison | null>(null);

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

async function job<T extends ApiResult>(work: (api: BackendApi) => Promise<T>): Promise<T | null> {
  if (busy.value) return null;
  busy.value = true;
  try {
    return await attempt(work);
  } finally {
    busy.value = false;
    stage.value = '';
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
  rails.value = null;
  parts.value = [];
  pinoutOf.value = '';
  pins.value = [];
  bom.value = null;
  savedAs.value = '';
  written.value = null;
  orderCheck.value = null;
  accepted.value = {};
  orderFiles.value = null;
  versions.value = null;
  noVersions.value = '';
  comparison.value = null;
  error.value = '';
  Object.assign(outdated, { check: false, supplies: false, parts: false, order: false });
}

function handleEvent(event: BackendEvent) {
  switch (event.type) {
    case 'state':
      void loadCheck();
      break;
    case 'project':
      forget();
      review.value = null;
      chosen.value = [];
      void loadCheck();
      break;
    case 'review':
      review.value = event.review;
      outdated.check = false;
      break;
    case 'job':
      stage.value = event.stage;
      break;
    case 'run_finished': // the assistant may have kept a requirement
      void loadCheck();
      break;
    case 'draft': // was placed or taken back
      Object.assign(outdated, { supplies: true, parts: true, order: true });
      void loadCheck();
      break;
  }
}
onEvent(handleEvent);

async function loadSupplies() {
  const found = await job(api => api.get_power_tree());
  if (!found?.tree) return;
  rails.value = found.tree.rails;
  parts.value = found.parts ?? [];
  outdated.supplies = false;
}

async function loadPins(reference: string) {
  const found = await job(api => api.get_pinout(reference));
  if (!found?.pins) return;
  pinoutOf.value = reference;
  pins.value = found.pins;
}

async function loadBom(prices: boolean) {
  const found = await job(api => api.get_bom(boards.value, prices));
  if (!found?.bom) return;
  bom.value = found.bom;
  savedAs.value = '';
  outdated.parts = false;
}

/** Write part numbers into the schematic, all of them as one change. */
async function useParts(choices: PartChoice[]) {
  const result = await job(api => api.use_parts(choices));
  if (!result?.draft_id) return;
  written.value = { references: choices.flatMap(choice => choice.references), draftId: result.draft_id };
  await loadBom(Boolean(bom.value?.cost));
}

async function takeBackParts() {
  const draftId = written.value?.draftId;
  if (!draftId || !(await job(api => api.undo_draft(draftId)))?.success) return;
  written.value = null;
  await loadBom(Boolean(bom.value?.cost));
}

async function saveBom(style: 'general' | 'jlcpcb') {
  const saved = await job(api => api.save_bom(boards.value, style));
  if (saved?.path) savedAs.value = saved.path;
}

function showCheck(check: OrderCheck) {
  orderCheck.value = check;
  outdated.order = false;
  // An id changes with what was found, so a reason never covers something new.
  const ids = new Set(check.items.map(item => item.id));
  accepted.value = Object.fromEntries(Object.entries(accepted.value).filter(([id]) => ids.has(id)));
}

async function checkOrder() {
  const found = await job(api => api.check_order());
  if (found?.check) showCheck(found.check);
}

async function makeOrder(options: { jlcpcb: boolean; drawing: boolean; step: boolean }) {
  orderFiles.value = null;
  const made = await job(api => api.make_order_files(accepted.value, options.jlcpcb, options.drawing, options.step));
  if (made?.check) showCheck(made.check);
  if (made?.package) orderFiles.value = made.package;
}

async function loadVersions() {
  versions.value = (await job(api => api.list_design_versions()))?.versions ?? [];
  // The overview asks too, and a project without Git is no error there.
  noVersions.value = error.value;
  error.value = '';
}

async function compareWith(version: string) {
  const found = await job(api => api.compare_design(version, true));
  if (found?.comparison) comparison.value = found.comparison;
}

export function useDesign() {
  return {
    tab, busy, stage, error, outdated, review, chosen, requirements, rails, parts, pinoutOf, pins, boards, bom,
    savedAs, written, orderCheck, accepted, orderFiles, versions, noVersions, comparison,
    loadCheck, loadSupplies, loadPins, loadBom, useParts, takeBackParts, saveBom, checkOrder, makeOrder, loadVersions, compareWith,
    stop: () => attempt(api => api.cancel_design_job()),
    startCheck: (withModel: boolean) => attempt(api => api.start_review(withModel)),
    stopCheck: () => attempt(api => api.cancel_review()),
    dismiss: (id: string, reason: string) => attempt(api => api.dismiss_finding(id, reason)),
    restore: (id: string) => attempt(api => api.restore_finding(id)),
    show: (references: string[], nets: string[] = [], ids: string[] = [], board: boolean | null = null) => (
      attempt(api => api.show_in_kicad(references, nets, ids, board))
    ),
    openFolder: (folder: string) => attempt(api => api.open_order_folder(folder)),
    async removeRequirement(id: string) {
      await attempt(api => api.remove_requirement(id));
      await loadCheck();
    },
  };
}
