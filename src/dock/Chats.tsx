/** Earlier chats about the project. */
import { count } from '../shared/partWork';
import { useDock } from './store';

const day = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });

export function Chats() {
  const dock = useDock();
  if (!dock.sessions.length) return <div className="nothing"><p>There are no earlier chats about this project.</p></div>;
  return (
    <ul className="chats">
      {dock.sessions.map(session => (
        <li key={session.session_id}>
          <button
            type="button" disabled={dock.busy} aria-current={session.session_id === dock.sessionId}
            onClick={() => dock.openChat(session.session_id)}
          >
            <span>{session.title || 'Chat without a question'}</span>
            <span className="quiet">{day.format(new Date(session.last_at))}, {count(session.question_count, 'question')}</span>
          </button>
        </li>
      ))}
    </ul>
  );
}
