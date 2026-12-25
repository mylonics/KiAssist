/** The changes that wait for an answer, large, one by one. */
import { useState } from 'react';
import { backend } from '../shared/backend';
import { checkResult } from '../shared/drafts';
import { count } from '../shared/partWork';
import type { ApprovalChange, PictureComment, RunState } from '../types/backend';
import { Discard, DraftDetails, Placed, usePictures } from './Changes';
import { Step } from './Message';
import { PictureViewer } from './Picture';
import { nameOf, useDock } from './store';

function Canvas({ change, comments, onComment }: {
  change: ApprovalChange; comments: PictureComment[]; onComment: (comment: PictureComment) => void;
}) {
  const draft = change.draft!;
  const [side, setSide] = useState<'before' | 'after'>('after');
  const [marks, setMarks] = useState(true);
  const [commenting, setCommenting] = useState(false);
  const [sheet, setSheet] = useState(0);
  const after = usePictures(draft.draft_id);
  const before = usePictures(draft.draft_id, 'get_draft_before', side === 'before');
  const pictures = side === 'before' ? before : after;
  const picture = pictures?.[Math.min(sheet, pictures.length - 1)];
  if (pictures && !picture) return <div className="viewer loading">There is no picture of this change.</div>;
  if (!picture) return <div className="viewer loading">Drawing…</div>;
  return (
    <PictureViewer
      picture={picture} marks={marks}
      // Numbered as in the list; those of other sheets are not here.
      comments={comments.map(comment => (comment.title === picture.title ? comment : { ...comment, x: -1e6, y: -1e6 }))}
      onPick={commenting ? (x, y) => { onComment({ title: picture.title, x, y, text: '' }); setCommenting(false); } : undefined}
    >
      <span className="group" role="group" aria-label="What to show">
        <button type="button" aria-pressed={side === 'before'} onClick={() => setSide('before')}>Before</button>
        <button type="button" aria-pressed={side === 'after'} onClick={() => setSide('after')}>After</button>
      </span>
      <span className="group">
        <button type="button" aria-pressed={marks} onClick={() => setMarks(!marks)}>Marks</button>
        <button type="button" aria-pressed={commenting} onClick={() => setCommenting(!commenting)}>
          {commenting ? 'Click a place' : 'Comment'}
        </button>
      </span>
      {pictures.length > 1 && (
        <span className="group" role="group" aria-label="Sheets">
          {pictures.map((entry, index) => (
            <button type="button" key={index} aria-pressed={index === sheet} onClick={() => setSheet(index)}>{entry.title}</button>
          ))}
        </span>
      )}
    </PictureViewer>
  );
}

function ChangeList({ change }: { change: ApprovalChange }) {
  const dock = useDock();
  const [working, setWorking] = useState<number | null>(null);
  const draft = change.draft!;
  const skipped = new Set(change.skipped ?? []);
  const all = change.all_changes ?? draft.changes;
  const original = String(change.arguments.draft_id);
  const toggle = async (index: number) => {
    const next = new Set(skipped);
    if (!next.delete(index)) next.add(index);
    setWorking(index);
    await dock.skip(original, [...next]);
    setWorking(null);
  };
  const canSkip = draft.can_skip || skipped.size > 0;
  return (
    <ol className="change-list">
      {all.map((sentence, index) => (
        <li key={index} className={skipped.has(index) ? 'skipped' : ''}>
          <p>{sentence}</p>
          {canSkip && (
            <button
              type="button" disabled={working !== null || (!skipped.has(index) && skipped.size === all.length - 1)}
              onClick={() => toggle(index)}
            >
              {working === index ? 'Drafting again…' : skipped.has(index) ? 'Put it back in' : 'Leave out'}
            </button>
          )}
        </li>
      ))}
    </ol>
  );
}

function Comments({ comments, onChange }: { comments: PictureComment[]; onChange: (comments: PictureComment[]) => void }) {
  if (!comments.length) return null;
  return (
    <>
      <h2>Your comments</h2>
      <ol className="comments">
        {comments.map((comment, index) => (
          <li key={`${comment.x} ${comment.y}`}>
            <span className="number">{index + 1}</span>
            <textarea
              className="field" rows={2} autoFocus={!comment.text} value={comment.text} aria-label={`Comment ${index + 1}`}
              placeholder="What should be different here?"
              onChange={event => onChange(comments.map((entry, other) => (other === index ? { ...entry, text: event.target.value } : entry)))}
            />
            <button type="button" aria-label={`Remove comment ${index + 1}`} onClick={() => onChange(comments.filter((_, other) => other !== index))}>×</button>
          </li>
        ))}
      </ol>
    </>
  );
}

function Question({ run }: { run: RunState }) {
  const dock = useDock();
  const drafts = run.approval!.changes.filter(change => change.draft);
  const [shown, setShown] = useState(0);
  const [sent, setSent] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  const [comments, setComments] = useState<PictureComment[]>([]);
  const written = comments.filter(comment => comment.text.trim());
  const change = drafts[Math.min(shown, drafts.length - 1)];
  const draft = change.draft!;
  const answer = async (decision: 'allow' | 'deny', reason = '') => {
    setSent(true);
    // With comments the window stays open for the corrected draft.
    if (await dock.answer(decision, reason, written) && !(written.length || reason)) await backend.close_review().catch(() => {});
    setSent(false);
  };
  const file = nameOf(draft.file);
  return (
    <>
      <Canvas key={drafts.indexOf(change)} change={change} comments={comments} onComment={comment => setComments([...comments, comment])} />
      <aside className="proposal">
        <h2>Proposed changes</h2>
        <p className="quiet">For {file}. Nothing is in the design yet.</p>
        {drafts.length > 1 && (
          <span className="group">
            {drafts.map((entry, index) => (
              <button type="button" key={index} aria-pressed={entry === change} onClick={() => setShown(index)}>Draft {index + 1}</button>
            ))}
          </span>
        )}
        <Comments comments={comments} onChange={setComments} />
        <ChangeList change={change} />
        <h2>Checks on the draft</h2>
        <DraftDetails draft={draft} />
        {dock.problem && <p className="problem" role="alert">{dock.problem}</p>}
      </aside>
      <footer>
        <span>
          <b>{draft.changes.length === 1 ? 'One change' : `${draft.changes.length} changes`} for {file}</b>
          <span className="quiet">One Undo takes all of it back. {checkResult(draft)}.</span>
        </span>
        {discarding ? <Discard onDiscard={reason => answer('deny', reason)} onCancel={() => setDiscarding(false)} waiting={sent} /> : written.length ? (
          <>
            <button type="button" disabled={sent} onClick={() => answer('allow')}>Place it as it is</button>
            <button type="button" className="primary" disabled={sent} onClick={() => answer('deny')}>
              Send {written.length === 1 ? 'the comment' : `${written.length} comments`}
            </button>
          </>
        ) : (
          <>
            <button type="button" disabled={sent} onClick={() => setDiscarding(true)}>Discard</button>
            <button type="button" className="primary" disabled={sent} onClick={() => answer('allow')}>Place in KiCad</button>
          </>
        )}
      </footer>
    </>
  );
}

export function Review() {
  const dock = useDock();
  const { run } = dock;
  const last = [...dock.history].reverse().find(message => message.role === 'assistant');
  const steps = run?.tool_history ?? last?.meta?.tool_history ?? [];
  const placed = [...new Set(steps.filter(step => step.name === 'kicad_place' && !step.is_error && !step.running)
    .map(step => String(step.arguments.draft_id)))];
  const waiting = run?.approval?.changes.some(change => change.draft);
  /** In a small window it is folded, so that the drawing has the room. */
  const [open, setOpen] = useState(false);
  return (
    <div className={`review${waiting ? '' : ' done'}`}>
      <nav aria-label="This run" className={open ? 'open' : ''}>
        <h2>
          <span>This run</span>
          <button type="button" className="link" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Hide' : `Show, ${count(steps.length, 'step')}`}</button>
        </h2>
        {run && <p className="asked">{run.user_text}</p>}
        <div className="steps">{steps.map((step, index) => <Step key={index} step={step} since={dock.activitySince} />)}</div>
        {placed.map(id => <Placed key={id} draftId={id} />)}
      </nav>
      {waiting ? <Question key={run!.approval!.id} run={run!} /> : (
        <div className="viewer loading">
          {dock.connected ? 'No change is waiting for your answer.' : 'KiAssist is not running.'}
        </div>
      )}
    </div>
  );
}
