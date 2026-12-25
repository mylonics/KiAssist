/** Where messages are written: text, pictures, and what is selected in KiCad. */
import { useLayoutEffect, useRef, useState, type ClipboardEvent, type DragEvent, type FormEvent, type KeyboardEvent } from 'react';
import { addImages, imageFiles } from '../shared/images';
import { nameOf, useDock } from './store';

export function Composer({ onSend }: { onSend: () => void }) {
  const dock = useDock();
  const { draft } = dock;
  const [sending, setSending] = useState(false);
  const [dropping, setDropping] = useState(false);
  const [problem, setProblem] = useState('');
  const input = useRef<HTMLTextAreaElement>(null);
  const file = useRef<HTMLInputElement>(null);
  const ready = dock.connected && Boolean(dock.provider?.ready);
  const selection = dock.selectionDropped ? null : dock.selection;
  const sheet = dock.documents.find(document => document.kind === 'schematic')?.sheet;
  const empty = !draft.text.trim() && !draft.images.length;

  useLayoutEffect(() => {
    const element = input.current!;
    element.style.height = 'auto';
    element.style.height = `${Math.min(element.scrollHeight, 160)}px`;
  }, [draft.text]);
  useLayoutEffect(() => { if (draft.replaces) input.current?.focus(); }, [draft.replaces]);

  const add = async (files: File[]) => {
    setProblem('');
    try {
      const images = await addImages(dock.draft.images, files);
      dock.setDraft({ ...dock.draft, images });
    } catch (reason) {
      setProblem(reason instanceof Error ? reason.message : String(reason));
    }
  };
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
    if (event.key === 'Escape' && draft.replaces) dock.setDraft({ text: '', images: [] });
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    void send();
  };
  const onPaste = (event: ClipboardEvent) => {
    const files = imageFiles(event.clipboardData);
    if (!files.length) return;
    event.preventDefault();
    void add(files);
  };
  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    setDropping(false);
    const files = imageFiles(event.dataTransfer);
    if (files.length) void add(files);
  };

  const model = dock.provider?.models.find(entry => entry.id === dock.model)?.name ?? dock.model;
  const modelText = [model.replace(/^Claude /, ''), dock.provider?.effort].filter(Boolean).join(', ');
  return (
    <form
      className={`composer${dropping ? ' dropping' : ''}`} onSubmit={send}
      onDragOver={(event) => { event.preventDefault(); setDropping(true); }} onDragLeave={() => setDropping(false)} onDrop={onDrop}
    >
      {draft.replaces && (
        <p className="quiet">
          You change an earlier message. What came after it leaves the chat; your design stays as it is.{' '}
          <button type="button" className="link" onClick={() => dock.setDraft({ text: '', images: [] })}>Cancel</button>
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
      {draft.images.length > 0 && (
        <div className="thumbs">
          {draft.images.map((image, index) => (
            <span key={index}>
              <img src={image} alt={`Picture ${index + 1}`} />
              <button
                type="button" aria-label={`Remove picture ${index + 1}`}
                onClick={() => dock.setDraft({ ...draft, images: draft.images.filter((_, other) => other !== index) })}
              >×</button>
            </span>
          ))}
        </div>
      )}
      <textarea
        ref={input} rows={1} value={draft.text} disabled={!dock.connected} aria-label="Message"
        placeholder={dock.busy ? 'Add something. The assistant gets it with its next step' : 'Ask, or describe a change'}
        onChange={event => dock.setDraft({ ...draft, text: event.target.value })} onKeyDown={onKeyDown} onPaste={onPaste}
      />
      {problem && <p className="problem" role="alert">{problem}</p>}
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
        <input
          ref={file} type="file" accept="image/*" multiple hidden
          onChange={(event) => { void add([...(event.target.files ?? [])]); event.target.value = ''; }}
        />
        <button type="button" className="icon" aria-label="Add a picture" title="Add a picture. You can also paste one." onClick={() => file.current?.click()}>
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 3h12v10H2zM2 11l4-4 3 3 2-2 3 3M10.5 6h.01" /></svg>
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
  if (!corrections.length && !dock.waiting.length) return null;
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
      {dock.waiting.map(message => (
        <li key={message.id}>
          <div className="row">
            <span className="quiet">{dock.sentWhen(message)}</span>
            {!dock.busy && <button type="button" className="link" disabled={!dock.provider?.ready} onClick={() => dock.sendWaiting(message)}>Send now</button>}
            {!message.shown && <button type="button" className="link" onClick={() => dock.editWaiting(message)}>Edit</button>}
            <button type="button" className="link" onClick={() => dock.dropWaiting(message)}>Remove</button>
          </div>
          <p>{message.shown || message.text || 'Picture'}</p>
          {message.problem && <p className="problem" role="alert">{message.problem}</p>}
        </li>
      ))}
    </ul>
  );
}
