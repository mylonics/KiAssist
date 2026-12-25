/** The dock: a chat beside KiCad that knows what is selected there, and pages for parts, the board and the check. */
import { useCallback, useEffect, useLayoutEffect, useRef } from 'react';
import { place } from '../shared/backend';
import { errorsOf } from '../shared/findings';
import { piecesOf } from '../shared/runs';
import type { SessionMessage } from '../types/backend';
import { Asking, PlanProgress } from './Asking';
import { Board, BoardActions } from './Board';
import { useBoard } from './boardStore';
import { Approval } from './Changes';
import { Chats } from './Chats';
import { Check } from './Check';
import { Composer, Waiting } from './Composer';
import { Entry, Question, Reply, Working } from './Message';
import { PartActions, Parts } from './Parts';
import { dock, nameOf, useDock } from './store';

/** Follow the end of the chat, unless the user scrolled up.  Other views start at the top. */
function useFollow(change: unknown, isChat: boolean) {
  const area = useRef<HTMLDivElement>(null);
  const follow = useRef(isChat);
  const before = useRef(0);
  const toEnd = () => { if (follow.current && !dock.reading) area.current?.scrollTo({ top: area.current.scrollHeight }); };
  const onScroll = () => {
    const { scrollTop, scrollHeight, clientHeight } = area.current!;
    const atEnd = scrollHeight - scrollTop - clientHeight < 60;
    // Further from the end without moving up: the chat got longer, the user did not scroll.
    if (isChat && (atEnd || scrollTop < before.current)) dock.reading = !atEnd;
    before.current = scrollTop;
  };
  useLayoutEffect(() => {
    follow.current = isChat;
    dock.reading = false;
    area.current?.scrollTo({ top: isChat ? area.current.scrollHeight : 0 });
  }, [isChat]);
  useLayoutEffect(toEnd, [change]);
  useEffect(() => {
    // Pictures arrive later and make the chat longer, and what is above the input takes room from it.
    const sizes = new ResizeObserver(toEnd);
    if (area.current?.firstElementChild) [area.current, area.current.firstElementChild].forEach(element => sizes.observe(element));
    return () => sizes.disconnect();
  }, []);
  return { area, onScroll, jump: () => { dock.reading = false; } };
}

const VIEWS = [['chat', 'Chat'], ['parts', 'Parts'], ['board', 'Board'], ['check', 'Check']] as const;

function Tabs() {
  const dock = useDock();
  const board = useBoard();
  const { hasBoardPage, project } = dock;
  useEffect(() => { if (hasBoardPage && project) void board.read(); }, [board, hasBoardPage, project]);
  const errors = errorsOf(dock.check?.findings ?? []).length;
  const hints = {
    chat: dock.view === 'chat' || !dock.busy ? '' : dock.run?.approval || dock.run?.question ? 'waits for you' : '…',
    parts: '',
    board: board.count ? String(board.count) : '',
    check: dock.check?.running ? '…' : errors ? String(errors) : '',
  };
  return (
    <nav className="tabs">
      {VIEWS.filter(([view]) => view !== 'board' || hasBoardPage).map(([view, label]) => (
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
  // Parts and the board need no model.
  if (dock.provider && !dock.provider.ready && dock.view !== 'parts' && dock.view !== 'board') {
    return (
      <p className="notice">
        {dock.provider.not_ready_reason || 'No AI model is set up.'}{' '}
        <button type="button" className="link" onClick={() => dock.openMainWindow()}>Set it up in KiAssist</button>
        {dock.provider.agent && <> or <button type="button" className="link" onClick={() => dock.checkProvider()}>check again</button></>}
      </p>
    );
  }
  const waiting = dock.asked;
  if (waiting > 0 && dock.view !== 'chat') {
    return (
      <p className="notice" role="status">
        The assistant does {waiting === 1 ? 'this' : `these ${waiting} things`} after the running reply.{' '}
        <button type="button" className="link" onClick={() => dock.show('chat')}>Go to the chat</button>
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
    <div className="nothing">
      <p>{dock.documents.length || inPanel
        ? 'Select something in KiCad and say what should happen with it, or ask about the design.'
        : 'No design is open in KiCad, or its API is off. KiAssist’s settings under “KiCad” show how to connect.'}
      </p>
      <p className="quiet">You see every change before it goes into your design.</p>
    </div>
  );
}

function Chat() {
  const dock = useDock();
  const { run, before: history } = dock;
  const edit = useCallback((message: SessionMessage) => dock.edit(message), [dock]);
  // A plan that goes on is shown once, where it is now.
  const plans = [...history.map(message => message.meta?.plan?.title), run?.plan?.title];
  return (
    <div className="chat" onClickCapture={dock.clicked}>
      {!history.length && !run && dock.connected && <Empty />}
      {history.map((message, index) => (
        <Entry
          key={message.id ?? index} message={message} onEdit={dock.busy ? undefined : edit}
          unfolded={dock.unfolded === message.id} goOn={index === history.length - 1 && !run ? dock.goOnLabel(message) : ''}
          planGoesOn={plans.lastIndexOf(message.meta?.plan?.title) > index}
        />
      ))}
      {run && (
        <>
          <Question text={run.user_text} selection={run.selection} images={run.images} />
          <div className="reply">
            <Reply pieces={piecesOf(run.parts, run.tool_history)} thoughts={run.thinking} since={dock.activitySince} />
            {dock.thinking && <p className="quiet"><Working label={run.activity ?? (run.parts.length ? 'Working' : 'Thinking')} since={dock.activitySince || Date.now()} /></p>}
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
  const { area, onScroll, jump } = useFollow(run ?? dock.history, dock.view === 'chat');
  return (
    <div className="dock">
      <Header />
      <main ref={area} onScroll={onScroll}>
        <div>
          {dock.view === 'chat' && <Chat />}
          {dock.view === 'parts' && <Parts />}
          {dock.view === 'board' && <Board />}
          {dock.view === 'check' && <Check />}
          {dock.view === 'chats' && <Chats />}
        </div>
      </main>
      <Notice />
      {dock.view === 'parts' && <PartActions />}
      {dock.view === 'board' && <BoardActions />}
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
