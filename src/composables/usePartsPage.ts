/** Finding a part, from any kind of question, and what is shown of it: the state of the page "Parts". */
import { backend, onEvent } from '../shared/backend';
import { isPartNumber, PartWork, plainNumber } from '../shared/partWork';
import type {
  CadSite, FoundPart, LoadedPart, OwnParts, PartDrawing, PartInBrief, PartOrder, PartSearch, Point3, SelectedPart, SimplePart,
} from '../types/backend';

/** Which entry of the list is shown on the right. */
export type Shown = `library:${string}` | `simple:${string}` | `catalogue:${string}` | `file:${string}` | 'number' | 'drawn' | '';

const base64 = (file: File) => new Promise<string>((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(String(reader.result).split(',', 2)[1] ?? '');
  reader.onerror = () => reject(new Error(`${file.name} could not be read.`));
  reader.readAsDataURL(file);
});

class PartsPage extends PartWork {
  /** What the box holds, and what was looked for last. */
  words = '';
  searched = '';
  /** In US dollars; empty for any price. */
  maxPrice: number | '' = '';
  quantity = 1;
  order: PartOrder = 'common';

  own: OwnParts | null = null;
  catalogue: PartSearch | null = null;
  catalogueProblem = '';
  sites: CadSite[] = [];
  /** JLCPCB is being asked, and what it is doing. */
  searching = false;
  searchStage = '';
  /** Every source was asked, and none has the part number that was looked for. */
  unknown = '';

  files: PartInBrief[] = [];
  fileProblems: string[] = [];

  shown: Shown = '';
  /** What the design says about the parts that are selected in KiCad. */
  selected: SelectedPart | null = null;
  /** The parts of the parts list that a part is looked for, whatever is selected. */
  wanted: SelectedPart | null = null;
  /** The found parts are shown side by side. */
  comparing = false;
  /** The library that the user is adding parts to, instead of the one in the settings. */
  into = '';

  private searchNumber = 0;
  private looking: string[] = [];
  private started = false;

  start() {
    if (this.started) return;
    this.started = true;
    super.start();
    onEvent((event) => {
      if (event.type === 'job' && this.searching) this.searchStage = event.stage;
      else if (event.type === 'draft') this.lookAgain();
      else return;
      this.changed();
    });
  }

  protected get usualTarget(): string {
    return this.into || super.usualTarget;
  }

  /** Add parts to a library from now on, or to the usual one again. */
  addTo(library: string) {
    this.into = library && library === this.targets?.project ? 'project' : library;
    if (this.part && !this.part.keep) this.setTarget(this.usualTarget);
    this.changed();
  }

  protected reset() {
    this.forgetSearch();
    this.selected = null;
    this.wanted = null;
    this.into = '';
    super.reset();
  }

  private forgetSearch() {
    this.searchNumber += 1;
    Object.assign(this, {
      own: null, catalogue: null, catalogueProblem: '', sites: [], searching: false, searchStage: '', unknown: '',
      searched: '', offer: null, shown: '', comparing: false,
    });
  }

  set<K extends 'words' | 'maxPrice' | 'quantity' | 'order' | 'comparing'>(name: K, value: this[K]) {
    this[name] = value;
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

  /** Look for a part for these parts of the design. */
  async findFor(references: string[]) {
    const result = await backend.describe_parts(references).catch(() => null);
    this.wanted = result?.part ?? null;
    await this.search(this.wanted?.search ?? '');
  }

  forgetWanted() {
    this.wanted = null;
    this.changed();
  }

  /** The design says something else about the parts after it was changed. */
  private lookAgain() {
    void this.look(this.looking);
    const { wanted } = this;
    if (!wanted) return;
    void backend.describe_parts(wanted.references).catch(() => null).then((result) => {
      if (this.wanted !== wanted || !result?.part) return;
      this.wanted = result.part;
      this.changed();
    });
  }

  async useFor(references: string[]) {
    await super.useFor(references);
    if (this.outcome?.kind === 'used') this.lookAgain();
  }

  // ------------------------------------------------------------- searching

  /** Look everywhere for what the box holds, and show the part when only one can be meant. */
  async search(words = this.words) {
    const stopped = this.busy || this.searching ? this.drop() : null;
    this.forgetSearch();
    const search = this.searchNumber;
    Object.assign(this, { words, searched: words.trim(), files: [], fileProblems: [] });
    this.show(null);
    if (!this.searched) return;
    this.searching = true;
    const gone = () => search !== this.searchNumber;

    // What is on this computer is there at once.
    await stopped;
    const own = await backend.find_own_parts(this.searched).catch(() => null);
    if (gone()) return;
    this.own = own;
    this.changed();
    const number = own?.number ?? { mpn: '', lcsc: '' };
    if (number.lcsc && !number.mpn) {
      this.searching = false;
      await this.openNumber('', number.lcsc);
      return;
    }
    const asked = number.mpn || this.searched;
    if (own?.simple.length === 1) void this.openSimple(own.simple[0]);

    const result = await backend.find_parts(asked, this.maxPrice || null, this.quantity || 1, this.order)
      .catch((reason: Error) => ({ success: false, error: reason.message, parts: undefined, cancelled: false }));
    if (gone()) return;
    this.searching = false;
    this.catalogue = result.parts ?? null;
    this.catalogueProblem = result.success || result.cancelled ? '' : result.error ?? 'JLCPCB did not answer.';
    this.changed();
    if (result.cancelled || own?.simple.length || !isPartNumber(asked)) return;

    // Several makers use numbers such as LM358, and then the choice is the user's.
    const exact = this.catalogue?.found.filter(part => plainNumber(part.mpn) === plainNumber(asked)) ?? [];
    void this.findSites(asked, exact[0]?.manufacturer ?? '', gone);
    if (this.part || this.busy) return;
    if (exact.length === 1) await this.openOffer(exact[0]);
    else if (!this.catalogue?.found.length) await this.openNumber(asked);
  }

  private async findSites(mpn: string, manufacturer: string, gone: () => boolean) {
    const result = await backend.find_cad_files(mpn, manufacturer).catch(() => null);
    if (gone()) return;
    this.sites = result?.sites ?? [];
    this.changed();
  }

  // --------------------------------------------------------------- opening

  /** A part is being fetched, and nothing of it is there yet.  Another one can be chosen instead. */
  get opening(): boolean {
    return this.busy && !this.part && Boolean(this.shown);
  }

  /** What the part is called that is being fetched. */
  get openingName(): string {
    const [kind, name] = [this.shown.slice(0, this.shown.indexOf(':')), this.shown.slice(this.shown.indexOf(':') + 1)];
    if (kind === 'file') return this.files.find(one => one.id === name)?.name ?? '';
    return this.offer?.mpn ?? (kind === 'library' || kind === 'simple' ? name : this.searched || this.words);
  }

  private async openWith(shown: Shown, load: () => Promise<{ success: boolean; part?: LoadedPart; error?: string }>, offer: FoundPart | null = null) {
    const stopped = this.opening ? this.drop() : null;
    this.offer = offer;
    this.shown = shown;
    this.unknown = '';
    this.comparing = false;
    this.show(null);
    const result = await this.work(async () => {
      await stopped;
      return load();
    });
    if (result?.part) this.show(result.part);
    return Boolean(result?.part);
  }

  openOffer(offer: FoundPart) {
    return this.openWith(`catalogue:${offer.lcsc}`, () => backend.load_part(offer.mpn, offer.lcsc), offer);
  }

  openSimple(simple: SimplePart) {
    return this.openWith(`simple:${simple.text}`, () => backend.load_simple_part(simple.kind, simple.value, simple.package, simple.specs));
  }

  openLibraryPart(libId: string) {
    return this.openWith(`library:${libId}`, () => backend.load_library_part(libId));
  }

  openFile(id: string) {
    return this.openWith(`file:${id}`, () => backend.get_loaded_part(id));
  }

  openDrawn(name: string) {
    this.forgetSearch();
    this.words = name;
    return this.openWith('drawn', () => backend.open_drawn_part(name));
  }

  /** Fetch a part that the catalogue does not have, or by LCSC's number. */
  async openNumber(mpn: string, lcsc = '') {
    let stopped = false;
    const found = await this.openWith('number', async () => {
      const result = await backend.load_part(mpn, lcsc);
      stopped = Boolean(result.cancelled);
      return result;
    });
    if (found || stopped || this.busy) return;
    this.unknown = mpn || lcsc;
    this.changed();
  }

  /** Show the found parts again, side by side, or nothing. */
  compare(on: boolean) {
    this.comparing = on;
    this.shown = '';
    this.offer = null;
    this.show(null);
  }

  /** Go back to what was found. */
  closePart() {
    if (this.opening) void this.drop();
    this.unknown = '';
    this.compare(false);
  }

  // ----------------------------------------------------------------- files

  /** Read files that the user chose or dropped.  A part that is shown gets what it lacks. */
  async addFiles(files: File[]) {
    if (!files.length || this.busy) return;
    const { part, shown, offer, unknown } = this;
    const result = await this.work(async () => {
      const read = await Promise.all(files.map(async file => ({ name: file.name, content: await base64(file) })));
      return backend.load_files(read, part?.id ?? '');
    });
    if (!result) return;
    this.fileProblems = result.problems ?? [];
    const found = result.parts ?? [];
    if (result.part && !found.length) {
      this.show(result.part); // it was completed
      return;
    }
    if (!found.length) {
      this.changed();
      return;
    }
    // A part that was found elsewhere can still take a drawing from the files.
    const before = part && !shown.startsWith('file:') ? [{
      id: part.id, name: part.name, source: part.source, missing: missingOf(part), description: part.description, manufacturer: part.manufacturer,
    }] : this.files;
    this.files = [...before, ...found];
    this.offer = offer;
    if (result.part) {
      this.shown = `file:${result.part.id}`;
      this.offer = null;
      this.show(result.part);
    } else {
      await this.openFile(found[0].id);
    }
    if (unknown) this.unknown = '';
  }

  /** Other parts from files that have a drawing. */
  get othersFromFiles(): PartInBrief[] {
    return this.files.filter(one => one.id !== this.part?.id && one.missing.length < 3);
  }

  async takeFrom(other: PartInBrief, what: PartDrawing[]) {
    if (!await this.change(id => backend.take_from_part(id, other.id, what))) return;
    const { part } = this;
    if (part) this.files = this.files.map(one => (one.id === part.id ? { ...one, missing: missingOf(part) } : one));
    this.changed();
  }

  // -------------------------------------------------------------- changing

  rename(name: string) {
    return this.change(id => backend.change_part(id, name));
  }

  setField(name: string, text: string | null) {
    return this.change(id => backend.change_part(id, null, { [name]: text }));
  }

  useField(name: string, used: boolean) {
    return this.change(id => backend.change_part(id, null, {}, { [name]: used }));
  }

  chooseSymbol(link: string) {
    return this.change(id => backend.choose_symbol(id, link));
  }

  chooseFootprint(link: string) {
    return this.change(id => backend.choose_footprint(id, link));
  }

  copyFootprint(copy: boolean) {
    return this.change(id => backend.copy_footprint(id, copy));
  }

  placeModel(offset: Point3, rotate: Point3) {
    return this.change(id => backend.place_part_model(id, offset, rotate));
  }

  /** Start a library of the user's own, and put the part into it. */
  async newLibrary(name: string): Promise<string> {
    const result = await backend.new_part_library(name).catch((reason: Error) => ({ success: false, error: reason.message, target: '' }));
    if (!result.success || !result.target) return result.error ?? 'It did not work.';
    this.setTarget(result.target);
    return '';
  }
}

export function missingOf(part: LoadedPart): PartDrawing[] {
  const there: [PartDrawing, boolean][] = [['symbol', part.has_symbol], ['footprint', part.has_footprint], ['3D model', part.has_model]];
  return there.filter(([, has]) => !has).map(([what]) => what);
}

export const partsPage = new PartsPage();
