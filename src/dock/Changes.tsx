/** Changes to the design: waiting for an answer, or already in it. */
import { useEffect, useState } from 'react';
import { backend, onEvent } from '../shared/backend';
import type { ApprovalChange, DraftIssue, DraftPicture, DraftSummary, RunState } from '../types/backend';
import { ChangePicture } from './Picture';
import { useDock } from './store';

const isIssue = (entry: DraftIssue | string): entry is DraftIssue => typeof entry !== 'string';

/** The pictures of a draft; `null` while they load. */
export function usePictures(draftId: string, load: 'get_draft' | 'get_draft_before' = 'get_draft', wanted = true): DraftPicture[] | null {
  const [found, setFound] = useState<{ id: string; pictures: DraftPicture[] } | null>(null);
  useEffect(() => {
    if (!wanted) return undefined;
    let current = true;
    const request = load === 'get_draft'
      ? backend.get_draft(draftId).then(result => result.draft?.pictures)
      : backend.get_draft_before(draftId).then(result => result.pictures);
    request.catch(() => undefined).then((pictures) => { if (current) setFound({ id: draftId, pictures: pictures ?? [] }); });
    return () => { current = false; };
  }, [draftId, load, wanted]);
  return found?.id === draftId ? found.pictures : null;
}

/** ERC or DRC in one line. */
export function checkResult(draft: DraftSummary): string {
  const known = draft.issue_count - draft.new_issues.filter(isIssue).length;
  if (draft.new_issues.length) return `${draft.check} finds something new`;
  return `${draft.check} finds nothing new`
    + (known > 0 ? ` (${known} known)` : '')
    + (draft.fixed_issues.length ? `, ${draft.fixed_issues.length} fixed` : '');
}

function DraftLines({ title, lines, open }: { title: string; lines?: string[]; open?: boolean }) {
  if (!lines?.length) return null;
  return (
    <details className="more" open={open}>
      <summary>{title}</summary>
      <ul>{lines.map(line => <li key={line}>{line}</li>)}</ul>
    </details>
  );
}

/** What else a draft does: warnings, nets and findings. */
export function DraftDetails({ draft }: { draft: DraftSummary }) {
  return (
    <>
      {draft.warnings.map(warning => <p key={warning} className="warning">{warning}</p>)}
      <DraftLines title="How it was worked out" lines={draft.about} open />
      <DraftLines title="Hard to read" lines={draft.hard_to_read} />
      {draft.new_issues.length > 0 ? (
        <details className="more" open>
          <summary>What {draft.check} finds</summary>
          <ul>
            {draft.new_issues.map((issue, index) => (
              <li key={index}>
                {isIssue(issue)
                  ? <><b>{issue.severity}</b> {issue.message}{issue.items.length > 0 && `: ${issue.items.join(', ')}`}</>
                  : issue}
              </li>
            ))}
          </ul>
        </details>
      ) : <p className="quiet">{checkResult(draft)}</p>}
      {draft.nets.length > 0 && (
        <details className="more">
          <summary>Nets that change{draft.only_nets?.length ? `: only ${draft.only_nets.join(', ')}` : ''}</summary>
          <ul>{draft.nets.map(net => <li key={net}>{net}</li>)}</ul>
        </details>
      )}
    </>
  );
}

function DraftBody({ draft }: { draft: DraftSummary }) {
  const pictures = usePictures(draft.draft_id);
  return (
    <>
      {pictures === null && <div className="picture loading">Drawing the change…</div>}
      {pictures?.map((picture, index) => (
        <figure key={index}>
          <ChangePicture picture={picture} />
          {pictures.length > 1 && <figcaption>{picture.title}</figcaption>}
        </figure>
      ))}
      <ul className="changes">{draft.changes.map((change, index) => <li key={index}>{change}</li>)}</ul>
      {draft.left_out.length > 0 && <p className="quiet">Left out: {draft.left_out.join('; ')}</p>}
      <DraftDetails draft={draft} />
    </>
  );
}

const fileName = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() ?? path;

function PlainChange({ change }: { change: ApprovalChange }) {
  return (
    <p>
      {change.access === 'delete' && <span className="tag">removes</span>}
      {change.summary}
      {change.paths.length > 0 && <span className="quiet"> in {change.paths.map(fileName).join(', ')}</span>}
    </p>
  );
}

/** Say no, and what should be different. */
export function Discard({ onDiscard, onCancel, waiting }: { onDiscard: (reason: string) => void; onCancel: () => void; waiting: boolean }) {
  const [reason, setReason] = useState('');
  return (
    <form
      className="reason" onSubmit={(event) => { event.preventDefault(); onDiscard(reason); }}
      onKeyDown={(event) => { if (event.key === 'Escape') onCancel(); }}
    >
      <input
        className="field" type="text" autoFocus value={reason} aria-label="What should be different?"
        placeholder="What should be different? (optional)" onChange={event => setReason(event.target.value)}
      />
      <button type="submit" disabled={waiting}>{reason.trim() ? 'Send' : 'Discard'}</button>
      <button type="button" disabled={waiting} onClick={onCancel}>Cancel</button>
    </form>
  );
}

/** The question that a run waits for. */
export function Approval({ run }: { run: RunState }) {
  const dock = useDock();
  const [sent, setSent] = useState('');
  const [discarding, setDiscarding] = useState(false);
  const approval = run.approval!;
  const drafts = approval.changes.filter(change => change.draft);
  const removes = approval.changes.some(change => change.access === 'delete');
  const answer = async (decision: 'allow' | 'allow_edits' | 'deny', reason = '') => {
    setSent(approval.id);
    if (!await dock.answer(decision, reason)) setSent('');
  };
  const waiting = sent === approval.id;
  const draftOnly = drafts.length === approval.changes.length;
  return (
    <section className={`card approval${removes ? ' removes' : ''}`} aria-label="Proposed change">
      <h3>{draftOnly ? 'Proposed change' : 'Allow this?'}</h3>
      <p className="quiet">{draftOnly ? `Not in your design yet${removes ? '. It removes something' : ''}` : 'Nothing has changed yet'}</p>
      {approval.changes.map((change, index) => (change.draft
        ? <DraftBody key={index} draft={change.draft} />
        : <PlainChange key={index} change={change} />))}
      {discarding ? <Discard onDiscard={reason => answer('deny', reason)} onCancel={() => setDiscarding(false)} waiting={waiting} /> : (
        <div className="actions">
          <button type="button" className="primary" disabled={waiting} onClick={() => answer('allow')}>
            {draftOnly ? 'Place in KiCad' : 'Allow'}
          </button>
          {drafts.length > 0 && <button type="button" disabled={waiting} onClick={() => dock.review()}>Enlarge</button>}
          <button type="button" disabled={waiting} onClick={() => setDiscarding(true)}>Discard</button>
        </div>
      )}
      {approval.can_allow_edits && !discarding && (
        <button type="button" className="link" disabled={waiting} onClick={() => answer('allow_edits')}>
          Place this, and further edits in this chat without asking
        </button>
      )}
    </section>
  );
}

/** A draft that was put into the design. */
export function Placed({ draftId }: { draftId: string }) {
  const dock = useDock();
  const [draft, setDraft] = useState<DraftSummary | null>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let current = true;
    // Only the latest drafts are kept; an old chat may have none.
    const load = () => backend.get_draft(draftId).then(result => { if (current) setDraft(result.draft ?? null); }, () => {});
    void load();
    const stop = onEvent((event) => {
      if (event.type === 'draft' || (event.type === 'tool' && event.step.name === 'kicad_undo' && !event.step.running)) void load();
    });
    return () => { current = false; stop(); };
  }, [draftId]);
  if (!draft) return null;
  const undone = draft.state === 'undone';
  const undo = async () => {
    setBusy(true);
    await dock.undo(draftId);
    setBusy(false);
  };
  const [first, ...more] = draft.changes;
  return (
    <section className="card placed">
      <div className="row">
        <span className={undone ? 'dot off' : 'dot'} aria-hidden="true" />
        <button type="button" className="title" aria-expanded={open} onClick={() => setOpen(!open)}>
          {undone ? 'Taken back: ' : 'In the design: '}{first}{more.length > 0 && ` and ${more.length} more`}
        </button>
        {!undone && <button type="button" disabled={busy} onClick={undo}>Undo</button>}
      </div>
      {open && <DraftBody draft={draft} />}
    </section>
  );
}
