/** The dock: a chat beside the schematic that knows what is selected. */
import { useCallback, useEffect, useLayoutEffect, useRef } from 'react';
import { place } from '../shared/backend';
import type { SessionMessage } from '../types/backend';
import { Asking, PlanProgress } from './Asking';
import { Approval } from './Changes';
import { Chats } from './Chats';
import { Check } from './Check';
import { Composer, Waiting } from './Composer';
import { Entry, Question, Reply, Thoughts, Working } from './Message';
import { PartActions, Parts } from './Parts';
import { nameOf, useDock } from './store';

/** Follow the end of the chat, unless the user scrolled up.  Other views start at the top. */
function useFollow(change: unknown, isChat: boolean) {
  const area = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const before = useRef(0);
  const onScroll = () => {
    const { scrollTop, scrollHeight, clientHeight } = area.current!;
    const atEnd = scrollHeight - scrollTop - clientHeight < 60;
    // Further from the end without moving up: the chat got longer, the user did not scroll.
    if (isChat && (atEnd || scrollTop < before.current)) follow.current = atEnd;
    before.current = scrollTop;
  };
  useLayoutEffect(() => {
    follow.current = isChat;
    area.current?.scrollTo({ top: isChat ? area.current.scrollHeight : 0 });
  }, [isChat]);
  useLayoutEffect(() => {
    if (follow.current) area.current?.scrollTo({ top: area.current.scrollHeight });
  }, [change]);
  useEffect(() => {
    // Pictures arrive later and make the chat longer, and what is above the input takes room from it.
    const sizes = new ResizeObserver(() => { if (follow.current) area.current?.scrollTo({ top: area.current.scrollHeight }); });
    if (area.current?.firstElementChild) [area.current, area.current.firstElementChild].forEach(element => sizes.observe(element));
    return () => sizes.disconnect();
  }, []);
  return { area, onScroll, jump: () => { follow.current = true; } };
}

const VIEWS = [['chat', 'Chat'], ['parts', 'Parts'], ['check', 'Check']] as const;

function Tabs() {
  const dock = useDock();
  const errors = dock.check?.findings.filter(finding => finding.severity === 'error').length ?? 0;
  const hints = {
    chat: dock.view !== 'chat' && (dock.run?.approval || dock.run?.question) ? 'waits for you' : '',
    parts: '',
    check: dock.check?.running ? '…' : errors ? String(errors) : '',
  };
  return (
    <nav className="tabs">
      {VIEWS.map(([view, label]) => (
        <button type="button" key={view} aria-pressed={dock.view === view} onClick={() => dock.show(view)}>
          {label}{hints[view] && <span className="badge">{hints[view]}</span>}
        </button>
      ))}
      {(dock.view === 'chat' || dock.view === 'chats') && (
        <button type="button" className="end" aria-pressed={dock.view === 'chats'} onClick={() => dock.show('chats')}>Earlier chats</button>
      )}
    </nav>
  );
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
      <Tabs />
    </header>
  );
}

/** What keeps the dock from working, if anything does. */
function Notice() {
  const dock = useDock();
  if (!dock.connected) return <p className="notice" role="status">KiAssist is not running. Start it, and this goes on by itself.</p>;
  // Finding and placing parts needs no model.
  if (dock.provider && !dock.provider.ready && dock.view !== 'parts') {
    return (
      <p className="notice">
        {dock.provider.not_ready_reason || 'No AI model is set up.'}{' '}
        <button type="button" className="link" onClick={() => dock.openMainWindow()}>Set it up in KiAssist</button>
        {dock.provider.agent && <> or <button type="button" className="link" onClick={() => dock.checkProvider()}>check again</button></>}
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

function Chat({ history }: { history: SessionMessage[] }) {
  const dock = useDock();
  const { run } = dock;
  const edit = useCallback((message: SessionMessage) => dock.edit(message), [dock]);
  const asks = run && (run.approval || run.question);
  // A plan that goes on is shown once, where it is now.
  const plans = [...history.map(message => message.meta?.plan?.title), run?.plan?.title];
  const idle = run && !run.done && !asks && !run.tool_history.some(step => step.running);
  return (
    <div className="chat" onClick={dock.followName}>
      {!history.length && !run && dock.connected && <Empty />}
      {history.map((message, index) => (
        <Entry
          key={message.id ?? index} message={message} onEdit={dock.busy ? undefined : edit}
          planGoesOn={plans.lastIndexOf(message.meta?.plan?.title) > index}
        />
      ))}
      {run && (
        <>
          <Question text={run.user_text} selection={run.selection} images={run.images} />
          <div className="reply">
            <Thoughts text={run.thinking} />
            <Reply parts={run.parts} steps={run.tool_history} since={dock.activitySince} />
            {idle && <p className="quiet"><Working label={run.activity ?? (run.parts.length ? 'Working' : 'Thinking')} since={dock.activitySince || Date.now()} /></p>}
            {run.approval && <Approval run={run} />}
            {run.question && <Asking key={run.question.id} question={run.question} />}
            {run.error && <p className="problem" role="alert">{run.error}</p>}
            {run.cancelled && <p className="quiet">Stopped</p>}
          </div>
        </>
      )}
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
  const { area, onScroll, jump } = useFollow(run ?? dock.history, dock.view === 'chat');
  return (
    <div className="dock">
      <Header />
      <main ref={area} onScroll={onScroll}>
        <div>
          {dock.view === 'chat' && <Chat history={history} />}
          {dock.view === 'parts' && <Parts />}
          {dock.view === 'check' && <Check />}
          {dock.view === 'chats' && <Chats />}
        </div>
      </main>
      <Notice />
      {dock.view === 'parts' && <PartActions />}
      {dock.view === 'chat' && (
        <div>
          {run?.plan?.agreed && <PlanProgress plan={run.plan} />}
          <Waiting />
          <Composer onSend={jump} />
        </div>
      )}
    </div>
  );
}
