/** Finding a part and putting it into the schematic: what the dock's page "Parts" shows. */
import { onScopeDispose, watch } from 'vue';
import { useChat } from '../composables/useChat';
import { useKiCad } from '../composables/useKiCad';
import { useObserved } from '../composables/useObserved';
import { backend, onEvent } from '../shared/backend';
import { PartWork, plainNumber } from '../shared/partWork';
import type { FoundPart, PartSearch, SelectedPart } from '../types/backend';

class PartsStore extends PartWork {
  /** What the search box holds. */
  words = '';
  found: PartSearch | null = null;
  /** What the design says about the parts that are selected in KiCad. */
  selected: SelectedPart | null = null;

  /** The references of the parts in `selected`, or of those that are being read. */
  private looking: string[] = [];

  start() {
    super.start();
    // The design is another one after it was changed.
    onEvent((event) => { if (event.type === 'draft') void this.look(this.looking); });
  }

  protected reset() {
    Object.assign(this, { found: null, offer: null, selected: null });
    super.reset();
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
    Object.assign(this, { words, found: null, offer: null });
    this.show(null);
    if (!words.trim()) return;
    if (/^C\d{3,}$/i.test(words.trim())) {
      await this.openNumber('', words.trim());
      return;
    }
    const result = await this.work(() => backend.find_parts(words, null, 1, 'common'));
    this.found = result?.parts ?? null;
    this.changed();
    // Several makers use numbers such as LM358, and then the choice is the user's.
    const exact = this.found?.found.filter(part => plainNumber(part.mpn) === plainNumber(words)) ?? [];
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
    this.show(null);
    const result = await this.work(() => backend.load_part(mpn, lcsc));
    if (result?.part) this.show(result.part);
    else this.offer = null;
  }

  /** Show the symbol that the assistant drew. */
  async openDrawn(name: string) {
    this.offer = null;
    this.show(null);
    const result = await this.work(() => backend.open_drawn_part(name));
    if (result?.part) this.show(result.part);
  }

  /** Go back to what was found. */
  close() {
    this.offer = null;
    this.show(null);
  }
}

export const parts = new PartsStore();

/** The parts that are selected in KiCad; `parts.selected` says what the design knows about them. */
export function useDescribed() {
  const chat = useObserved(useChat());
  const { references } = useKiCad();
  let timer: ReturnType<typeof setTimeout> | undefined;
  watch([() => references.value.join(' '), () => chat.value.project], ([names]) => {
    clearTimeout(timer);
    timer = setTimeout(() => void parts.look(names ? names.split(' ') : []), 250);
  }, { immediate: true });
  onScopeDispose(() => clearTimeout(timer));
  return references;
}
