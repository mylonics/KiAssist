/** A part that is looked at, and what becomes of it.  The window's page "Parts" and the dock's share this. */
import type {
  ApiResult, ExistingPart, FoundPart, LoadedPart, PartComparison, PartTargets, PlacedPart, SavedPart,
} from '../types/backend';
import { backend, onEvent } from './backend';
import { giveToKiCad, inKiCad } from './kicadPanel';
import { Observable } from './observable';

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

/** The part stays in the library where it is, and only its place on the sheet is new. */
export const KEEP = 'keep';

const wait = (milliseconds: number) => new Promise(resolve => setTimeout(resolve, milliseconds));

/** How a part number is compared: "SMBJ-15A" and "smbj15a" are the same. */
export const plainNumber = (text: string) => text.toUpperCase().replace(/[\s-]/g, '');

/** One word with letters and digits. */
export const isPartNumber = (words: string) => /^(?=\S*[a-z])(?=\S*\d)\S{4,}$/i.test(words.trim());

/** "R1, R2 and R3" */
export const listed = (names: string[]) => (
  names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`
);

/** "R1, R2, R3, R4, R5 and 8 more", for a line that has no room for all of them. */
export const someOf = (names: string[]) => (names.length > 6 ? `${names.slice(0, 5).join(', ')} and ${names.length - 5} more` : listed(names));

export const count = (number: number, what: string) => `${number.toLocaleString()} ${what}${number === 1 ? '' : 's'}`;

export const money = (amount: number) => amount.toLocaleString(undefined, {
  style: 'currency', currency: 'USD', maximumFractionDigits: amount < 0.1 ? 4 : 2,
});

/** "$0.12, 5,000 in stock" */
export const offered = (offer: FoundPart) => (
  `${offer.unit_price === null ? 'No price' : money(offer.unit_price)}, ${offer.stock ? `${offer.stock.toLocaleString()} in stock` : 'not in stock'}`
);

/** The names of the units of a symbol: A to Z, then AA. */
export const unitName = (index: number): string => (
  (index >= 26 ? unitName(Math.floor(index / 26) - 1) : '') + String.fromCharCode(65 + index % 26)
);

/** Say how the pins fit the pads, when they do. */
export const pinsAndPads = (part: LoadedPart) => (
  part.pins === part.pads ? `${count(part.pins, 'pin')} match ${count(part.pads, 'pad')}` : `All ${count(part.pins, 'pin')} have a pad`
);

/** What to ask the assistant for a part that was just placed. */
export const connectRequest = (reference: string) => (
  `Connect ${reference} to the rest of the schematic, as its datasheet says, and add the parts it needs. Make it a draft.`
);

export class PartWork extends Observable {
  part: LoadedPart | null = null;
  /** Its entry in JLCPCB's catalogue, if it came from there. */
  offer: FoundPart | null = null;
  targets: PartTargets | null = null;
  /** Where it goes: `KEEP`, a library, or nothing for what the settings say. */
  target = '';
  /** The library that this is, and why it cannot be used. */
  library = '';
  targetProblem = '';
  /** This library has a part of the same name. */
  alreadyThere = false;
  comparison: PartComparison | null = null;
  /** What to do with that one. */
  existing: ExistingPart = 'use';
  /** What it is called in its library since it was saved. */
  savedAs = '';
  outcome: Outcome | null = null;
  warnings: string[] = [];
  busy = false;
  /** What is being done. */
  stage = '';
  problem = '';

  /** Goes up when what was asked for is not wanted any more. */
  private round = 0;

  start() {
    onEvent((event) => {
      if (event.type === 'job' && this.busy) this.stage = event.stage;
      else if (event.type === 'project') {
        this.reset();
        void this.loadTargets();
      } else if (event.type === 'state') void this.loadTargets();
      else return;
      this.changed();
    });
  }

  /** Forget what belongs to the project. */
  protected reset() {
    this.round += 1;
    this.busy = false;
    this.show(null);
  }

  /** The library is the one that the project keeps for new parts. */
  get intoProject(): boolean {
    return Boolean(this.library) && this.library === this.targets?.project;
  }

  async loadTargets() {
    this.targets = await backend.get_part_targets().catch(() => null);
    this.changed();
  }

  /** Do something that takes a while.  Returns nothing when it failed or is not wanted any more. */
  protected async work<T extends ApiResult>(action: () => Promise<T>): Promise<T | null> {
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

  async stop() {
    await backend.cancel_design_job().catch(() => null);
  }

  /** Stop what is being done, whose result is not wanted any more. */
  protected async drop() {
    this.round += 1;
    this.busy = false;
    await this.stop();
  }

  /** Where new parts go: KiCad's own panel saves into the project, whatever the settings say. */
  protected get usualTarget(): string {
    return inKiCad ? 'project' : '';
  }

  /** Show a part, or the same one after it was changed. */
  protected show(part: LoadedPart | null) {
    const same = Boolean(part) && part?.id === this.part?.id;
    this.part = part;
    Object.assign(this, { outcome: null, warnings: [], savedAs: '', problem: '' });
    if (!same) {
      Object.assign(this, { comparison: null, alreadyThere: false, existing: 'use', targetProblem: '' });
      this.library = part?.library ?? '';
      this.target = part?.keep ? KEEP : this.usualTarget;
    }
    this.changed();
    if (part) void this.lookAtTarget();
  }

  protected async change(action: (id: string) => Promise<ApiResult & { part?: LoadedPart }>): Promise<boolean> {
    const { part } = this;
    if (!part) return false;
    const result = await this.work(() => action(part.id));
    if (!result?.part) return false;
    this.show(result.part);
    return true;
  }

  setTarget(target: string) {
    this.target = target;
    this.savedAs = '';
    this.outcome = null;
    void this.lookAtTarget();
  }

  private async lookAtTarget() {
    const { part, target } = this;
    if (!part) return;
    if (target === KEEP) {
      Object.assign(this, { library: part.symbol_from.split(':')[0], comparison: null, alreadyThere: false, targetProblem: '' });
      this.changed();
      return;
    }
    const found = await backend.look_at_target(part.id, target).catch(() => null);
    if (this.part !== part || this.target !== target) return;
    this.library = found?.library ?? '';
    this.alreadyThere = found?.already_there ?? false;
    this.targetProblem = found?.success ? '' : found?.error ?? 'KiAssist did not answer.';
    this.askAbout(found?.comparison ?? null);
    this.changed();
  }

  private askAbout(comparison: PartComparison | null) {
    this.comparison = comparison;
    this.existing = comparison?.same_pins && comparison.adds.length ? 'update' : 'use';
  }

  setExisting(existing: ExistingPart) {
    this.existing = existing;
    this.changed();
  }

  /** Put the part into the schematic: on the cursor in KiCad's own panel, next to *near* anywhere else. */
  async place(near: string, existing = this.existing) {
    const { part, savedAs } = this;
    if (!part) return;
    if (inKiCad) {
      await this.giveToKiCad(part, this.alreadyThere && existing === 'use', true);
      return;
    }
    this.wasPlaced(await this.work(() => (
      savedAs ? backend.place_library_symbol(savedAs, near)
        : this.withQuestion(backend.place_loaded_part(part.id, near, this.target, this.alreadyThere ? existing : '', Boolean(part.mismatch)))
    )));
  }

  async save(existing = this.existing) {
    const { part } = this;
    if (!part) return;
    if (inKiCad) {
      await this.giveToKiCad(part, false, false);
      return;
    }
    const result = await this.work(() => this.withQuestion(
      backend.save_loaded_part(part.id, this.target === KEEP ? '' : this.target, this.alreadyThere ? existing : '', Boolean(part.mismatch)),
    ));
    if (result) this.wasSaved(result.lib_id ?? '', result.warnings);
  }

  /** The library may have got a part of this name since it was looked at. */
  private async withQuestion<T extends SavedPart>(call: Promise<T>): Promise<T> {
    const result = await call;
    if (result.comparison) {
      this.alreadyThere = true;
      this.askAbout(result.comparison);
    }
    return result;
  }

  private wasSaved(libId: string, warnings: string[] = []) {
    Object.assign(this, { savedAs: libId, alreadyThere: true, comparison: null, existing: 'use', warnings });
    this.outcome = { kind: 'saved', libId };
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
    this.wasSaved(result.lib_id);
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

  protected wasPlaced(placed: PlacedPart | null) {
    if (!placed?.reference) return;
    if (this.part && placed.lib_id && this.target !== KEEP) {
      Object.assign(this, { savedAs: placed.lib_id, alreadyThere: true, comparison: null });
    }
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

  /** Write the number of the part into symbols of the schematic. */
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
