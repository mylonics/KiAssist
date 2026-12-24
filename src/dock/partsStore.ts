/** Finding a part and putting it into the schematic: what the page "Parts" shows. */
import { backend, onEvent } from '../shared/backend';
import { giveToKiCad, inKiCad } from '../shared/kicadPanel';
import type { ApiResult, FoundPart, LoadedPart, PartSearch, PlacedPart, SelectedPart } from '../types/backend';
import { Observable, useObservable } from './observable';

/** What is left to do for a part that was placed. */
export interface Left {
  pins: number;
  openPins: string[];
  missingUnits: number[];
  hasBoard: boolean;
}

/** What happened with the part. */
export type Outcome =
  /** KiCad has it on the cursor. */
  | { kind: 'placing'; libId: string }
  | { kind: 'placed'; reference: string; near: string; draftId?: string; inFile: boolean; left: Left | null }
  | { kind: 'saved'; libId: string }
  | { kind: 'used'; references: string[]; number: string; draftId?: string; inFile: boolean };

const SAME = (text: string) => text.toUpperCase().replace(/[\s-]/g, '');
/** A part number of LCSC, or one word with letters and digits. */
export const isPartNumber = (words: string) => /^(?=\S*[a-z])(?=\S*\d)\S{4,}$/i.test(words.trim());

const wait = (milliseconds: number) => new Promise(resolve => setTimeout(resolve, milliseconds));

class PartsStore extends Observable {
  /** What the search box holds. */
  words = '';
  found: PartSearch | null = null;
  /** The part to place, and its entry in the search if it came from there. */
  part: LoadedPart | null = null;
  offer: FoundPart | null = null;
  outcome: Outcome | null = null;
  warnings: string[] = [];
  /** What the design says about the parts that are selected in KiCad. */
  selected: SelectedPart | null = null;
  busy = false;
  /** What is being done. */
  stage = '';
  problem = '';

  /** The references of the parts in `selected`, or of those that are being read. */
  private looking: string[] = [];
  /** Goes up when what was asked for is not wanted any more. */
  private round = 0;

  start() {
    onEvent((event) => {
      if (event.type === 'job' && this.busy) this.stage = event.stage;
      else if (event.type === 'project') this.reset();
      // The design is another one after it was changed.
      else if (event.type === 'draft') void this.look(this.looking);
      else return;
      this.changed();
    });
  }

  private reset() {
    this.round += 1;
    Object.assign(this, { found: null, part: null, offer: null, outcome: null, warnings: [], selected: null, busy: false, problem: '' });
  }

  /** Do something that takes a while.  Returns nothing when it failed or is not wanted any more. */
  private async work<T extends ApiResult>(action: () => Promise<T>): Promise<T | null> {
    const { round } = this;
    Object.assign(this, { busy: true, stage: '', problem: '' });
    this.changed();
    let result: T | null = null;
    let problem = '';
    try {
      result = await action();
      if (!result.success) problem = result.cancelled ? '' : result.error ?? 'It did not work.';
    } catch (reason) {
      problem = reason instanceof Error ? reason.message : String(reason);
    }
    if (round !== this.round) return null;
    this.busy = false;
    this.problem = problem;
    this.changed();
    return result?.success ? result : null;
  }

  stop() {
    void backend.cancel_design_job().catch(() => null);
  }

  setWords(words: string) {
    this.words = words;
    this.changed();
  }

  /** Read what the design says about the parts that are selected. */
  async look(references: string[]) {
    if (references.join() !== this.looking.join()) this.selected = null;
    this.looking = references;
    this.changed();
    if (!references.length) return;
    const result = await backend.describe_parts(references).catch(() => null);
    if (references !== this.looking) return;
    this.selected = result?.part ?? null;
    this.changed();
  }

  async search(words = this.words) {
    Object.assign(this, { words, found: null, part: null, offer: null, outcome: null, warnings: [] });
    if (!words.trim()) {
      this.changed();
      return;
    }
    if (/^C\d{3,}$/i.test(words.trim())) {
      await this.openNumber('', words.trim());
      return;
    }
    const result = await this.work(() => backend.find_parts(words, null, 1, 'common'));
    this.found = result?.parts ?? null;
    this.changed();
    // Several makers use numbers such as LM358, and then the choice is the user's.
    const exact = this.found?.found.filter(part => SAME(part.mpn) === SAME(words)) ?? [];
    if (exact.length === 1) await this.open(exact[0]);
  }

  /** Fetch a part of the search. */
  async open(offer: FoundPart) {
    this.offer = offer;
    await this.openNumber(offer.mpn, offer.lcsc);
  }

  /** Fetch a part by its number, whether the search knows it or not. */
  async openNumber(mpn: string, lcsc = '') {
    if (this.offer?.mpn !== mpn) this.offer = null;
    Object.assign(this, { part: null, outcome: null, warnings: [] });
    const result = await this.work(() => backend.load_part(mpn, lcsc));
    this.part = result?.part ?? null;
    if (!this.part) this.offer = null;
    this.changed();
  }

  /** Go back to what was found. */
  close() {
    Object.assign(this, { part: null, offer: null, outcome: null, warnings: [], problem: '' });
    this.changed();
  }

  /** Put the part into the schematic: on the cursor in KiCad's own panel, next to *near* anywhere else. */
  async place(existing: '' | 'use' | 'replace', near: string) {
    const { part } = this;
    if (!part) return;
    if (inKiCad) await this.giveToKiCad(part, existing === 'use', true);
    else this.wasPlaced(await this.work(() => backend.place_loaded_part(part.id, near, existing, Boolean(part.mismatch))));
  }

  async save() {
    const { part } = this;
    if (!part) return;
    if (inKiCad) {
      await this.giveToKiCad(part, false, false);
      return;
    }
    const result = await this.work(() => backend.save_loaded_part(part.id, part.already_there, Boolean(part.mismatch)));
    if (result) this.wasSaved(part, result.lib_id ?? '', result.warnings);
  }

  private wasSaved(part: LoadedPart, libId: string, warnings: string[] = []) {
    this.part = { ...part, already_there: true };
    this.outcome = { kind: 'saved', libId };
    this.warnings = warnings;
    this.changed();
  }

  private async giveToKiCad(part: LoadedPart, useExisting: boolean, onCursor: boolean) {
    const result = await this.work(async () => {
      const made = await backend.get_panel_part(part.id, useExisting);
      if (!made.success) return made;
      await giveToKiCad(made.assets!, onCursor);
      const saved = await backend.panel_saved_part(part.id);
      return saved.success ? made : { ...saved, lib_id: undefined };
    });
    if (!result?.lib_id) return;
    this.wasSaved(part, result.lib_id);
    if (!onCursor) return;
    const outcome: Outcome = { kind: 'placing', libId: result.lib_id };
    this.outcome = outcome;
    if (result.known) void this.waitForClick(outcome, result.known);
  }

  /** See when the user has set the part down, or put it back. */
  private async waitForClick(outcome: Outcome & { kind: 'placing' }, known: string[]) {
    let onCursor = false;
    while (this.outcome === outcome) {
      await wait(1_000);
      if (this.outcome !== outcome) return;
      const now = await backend.look_for_placed(outcome.libId, known).catch(() => null);
      if (this.outcome !== outcome) return;
      if (now?.reference) this.wasPlaced({ success: true, reference: now.reference, where: 'KiCad' });
      else if (now?.busy) onCursor = true;
      else if (now && onCursor) this.back();
    }
  }

  async placeSymbol(libId: string, near: string) {
    this.wasPlaced(await this.work(() => backend.place_library_symbol(libId, near)));
  }

  private wasPlaced(placed: PlacedPart | null) {
    if (!placed?.reference) return;
    if (this.part) this.part = { ...this.part, already_there: true };
    this.outcome = {
      kind: 'placed', reference: placed.reference, near: placed.near ?? '', draftId: placed.draft_id,
      inFile: placed.where === 'file', left: null,
    };
    this.warnings = placed.warnings ?? [];
    this.changed();
    void this.lookWhatIsLeft();
  }

  private async lookWhatIsLeft() {
    const { outcome } = this;
    if (outcome?.kind !== 'placed') return;
    const found = await backend.look_at_placed(outcome.reference).catch(() => null);
    if (this.outcome !== outcome || !found?.success) return;
    const left: Left = {
      pins: found.pins ?? 0, openPins: found.open_pins ?? [], missingUnits: found.missing_units ?? [], hasBoard: Boolean(found.has_board),
    };
    this.outcome = { ...outcome, left };
    this.changed();
  }

  async placeMissingUnits() {
    const { outcome } = this;
    if (outcome?.kind !== 'placed') return;
    if (await this.work(() => backend.place_missing_units(outcome.reference))) await this.lookWhatIsLeft();
  }

  /** Write the number of the part into the symbols that are selected. */
  async useFor(references: string[]) {
    const { part, offer } = this;
    if (!part) return;
    const number = offer?.mpn || part.mpn || part.lcsc;
    const result = await this.work(() => backend.use_part_for(
      references, number, offer?.manufacturer || part.manufacturer, part.lcsc, part.datasheet,
    ));
    if (!result) return;
    this.outcome = { kind: 'used', references, number, draftId: result.draft_id, inFile: result.where === 'file' };
    this.changed();
  }

  async undo(draftId: string) {
    if (await this.work(() => backend.undo_draft(draftId))) this.back();
  }

  /** Show the part again. */
  back() {
    this.outcome = null;
    this.warnings = [];
    this.changed();
  }
}

export const parts = new PartsStore();

export const useParts = () => useObservable(parts);
