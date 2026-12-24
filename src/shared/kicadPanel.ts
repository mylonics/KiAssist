/**
 * KiCad's Remote Symbols panel around this page: it saves a part and puts it on the cursor.
 *
 * Messages go both ways as JSON.  KiCad answers each with `response_to`.  It
 * gives the page a session number first, but that message is often lost while
 * the page still loads.  Its answer to a wrong number has the right one.
 */
import type { PanelAsset } from '../types/backend';
import { place } from './backend';

interface Answer {
  command?: string;
  message_id?: number;
  response_to?: number;
  session_id?: string;
  status?: 'OK' | 'ERROR';
  error_code?: string;
  error_message?: string;
}

interface Channel {
  postMessage: (message: string) => void;
}

declare global {
  interface Window {
    kicad?: Channel;
    kiclient?: { postMessage: (message: unknown) => void };
    webkit?: { messageHandlers?: { kicad?: Channel } };
  }
}

const VERSION = 1;
/** Milliseconds.  Saving a part with a large 3D model takes a while. */
const PATIENCE = 60_000;

let session = 'unknown';
let sent = 0;
const waiting = new Map<number, (answer: Answer) => void>();

export const inKiCad = place === 'panel';

function post(command: string, more: Record<string, unknown>): number {
  const channel = window.webkit?.messageHandlers?.kicad ?? window.kicad;
  if (!channel) throw new Error('KiCad does not take parts from this page. Open it in KiCad’s Remote Symbols panel.');
  sent += 1;
  channel.postMessage(JSON.stringify({ version: VERSION, session_id: session, message_id: sent, command, status: 'OK', parameters: {}, ...more }));
  return sent;
}

function receive(message: unknown) {
  let answer: Answer;
  try {
    answer = typeof message === 'string' ? JSON.parse(message) : message as Answer;
  } catch {
    return;
  }
  if (answer.session_id) session = answer.session_id;
  if (answer.command === 'NEW_SESSION' && answer.response_to === undefined) {
    post('NEW_SESSION', { response_to: answer.message_id, parameters: { server_name: 'KiAssist', server_version: '1' } });
    return;
  }
  const take = waiting.get(answer.response_to ?? 0);
  waiting.delete(answer.response_to ?? 0);
  take?.(answer);
}

if (inKiCad) window.kiclient = { postMessage: receive };

function ask(command: string, more: Record<string, unknown> = {}): Promise<Answer> {
  return new Promise((resolve, reject) => {
    const id = post(command, more);
    const timer = setTimeout(() => {
      waiting.delete(id);
      reject(new Error('KiCad did not answer. Close its dialogs and try again.'));
    }, PATIENCE);
    waiting.set(id, (answer) => {
      clearTimeout(timer);
      resolve(answer);
    });
  });
}

/** `btoa` takes no letters beyond Latin-1, which the name of a part may have. */
const toBase64 = (value: unknown) => btoa(
  JSON.stringify(value).replace(/[\u0080-\uffff]/g, letter => `\\u${letter.charCodeAt(0).toString(16).padStart(4, '0')}`),
);

/** Give a part to KiCad.  It saves it, and with `onCursor` the user can set it down in the sheet. */
export async function giveToKiCad(assets: PanelAsset[], onCursor: boolean): Promise<void> {
  // A short question first: its answer has the number of the session.
  await ask('GET_KICAD_VERSION');
  const answer = await ask(onCursor ? 'PLACE_COMPONENT' : 'DL_COMPONENT', {
    parameters: { compression: 'NONE', library: 'Parts' },
    data: toBase64(assets),
  });
  if (answer.status !== 'OK') throw new Error(answer.error_message || 'KiCad could not take the part.');
}
