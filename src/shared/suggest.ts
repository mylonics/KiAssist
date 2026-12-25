/** What the message box offers after "@" and "/": parts and nets of the design, and skills. */
import type { Skill } from '../types/backend';
import { withoutSheet, type KnownNames } from './names';
import { count } from './partWork';

export interface Suggestion {
  group: 'Parts' | 'Nets' | 'Skills';
  name: string;
  about: string;
  /** What takes the place of what was typed. */
  text: string;
}

/** What is typed right now. */
export interface Typed {
  sign: '@' | '/';
  /** After the sign. */
  words: string;
  /** Where the sign stands. */
  from: number;
}

/** Find what is typed at the end of *before*, the text in front of the cursor.  A skill can only start a message. */
export function typedAt(before: string): Typed | null {
  const skill = before.match(/^\/([\w-]*)$/);
  if (skill) return { sign: '/', words: skill[1], from: 0 };
  const name = before.match(/(?:^|[\s(])@([^\s@]*)$/);
  return name ? { sign: '@', words: name[1], from: before.length - name[1].length - 1 } : null;
}

const PARTS = 8;
const NETS = 6;
const natural = new Intl.Collator('en', { numeric: true });

/** Those of *all* that fit *words*: first where a name begins with them, then where they are anywhere. */
function fitting<T>(all: T[], words: string, name: (one: T) => string, more: (one: T) => string): T[] {
  const wanted = words.toLowerCase();
  const rank = (one: T) => (name(one).toLowerCase().startsWith(wanted) ? 0 : `${name(one)} ${more(one)}`.toLowerCase().includes(wanted) ? 1 : 2);
  return all.map(one => [rank(one), one] as const).filter(([at]) => at < 2)
    .sort(([a, one], [b, other]) => a - b || natural.compare(name(one), name(other))).map(([, one]) => one);
}

const onSheet = (sheet: string) => (sheet && sheet !== '/' ? `sheet ${sheet.split('/').filter(Boolean).pop()}` : '');
const said = (...facts: string[]) => facts.filter(Boolean).join(', ');

export function suggestionsFor({ sign, words }: Typed, { all: { parts, nets } }: KnownNames, skills: Skill[]): Suggestion[] {
  if (sign === '/') {
    return fitting(skills, words, skill => skill.name, skill => skill.description)
      .map(({ name, description }) => ({ group: 'Skills', name, about: description, text: `/${name} ` }));
  }
  const foundParts = fitting(parts, words, part => part.reference, part => part.value);
  // Before anything is typed: the parts with the most pins, and the nets that go to the most places.
  if (!words) foundParts.sort((a, b) => b.pins - a.pins);
  const foundNets = fitting(nets, words.replace(/^\/(?:.*\/)?/, ''), net => withoutSheet(net.name), () => '')
    .filter(net => !words.startsWith('/') || net.name.toLowerCase().startsWith(words.toLowerCase()));
  if (!words) foundNets.sort((a, b) => b.pins - a.pins);
  return [
    ...foundParts.slice(0, PARTS).map(({ reference, value, sheet }): Suggestion => (
      { group: 'Parts', name: reference, about: said(value, onSheet(sheet)), text: `@${reference} ` }
    )),
    ...foundNets.slice(0, NETS).map(({ name, pins }): Suggestion => ({
      group: 'Nets', name: withoutSheet(name), about: said(count(pins, 'pin'), onSheet(name.slice(0, -withoutSheet(name).length))), text: `@${name} `,
    })),
  ];
}
