/** What stands beside the chat: a change, a page of a datasheet, or the curves of a simulation. */
import { ref, shallowRef } from 'vue';
import type { PictureComment, StreamToolEntry } from '../types/backend';
import { firstPage, type SheetPlace } from '../shared/sheets';

export type BesidePage = 'change' | 'sheet' | 'curves';

/** False in a window that has no place for it. */
const possible = ref(false);
const page = ref<BesidePage | null>(null);
/** A change that was placed, or empty for the one that waits for an answer. */
const draftId = ref('');
const sheet = shallowRef<SheetPlace | null>(null);
const simulation = ref('');

/** What the user writes on the pictures of the change that waits. */
const comments = ref<PictureComment[]>([]);
let commented = '';

function openChange(id = '') {
  draftId.value = id;
  page.value = 'change';
}
function openSheet(place: SheetPlace) {
  sheet.value = place;
  page.value = 'sheet';
}
function openCurves(id: string) {
  simulation.value = id;
  page.value = 'curves';
}
/** Open what a step shows. */
function openStep(step: StreamToolEntry) {
  const place = firstPage(step);
  if (place) openSheet(place);
  else if (step.shows && 'simulation' in step.shows) openCurves(step.shows.simulation);
}
/** Another chat is shown. */
function clear() {
  page.value = null;
  sheet.value = null;
  draftId.value = simulation.value = '';
}

export const useBeside = () => ({ possible, page, draftId, sheet, simulation, openChange, openSheet, openCurves, openStep, clear });

/** The comments on the change that waits as *request*.  They stay while the user looks at something else. */
export function useComments(request: string) {
  if (commented !== request) {
    commented = request;
    comments.value = [];
  }
  return comments;
}
