/** How the findings of a design check are shown and passed on. */
import type { Finding } from '../types/backend';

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

export function countFindings(findings: Finding[]): string {
  if (!findings.length) return 'Nothing found';
  const errors = findings.filter(finding => finding.severity === 'error').length;
  return `${findings.length} found${errors ? `, ${errors} of them errors` : ', no errors'}`;
}

/** What `show_in_kicad` needs to show what a finding is about, or `null` when there is nothing to show. */
export function placeOf(finding: Finding): [references: string[], nets: string[], ids: string[], board: boolean | null] | null {
  const { references, nets, ids } = finding;
  if (!references.length && !nets.length && !ids.length) return null;
  return [references, nets, references.length ? [] : ids, finding.source === 'DRC' ? true : null];
}

/** Ask the assistant to solve a finding. */
export function fixRequest(finding: Finding): string {
  return [
    `Fix this finding of the design check as a draft: ${finding.message}`,
    finding.evidence.length ? `Evidence: ${finding.evidence.join('; ')}` : '',
    finding.fix ? `Suggested: ${finding.fix}` : '',
    'Read the parts it is about first. If it is right as it is, say why and change nothing.',
  ].filter(Boolean).join('\n');
}
