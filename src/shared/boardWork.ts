/** The board and its schematic: what the board misses, and other footprints for its parts. */
import type { ApiResult, BoardDifference, DraftSummary, OtherFootprints } from '../types/backend';
import { backend, onEvent } from './backend';
import { Observable } from './observable';

export class BoardWork extends Observable {
  /** What an update would do; `null` until the board was read. */
  difference: BoardDifference | null = null;
  hasBoard = true;
  reading = false;
  /** Something that takes a while, and can be stopped. */
  busy = false;
  stage = '';
  problem = '';
  /** An update to look at before it is placed. */
  draft: DraftSummary | null = null;
  /** The change of the schematic that comes before the update, for another footprint. */
  private schematicDraft = '';
  /** What was placed last. */
  placed: { changes: string[]; inKiCad: boolean; hasNewParts: boolean } | null = null;
  others: OtherFootprints | null = null;
  /** The footprint that is looked at. */
  chosen = '';
  pictures: Record<string, string> = {};

  private reads = 0;
  private searches = 0;
  private started = false;

  start() {
    if (this.started) return;
    this.started = true;
    onEvent((event) => {
      if (event.type === 'job' && this.busy) this.stage = event.stage;
      else if (event.type === 'draft' && !this.busy) void this.read();
      else if (event.type === 'project') {
        this.difference = this.draft = this.placed = this.others = null;
        this.hasBoard = true;
        this.problem = this.chosen = '';
        void this.read();
      } else return;
      this.changed();
    });
  }

  /** How many parts an update would add, remove or change. */
  get count(): number {
    const { difference } = this;
    return difference ? difference.new.length + difference.changed.length + difference.gone.length + difference.without_footprint.length : 0;
  }

  /** Compare the board with the schematic. */
  async read() {
    const read = ++this.reads;
    this.reading = true;
    this.changed();
    const result = await backend.compare_board().catch((reason: Error) => ({ success: false, error: reason.message, has_board: true, difference: undefined }));
    if (read !== this.reads) return;
    this.reading = false;
    this.hasBoard = result.has_board;
    this.difference = result.difference ?? null;
    this.problem = result.success || !result.has_board ? '' : result.error ?? 'The board could not be read.';
    this.changed();
  }

  private async job<T extends ApiResult>(work: () => Promise<T>): Promise<T | null> {
    if (this.busy) return null;
    this.busy = true;
    this.problem = '';
    this.placed = null;
    this.changed();
    let result: T | null = null;
    try {
      result = await work();
      if (!result.success && !result.cancelled) this.problem = result.error || 'It did not work.';
    } catch (reason) {
      this.problem = reason instanceof Error ? reason.message : String(reason);
    }
    this.busy = false;
    this.stage = '';
    this.changed();
    return result?.success ? result : null;
  }

  /** Work out the update on a copy, with or without removing what the schematic does not have. */
  async draftUpdate(deleteExtra = false) {
    const made = await this.job(() => backend.draft_board_update(deleteExtra));
    if (made?.draft) this.show(made.draft);
  }

  private show(draft: DraftSummary, schematicDraft = '') {
    this.draft = draft;
    this.schematicDraft = schematicDraft;
    this.changed();
  }

  async place() {
    const { draft, schematicDraft } = this;
    if (!draft) return;
    const placed = await this.job(() => (schematicDraft ? backend.place_other_footprint(schematicDraft) : backend.place_draft(draft.draft_id)));
    if (!placed) return;
    const hasNewParts = Boolean(this.difference?.new.length);
    this.draft = this.others = null;
    this.chosen = '';
    this.placed = { changes: draft.changes, inKiCad: placed.where === 'KiCad', hasNewParts };
    await this.read();
  }

  discard() {
    this.draft = null;
    this.changed();
  }

  stop() {
    void backend.cancel_design_job().catch(() => null);
  }

  /** Look for footprints that parts could have instead of their own, which has to be the same for all of them. */
  async findOthers(references: string[], words = '') {
    const search = ++this.searches;
    if (this.others?.references.join() !== references.join()) {
      this.others = null;
      this.chosen = '';
    }
    this.problem = '';
    this.changed();
    const result = await backend.find_other_footprints(references, words).catch((reason: Error) => ({ success: false, error: reason.message }));
    if (search !== this.searches) return;
    if ('found' in result && result.found) {
      this.others = result as OtherFootprints;
      void this.draw(this.others.footprint);
    } else this.problem = result.error ?? 'No footprints could be found.';
    this.changed();
  }

  closeOthers() {
    this.searches += 1;
    this.others = null;
    this.chosen = '';
    this.changed();
  }

  choose(link: string) {
    this.chosen = link;
    void this.draw(link);
    this.changed();
  }

  private async draw(link: string) {
    if (this.pictures[link]) return;
    const result = await backend.draw_library_footprint(link).catch(() => null);
    if (!result?.picture) return;
    this.pictures = { ...this.pictures, [link]: result.picture };
    this.changed();
  }

  /** Try the chosen footprint on a copy of the schematic and the board. */
  async draftOther() {
    const { others, chosen } = this;
    if (!others || !chosen) return;
    const made = await this.job(() => backend.draft_other_footprint(others.references, chosen));
    if (made?.draft) this.show(made.draft, made.schematic_draft);
  }
}
