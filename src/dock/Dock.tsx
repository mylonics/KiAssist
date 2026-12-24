/** The dock: a chat beside the schematic that knows what is selected. */
import { useEffect, useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import { place } from '../shared/backend';
import { Approval } from './Changes';
import { Entry, Question, Reply, Working } from './Message';
import { nameOf, useDock } from './store';

/** Follow the end of the chat, unless the user scrolled up. */
function useFollow(change: unknown) {
  const area = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const onScroll = () => {
    const { scrollTop, scrollHeight, clientHeight } = area.current!;
    follow.current = scrollHeight - scrollTop - clientHeight < 60;
  };
  useLayoutEffect(() => {
    if (follow.current) area.current?.scrollTo({ top: area.current.scrollHeight });
  }, [change]);
  useEffect(() => {
    // Pictures arrive later and make the chat longer.
    const grown = new ResizeObserver(() => { if (follow.current) area.current?.scrollTo({ top: area.current.scrollHeight }); });
    if (area.current?.firstElementChild) grown.observe(area.current.firstElementChild);
    return () => grown.disconnect();
  }, []);
  return { area, onScroll, jump: () => { follow.current = true; } };
}

function Header() {
  const dock = useDock();
  const other = dock.otherProject;
  return (
    <header>
      <div className="row">
        <span className="project" title={dock.project ?? ''}>{dock.projectName || 'No project'}</span>
        <button type="button" onClick={() => dock.newChat()} disabled={dock.busy}>New chat</button>
        <button type="button" onClick={() => dock.openMainWindow()}>Open KiAssist</button>
      </div>
      {other && (
        <div className="row note">
          <span>KiCad shows {other.project_name || nameOf(other.file)}.</span>
          <button type="button" disabled={dock.busy} onClick={() => dock.useProject(other)}>Work on it</button>
        </div>
      )}
    </header>
  );
}

function Composer({ onSend }: { onSend: () => void }) {
  const dock = useDock();
  const [text, setText] = useState('');
  const [sending, setSending] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const ready = dock.connected && Boolean(dock.provider?.ready);
  const selection = dock.selectionDropped ? null : dock.selection;
  const sheet = dock.documents.find(document => document.kind === 'schematic')?.sheet;

  useLayoutEffect(() => {
    const element = input.current!;
    element.style.height = 'auto';
    element.style.height = `${Math.min(element.scrollHeight, 160)}px`;
  }, [text]);

  const send = async (event?: FormEvent) => {
    event?.preventDefault();
    if (!text.trim() || !ready || sending) return;
    onSend();
    setSending(true);
    if (await dock.send(text.trim())) setText('');
    setSending(false);
    input.current?.focus();
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    void send();
  };

  const model = dock.provider?.models.find(entry => entry.id === dock.model)?.name ?? dock.model;
  const modelText = [model.replace(/^Claude /, ''), dock.provider?.effort].filter(Boolean).join(', ');
  return (
    <form className="composer" onSubmit={send}>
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
        ref={input} rows={1} value={text} disabled={!dock.connected} aria-label="Message"
        placeholder="Ask, or describe a change"
        onChange={event => setText(event.target.value)} onKeyDown={onKeyDown}
      />
      <div className="row">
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
        {dock.busy && !text.trim()
          ? <button type="button" onClick={() => dock.stop()}>Stop</button>
          : (
            <button type="submit" className="primary" disabled={!text.trim() || !ready || sending} title={dock.busy ? 'Stops the reply and goes on from here' : undefined}>
              Send
            </button>
          )}
      </div>
    </form>
  );
}

/** What keeps the dock from working, if anything does. */
function Notice() {
  const dock = useDock();
  if (!dock.connected) return <p className="notice" role="status">KiAssist is not running. Start it, and this goes on by itself.</p>;
  if (dock.provider && !dock.provider.ready) {
    return (
      <p className="notice">
        {dock.provider.not_ready_reason || 'No AI model is set up.'}{' '}
        <button type="button" className="link" onClick={() => dock.openMainWindow()}>Set it up in KiAssist</button>
      </p>
    );
  }
  if (dock.problem) {
    return (
      <p className="notice problem" role="alert">
        {dock.problem} <button type="button" className="link" onClick={() => dock.clearProblem()}>Dismiss</button>
      </p>
    );
  }
  return null;
}

function Empty() {
  const dock = useDock();
  const inPanel = place === 'panel';
  return (
    <div className="empty">
      <p>{dock.documents.length || inPanel
        ? 'Select something in KiCad and say what should happen with it, or ask about the design.'
        : 'No design is open in KiCad, or its API is off. KiAssist’s settings under “KiCad” show how to connect.'}
      </p>
      <p className="quiet">You see every change before it goes into your design.</p>
    </div>
  );
}

export function Dock() {
  const dock = useDock();
  const { run } = dock;
  // The saved chat already has the question of the running reply.
  const history = run
    ? dock.history.filter(message => message.id !== run.user_message_id && message.id !== run.assistant_message_id)
    : dock.history;
  const { area, onScroll, jump } = useFollow(run ?? dock.history);
  const idle = run && !run.done && !run.approval && !run.tool_history.some(step => step.running);
  return (
    <div className="dock">
      <Header />
      <main ref={area} onScroll={onScroll}>
        <div className="chat">
          {!history.length && !run && dock.connected && <Empty />}
          {history.map((message, index) => <Entry key={message.id ?? index} message={message} />)}
          {run && (
            <>
              <Question text={run.user_text} selection={run.selection} />
              <div className="reply">
                <Reply parts={run.parts} steps={run.tool_history} since={dock.activitySince} />
                {idle && <p className="quiet"><Working label={run.activity ?? (run.parts.length ? 'Working' : 'Thinking')} since={dock.activitySince || Date.now()} /></p>}
                {run.approval && <Approval run={run} />}
                {run.error && <p className="problem" role="alert">{run.error}</p>}
                {run.cancelled && <p className="quiet">Stopped</p>}
              </div>
            </>
          )}
        </div>
      </main>
      <Notice />
      <Composer onSend={jump} />
    </div>
  );
}
