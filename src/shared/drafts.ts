/** What a change to the design says about itself. */
import type { DraftIssue, DraftSummary } from '../types/backend';

export const isIssue = (entry: DraftIssue | string): entry is DraftIssue => typeof entry !== 'string';

/** ERC or DRC in one line. */
export function checkResult(draft: DraftSummary): string {
  const known = draft.issue_count - draft.new_issues.filter(isIssue).length;
  if (draft.new_issues.length) return `${draft.check} finds something new`;
  return `${draft.check} finds nothing new`
    + (known > 0 ? ` (${known} known)` : '')
    + (draft.fixed_issues.length ? `, ${draft.fixed_issues.length} fixed` : '');
}

/** What a draft that was put into the design does, in one line. */
export function headline({ state, changes: [first, ...more] }: DraftSummary): string {
  return `${state === 'undone' ? 'Taken back: ' : 'In the design: '}${first}${more.length ? ` and ${more.length} more` : ''}`;
}

/** The name of a file or folder, without KiCad's extension. */
export function nameOf(path: string): string {
  return path.split(/[\\/]/).filter(Boolean).pop()?.replace(/\.kicad_(pro|sch|pcb)$/, '') ?? path;
}
