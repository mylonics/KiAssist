/** Pages of datasheets that a reply names become buttons that open them. */
import type { StreamToolEntry } from '../types/backend';

/** A page to open. */
export interface SheetPlace {
  id: string;
  title: string;
  page: number;
  /** What the assistant looked for there. */
  question: string;
}

/** What a step read. */
export interface Reading {
  id: string;
  title: string;
  pages: number[];
  of: number;
  question: string;
  /** What a text may call it: words with a digit, such as a part number or a reference. */
  names: string[];
}

export function readingsOf(steps: StreamToolEntry[]): Reading[] {
  return steps.flatMap(({ shows, arguments: asked }) => {
    if (!shows || !('datasheet' in shows)) return [];
    const { datasheet: id, title, pages, of } = shows;
    const words = `${title} ${asked.source ?? ''}`.toLowerCase().match(/[a-z0-9]+/g) ?? [];
    // "U3" is the part that was asked for, but "5V" in a title names nothing.
    const names = words.filter(word => /\d/.test(word) && /[a-z]/.test(word) && (word.length > 3 || word === String(asked.source).toLowerCase()));
    return [{ id, title, pages, of, names, question: asked.pages ? '' : String(asked.question ?? '') }];
  });
}

/** The page that a step found first. */
export function firstPage(step: StreamToolEntry): SheetPlace | null {
  const [reading] = readingsOf([step]);
  return reading ? { id: reading.id, title: reading.title, page: reading.pages[0] ?? 1, question: reading.question } : null;
}

/** The datasheet that "page 14" is about: one that has this page among those that were read, and that was named last. */
function placeOf(page: number, before: string, readings: Reading[]): SheetPlace | null {
  let fitting = readings.filter(reading => reading.pages.includes(page));
  // The page after the one that was read, or one from the contents.
  if (!fitting.length && new Set(readings.map(reading => reading.id)).size === 1) fitting = readings.filter(reading => page >= 1 && page <= reading.of);
  if (!fitting.length) return null;
  const said = before.toLowerCase();
  const namedAt = (reading: Reading) => Math.max(...reading.names.map(name => said.lastIndexOf(name)), -1);
  const last = Math.max(...fitting.map(namedAt));
  const { id, title } = fitting.filter(reading => namedAt(reading) === last).pop()!;
  const question = fitting.filter(reading => reading.id === id && reading.question && reading.pages.includes(page)).pop()?.question ?? '';
  return { id, title, page, question };
}

const PAGE = /\b(?:(pages|pp\.|Seiten|páginas|pagine)|page|p\.|Seite|S\.|página|pagina)\s?(\d{1,4})(?:\s?[-–]\s?\d{1,4})?\b/giu;
/** After "pages 3" more can follow: ", 5 and 8", but not ", 5 V". */
const MORE = /^(\s?(?:,|and|und|y|e|et|&)\s?)(\d{1,4})\b(?!\s?[\p{L}%°.])/iu;

/** Turn the pages that *html* names into buttons.  *readings* are those of the reply, *earlier* those of the whole chat. */
export function linkPages(html: string, readings: Reading[], earlier: Reading[]): string {
  if (!earlier.length && !readings.length) return html;
  const template = document.createElement('template'); // nothing in it runs or loads
  template.innerHTML = html;
  const walker = document.createTreeWalker(template.content, NodeFilter.SHOW_TEXT);
  const texts: Text[] = [];
  while (walker.nextNode()) texts.push(walker.currentNode as Text);
  let before = '';
  const button = (text: string, page: number, said: string): string | HTMLButtonElement => {
    const place = placeOf(page, said, readings) ?? placeOf(page, said, earlier);
    if (!place) return text;
    const element = document.createElement('button');
    element.type = 'button';
    element.className = 'link';
    element.dataset.sheet = JSON.stringify(place);
    element.title = `Show page ${page} of ${place.title}`;
    element.textContent = text;
    return element;
  };
  for (const text of texts) {
    const content = text.data;
    if (!text.parentElement?.closest('pre, code, a, button, .katex')) {
      const pieces: (string | Node)[] = [];
      let end = 0;
      for (const match of content.matchAll(PAGE)) {
        pieces.push(content.slice(end, match.index), button(match[0], Number(match[2]), before + content.slice(0, match.index)));
        end = match.index + match[0].length;
        for (let more = match[1] && content.slice(end).match(MORE); more; more = content.slice(end).match(MORE)) {
          pieces.push(more[1], button(more[2], Number(more[2]), before + content.slice(0, end)));
          end += more[0].length;
        }
      }
      if (pieces.some(piece => typeof piece !== 'string')) text.replaceWith(...pieces, content.slice(end));
    }
    before += content;
  }
  return template.innerHTML;
}

/** The page to open after a click on *target*. */
export function clickedPage(target: EventTarget | null): SheetPlace | null {
  const place = target instanceof Element ? target.closest<HTMLElement>('button[data-sheet]')?.dataset.sheet : '';
  return place ? JSON.parse(place) : null;
}
