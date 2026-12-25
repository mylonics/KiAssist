/** Questions and replies. */
import { memo, useEffect, useState } from 'react';
import { renderMarkdown } from '../shared/markdown';
import type { SessionMessage, StreamToolEntry } from '../types/backend';
import type { KnownNames } from '../shared/names';
import { savedPieces, workOf, type Piece, type Work } from '../shared/runs';
import { PlanProgress } from './Asking';
import { Placed } from './Changes';
import { parts } from './partsStore';
import { useDock } from './store';

export const Text = memo(({ text, names }: { text: string; names?: KnownNames }) => (
  <div className="text" dangerouslySetInnerHTML={{ __html: renderMarkdown(text, false, names) }} />
));

/** How the model came to its answer, if it says so. */
function Thoughts({ text }: { text?: string }) {
  if (!text?.trim()) return null;
  return (
    <details className="more thoughts">
      <summary>Thoughts</summary>
      <Text text={text} />
    </details>
  );
}

/** Seconds since *start*, counted while mounted. */
function useSeconds(start: number): number {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  return Math.max(0, Math.floor((now - start) / 1000));
}

export function Working({ label, since }: { label: string; since: number }) {
  const seconds = useSeconds(since);
  return <span role="status">{label}…{seconds >= 3 && ` ${seconds} s`}</span>;
}

/** One tool call.  The raw call is one click away. */
export function Step({ step, since }: { step: StreamToolEntry; since: number }) {
  const label = step.label.replace(/…$/, '');
  const state = step.running ? 'busy' : step.is_error ? 'failed' : '';
  return (
    <details className={`step ${state}`}>
      <summary>
        <span className={`dot ${state}`} aria-hidden="true" />
        <span className="what">{step.running ? <Working label={label} since={since} /> : label}</span>
        <span className="result">{step.running ? '' : step.result ?? (step.is_error ? 'It did not work' : '')}</span>
      </summary>
      <p><code>{step.name}</code>{!step.running && ` in ${step.duration_ms} ms`}</p>
      {step.is_error && step.result && <p>{step.result}</p>}
      {Object.keys(step.arguments).length > 0 && <pre>{JSON.stringify(step.arguments, null, 2)}</pre>}
      {step.content_summary && <pre>{step.content_summary}</pre>}
    </details>
  );
}

/** A symbol that the assistant drew, to be looked at before it is saved. */
function Drawn({ name }: { name: string }) {
  const dock = useDock();
  const open = () => {
    dock.show('parts');
    void parts.openDrawn(name);
  };
  return (
    <div className="card placed">
      <div className="row">
        <span className="grow">The symbol of <b>{name}</b> is drawn. It is not saved yet.</span>
        <button type="button" onClick={open}>Look at it</button>
      </div>
    </div>
  );
}

/** Text and tool calls in the order they came.  *work* is put away behind one line, unless it is *unfolded*. */
export function Reply({ pieces, thoughts, since = 0, work = null, unfolded = false }: {
  pieces: Piece[]; thoughts?: string; since?: number; work?: Work | null; unfolded?: boolean;
}) {
  const { names } = useDock();
  const [open, setOpen] = useState(unfolded);
  const folded = Boolean(work) && !open;
  const shown = pieces.map((piece, index) => {
    if (folded && work?.hidden.has(piece)) return null;
    switch (piece.type) {
      case 'text': return <Text key={index} text={piece.text} names={names} />;
      case 'user': return <Question key={index} text={piece.text} />;
      case 'note': return <p key={index} className="quiet">{piece.text}</p>;
      case 'draft': return <Placed key={index} draftId={piece.id} />;
      case 'drawn': return <Drawn key={index} name={piece.name} />;
      case 'steps': return <div className="steps" key={index}>{piece.steps.map((step, at) => <Step key={at} step={step} since={since} />)}</div>;
    }
  });
  return (
    <>
      {work && (
        <button type="button" className="work" aria-expanded={open} onClick={() => setOpen(!open)}>
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6 4l4 4-4 4" /></svg>{work.label}
        </button>
      )}
      {!folded && <Thoughts text={thoughts} />}
      {shown}
    </>
  );
}

export function Question({ text, selection, images = [], onEdit }: {
  text: string; selection?: string; images?: string[]; onEdit?: () => void;
}) {
  return (
    <div className="question">
      {images.length > 0 && <div className="sent-images">{images.map((image, index) => <img key={index} src={image} alt={`Picture ${index + 1}`} />)}</div>}
      {text && <div className="bubble">{text}</div>}
      <div className="quiet">
        {selection && `with ${selection} selected`}
        {onEdit && <button type="button" className="link edit" onClick={onEdit}>Edit</button>}
      </div>
    </div>
  );
}

/** An entry of the saved chat. */
export const Entry = memo(({ message, planGoesOn, unfolded, goOn, onEdit }: {
  message: SessionMessage; planGoesOn?: boolean; unfolded?: boolean;
  /** The button to go on after a limit, if there is something to go on with. */
  goOn?: string;
  onEdit?: (message: SessionMessage) => void;
}) => {
  const dock = useDock();
  const meta = message.meta ?? {};
  if (message.role === 'user') {
    return (
      <Question
        text={message.content} selection={meta.selection} images={message.images}
        onEdit={onEdit && !message.ui_only ? () => onEdit(message) : undefined}
      />
    );
  }
  const error = meta.error ?? meta.error_card?.body;
  const pieces = savedPieces(message);
  return (
    <div className="reply">
      <Reply pieces={pieces} thoughts={meta.thinking} work={workOf(pieces, meta.worked_ms)} unfolded={unfolded} />
      {meta.plan && !planGoesOn && <PlanProgress plan={meta.plan} />}
      {error && <p className="problem" role="alert">{error}</p>}
      {goOn && <p><button type="button" onClick={() => dock.goOn(message)}>{goOn}</button></p>}
      {meta.cancelled && <p className="quiet">Stopped</p>}
    </div>
  );
});
