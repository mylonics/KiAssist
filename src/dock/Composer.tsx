/** Where messages are written: text, and what is selected in KiCad. */
import { useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import { nameOf, useDock } from './store';

export function Composer({ onSend }: { onSend: () => void }) {
  const dock = useDock();
  const { draft } = dock;
  const [sending, setSending] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const ready = dock.connected && Boolean(dock.provider?.ready);
  const selection = dock.selectionDropped ? null : dock.selection;
  const sheet = dock.documents.find(document => document.kind === 'schematic')?.sheet;
  const empty = !draft.text.trim();

  useLayoutEffect(() => {
    const element = input.current!;
    element.style.height = 'auto';
    element.style.height = `${Math.min(element.scrollHeight, 160)}px`;
  }, [draft.text]);
  useLayoutEffect(() => { if (draft.replaces) input.current?.focus(); }, [draft.replaces]);

  const send = async (event?: FormEvent) => {
    event?.preventDefault();
    if (empty || !ready || sending) return;
    onSend();
    setSending(true);
    await dock.send();
    setSending(false);
    input.current?.focus();
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === 'Escape' && draft.replaces) dock.setDraft({ text: '' });
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    void send();
  };

  const model = dock.provider?.models.find(entry => entry.id === dock.model)?.name ?? dock.model;
  const modelText = [model.replace(/^Claude /, ''), dock.provider?.effort].filter(Boolean).join(', ');
  return (
    <form className="composer" onSubmit={send}>
      {draft.replaces && (
        <p className="quiet">
          You change an earlier message. What came after it leaves the chat; your design stays as it is.{' '}
          <button type="button" className="link" onClick={() => dock.setDraft({ text: '' })}>Cancel</button>
        </p>
      )}
      {(selection || (sheet && sheet !== '/')) && (
        <div className="chips">
          {selection && (
            <span className="chip">
              {selection.label} selected
              <button type="button" aria-label="Do not send the selection" onClick={() => dock.dropSelection()}>×</button>
            </span>
          )}
          {sheet && sheet !== '/' && <span className="chip plain">{nameOf(sheet)} sheet</span>}
        </div>
      )}
      <textarea
        ref={input} rows={1} value={draft.text} disabled={!dock.connected} aria-label="Message"
        placeholder={dock.busy ? 'Add something. The assistant gets it with its next step' : 'Ask, or describe a change'}
        onChange={event => dock.setDraft({ ...draft, text: event.target.value })} onKeyDown={onKeyDown}
      />
      <div className="row tools">
        <label className="mode" title="Removing something always asks.">
          <select
            value={dock.editsAllowed ? 'allow' : 'ask'} aria-label="Edits"
            onChange={event => dock.allowEdits(event.target.value === 'allow')}
          >
            <option value="ask">Ask before edits</option>
            <option value="allow">Edits without asking</option>
          </select>
        </label>
        <button type="button" className="link model" title={`${modelText}. Change it in KiAssist's window.`} onClick={() => dock.openMainWindow()}>
          {modelText}
        </button>
        <span className="row send">
          {dock.busy && <button type="button" onClick={() => dock.stop()}>Stop</button>}
          {dock.busy && !empty && (
            <button type="button" title="Keeps the message until the reply is finished" onClick={() => dock.sendLater()}>Send later</button>
          )}
          {(!dock.busy || !empty) && (
            <button type="submit" className="primary" disabled={empty || !ready || sending}>
              {draft.replaces ? 'Send again' : dock.busy ? 'Add now' : 'Send'}
            </button>
          )}
        </span>
      </div>
    </form>
  );
}

/** Messages on their way: added to the running reply, or waiting for its end. */
export function Waiting() {
  const dock = useDock();
  const corrections = dock.run?.done ? [] : dock.run?.corrections ?? [];
  if (!corrections.length && !dock.queue.length) return null;
  return (
    <ul className="waiting">
      {corrections.map(correction => (
        <li key={correction.id}>
          <div className="row">
            <span className="quiet">With the next step</span>
            <button type="button" className="link" onClick={() => dock.withdraw(correction.id)}>Take back</button>
          </div>
          <p>{correction.text}</p>
        </li>
      ))}
      {dock.queue.map((draft, index) => (
        <li key={index}>
          <div className="row">
            <span className="quiet">After this reply</span>
            <button type="button" className="link" onClick={() => dock.dropQueued(draft)}>Remove</button>
          </div>
          <p>{draft.text}</p>
        </li>
      ))}
    </ul>
  );
}
