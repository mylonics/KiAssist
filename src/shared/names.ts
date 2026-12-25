/** Parts and nets named in a text become buttons that show them in KiCad. */
import type { DesignNames } from '../types/backend';

export interface KnownNames {
  parts: Set<string>;
  /** The full name of each net by how people write it: without its sheet, in upper case. */
  nets: Map<string, string>;
  /** All of them, to pick from. */
  all: Pick<DesignNames, 'parts' | 'nets'>;
}

export const NO_NAMES: KnownNames = { parts: new Set(), nets: new Map(), all: { parts: [], nets: [] } };

/** The name of a net without its sheet. */
export const withoutSheet = (net: string) => (net.startsWith('/') ? net.slice(net.lastIndexOf('/') + 1) : net);
const shortName = (net: string) => withoutSheet(net).toUpperCase();

export function knownNames({ parts, nets }: DesignNames): KnownNames {
  return { parts: new Set(parts.map(part => part.reference)), nets: new Map(nets.map(({ name }) => [shortName(name), name])), all: { parts, nets } };
}

const PART = /\b[A-Z]{1,5}\d{1,5}[A-Z]?\b/g;

function button(text: string, kind: 'part' | 'net', name: string): HTMLButtonElement {
  const element = document.createElement('button');
  element.type = 'button';
  element.className = 'name';
  element.dataset[kind] = name;
  element.title = 'Show in KiCad';
  element.textContent = text;
  return element;
}

/** What a piece of code names: a part, a pin such as `U1.7`, or a net. */
function named(text: string, names: KnownNames): ['part' | 'net', string] | null {
  const part = text.match(/^([A-Z]{1,5}\d{1,5}[A-Z]?)(?:[.:]\S+)?$/)?.[1];
  if (part && names.parts.has(part)) return ['part', part];
  const net = names.nets.get(shortName(text.trim()));
  return net ? ['net', net] : null;
}

/** Turn the names in *html* into buttons.  The result is no safer than *html* was. */
export function linkNames(html: string, names: KnownNames): string {
  if (!names.parts.size && !names.nets.size) return html;
  const template = document.createElement('template'); // nothing in it runs or loads
  template.innerHTML = html;
  for (const code of template.content.querySelectorAll('code')) {
    if (code.closest('pre, a, button')) continue;
    const found = named(code.textContent ?? '', names);
    if (found) code.replaceChildren(button(code.textContent ?? '', ...found));
  }
  // In plain text only parts: nets are often ordinary words.
  const walker = document.createTreeWalker(template.content, NodeFilter.SHOW_TEXT);
  const texts: Text[] = [];
  while (walker.nextNode()) texts.push(walker.currentNode as Text);
  for (const text of texts) {
    if (text.parentElement?.closest('pre, code, a, button, .katex')) continue;
    const content = text.data;
    const pieces: (string | Node)[] = [];
    let end = 0;
    for (const match of content.matchAll(PART)) {
      if (!names.parts.has(match[0])) continue;
      pieces.push(content.slice(end, match.index), button(match[0], 'part', match[0]));
      end = match.index + match[0].length;
    }
    if (pieces.length) text.replaceWith(...pieces, content.slice(end));
  }
  return template.innerHTML;
}

/** What to show in KiCad after a click on *target*, or `null` when it is no name. */
export function clickedName(target: EventTarget | null): { references: string[]; nets: string[] } | null {
  const element = target instanceof Element ? target.closest<HTMLElement>('button.name') : null;
  if (!element) return null;
  const { part, net } = element.dataset;
  return { references: part ? [part] : [], nets: net ? [net] : [] };
}
