/** How the findings of a design check are shown and passed on. */
import type { Finding } from '../types/backend';
import { count, listed } from './partWork';

export const SEVERITY = { error: 'Error', warning: 'Warning', note: 'Note' } as const;

/** Findings of one kind are folded from this number on. */
const FOLD = 4;

export interface FindingGroup {
  kind: string;
  findings: Finding[];
  folded: boolean;
}

/** Findings by kind, so that one mistake in thirty places does not hide the others. */
export function groupFindings(findings: Finding[]): FindingGroup[] {
  const kinds = new Map<string, Finding[]>();
  for (const finding of findings) {
    const kind = `${finding.severity} ${finding.rule}`;
    kinds.set(kind, [...(kinds.get(kind) ?? []), finding]);
  }
  return [...kinds].map(([kind, entries]) => ({ kind, findings: entries, folded: entries.length >= FOLD }));
}

/** KiCad counts each connection without a track as an error.  It is work that is left to do, and no mistake. */
const UNROUTED = 'drc-unconnected-items';
/** What an update of the board from its schematic solves. */
const BEHIND = new Set([
  'drc-missing-footprint', 'drc-extra-footprint', 'drc-net-conflict', 'drc-footprint-symbol-mismatch', 'drc-footprint-symbol-field-mismatch',
]);

export const isUnrouted = (finding: Finding) => finding.rule === UNROUTED;
/** What is wrong with the design, without what is only left to do on the board. */
export const mistakesOf = (findings: Finding[]) => findings.filter(finding => !isUnrouted(finding) && !BEHIND.has(finding.rule));
export const errorsOf = (findings: Finding[]) => mistakesOf(findings).filter(finding => finding.severity === 'error');

export interface LeftToDo {
  id: 'behind' | 'unrouted';
  title: string;
  about: string;
  /** What the button does about it. */
  action: string;
  findings: Finding[];
}

/** What is left to do on the board, one line for each kind of work. */
export function leftToDo(findings: Finding[]): LeftToDo[] {
  const behind = findings.filter(finding => BEHIND.has(finding.rule));
  const unrouted = findings.filter(isUnrouted);
  const all: LeftToDo[] = [
    {
      id: 'behind', title: 'The board is behind the schematic', findings: behind, action: 'Draft the board update',
      about: `${count(behind.length, 'difference')}. An update of the board solves ${behind.length === 1 ? 'it' : 'them'}`,
    },
    {
      id: 'unrouted', title: `${count(unrouted.length, 'connection')} ${unrouted.length === 1 ? 'is' : 'are'} not routed yet`,
      findings: unrouted, action: 'Route as a draft', about: 'Not counted as errors, but the board cannot be ordered like this',
    },
  ];
  return all.filter(entry => entry.findings.length);
}

export const ROUTE_REQUEST = 'Route the connections of the board that are not routed yet, as a draft.';

/** A finding about the board in one line. */
export const inOneLine = (finding: Finding) => (isUnrouted(finding) ? finding.evidence.join(' to ') : finding.message);

export function countFindings(findings: Finding[]): string {
  const mistakes = mistakesOf(findings);
  const found = (['error', 'warning', 'note'] as const).flatMap((severity) => {
    const number = mistakes.filter(finding => finding.severity === severity).length;
    return number ? [count(number, severity)] : [];
  });
  return found.length ? listed(found) : 'No mistakes found';
}

/** What `show_in_kicad` needs to show what a finding is about, or `null` when there is nothing to show. */
export function placeOf(finding: Finding): [references: string[], nets: string[], ids: string[], board: boolean | null] | null {
  const { references, nets, ids } = finding;
  if (!references.length && !nets.length && !ids.length) return null;
  return [references, nets, references.length ? [] : ids, finding.source === 'DRC' ? true : null];
}

/** What the chat shows for `fixRequest`. */
export const fixShown = (finding: Finding) => `Fix as a draft: ${finding.message}`;

/** Ask the assistant to solve a finding. */
export function fixRequest(finding: Finding): string {
  return [
    `Fix this finding of the design check as a draft: ${finding.message}`,
    finding.evidence.length ? `Evidence: ${finding.evidence.join('; ')}` : '',
    finding.fix ? `Suggested: ${finding.fix}` : '',
    'Read the parts it is about first. If it is right as it is, say why and change nothing.',
  ].filter(Boolean).join('\n');
}
