/** Questions and replies. */
import { memo, useEffect, useState, type ReactNode } from 'react';
import { renderMarkdown } from '../shared/markdown';
import type { RunPart, SessionMessage, StreamToolEntry } from '../types/backend';
import { Placed } from './Changes';

export const Text = memo(({ text }: { text: string }) => (
  <div className="text" dangerouslySetInnerHTML={{ __html: renderMarkdown(text) }} />
));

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

/** Text and tool calls in the order they came. */
export function Reply({ parts, steps, since = 0 }: { parts: RunPart[]; steps: StreamToolEntry[]; since?: number }) {
  const shown: ReactNode[] = [];
  let group: number[] = [];
  const flush = () => {
    if (!group.length) return;
    const indices = group;
    group = [];
    shown.push(
      <div className="steps" key={`steps-${indices[0]}`}>
        {indices.map(index => <Step key={index} step={steps[index]} since={since} />)}
      </div>,
    );
    for (const index of indices) {
      const step = steps[index];
      if (step.name === 'kicad_place' && !step.running && !step.is_error) {
        shown.push(<Placed key={`placed-${index}`} draftId={String(step.arguments.draft_id ?? '')} />);
      }
    }
  };
  parts.forEach((part, index) => {
    if (part.type === 'tool') {
      if (steps[part.index]) group.push(part.index);
    } else if (part.text.trim()) {
      flush();
      shown.push(<Text key={`text-${index}`} text={part.text} />);
    }
  });
  flush();
  return shown;
}

export function Question({ text, selection }: { text: string; selection?: string }) {
  return (
    <div className="question">
      <div className="bubble">{text}</div>
      {selection && <div className="quiet">with {selection} selected</div>}
    </div>
  );
}

/** An entry of the saved chat. */
export const Entry = memo(({ message }: { message: SessionMessage }) => {
  const meta = message.meta ?? {};
  if (message.role === 'user') return <Question text={message.content} selection={meta.selection} />;
  const steps = meta.tool_history ?? [];
  const parts: RunPart[] = meta.parts
    ?? [...(message.content ? [{ type: 'text' as const, text: message.content }] : []), ...steps.map((_, index) => ({ type: 'tool' as const, index }))];
  const error = meta.error ?? meta.error_card?.body;
  return (
    <div className="reply">
      <Reply parts={parts} steps={steps} />
      {error && <p className="problem" role="alert">{error}</p>}
      {meta.cancelled && <p className="quiet">Stopped</p>}
    </div>
  );
});
