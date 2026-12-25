/**
 * The connection to KiAssist's local server: calls and events.
 *
 * Used by the app's window, the dock and the panel inside KiCad.  The key
 * comes with the page's address, after the #, which is never sent anywhere.
 */
import type { BackendApi, BackendEvent, DockView } from '../types/backend';

const STORED_KEY = 'kiassist-key';

function readOption(name: string): string | null {
  return new URLSearchParams(location.hash.slice(1)).get(name);
}

const key = readOption('key') ?? sessionStorage.getItem(STORED_KEY);
if (key) sessionStorage.setItem(STORED_KEY, key); // survives a changed #

/** Where this page is shown: `panel` in KiCad, `window` for the floating dock. */
export const place = readOption('place') ?? '';

/** The page that the dock opens with, if one was asked for. */
export const startView = (readOption('view') ?? '') as DockView | '';

export function hasBackend(): boolean {
  return Boolean(key);
}

/** The backend answered with an error, or did not answer. */
export class BackendError extends Error {}

/** A call that was answered, for the log for developers. */
export interface Call {
  method: string;
  args: unknown[];
  result?: unknown;
  error?: string;
  started: number;
  milliseconds: number;
}

/** Called after each call.  Nobody listens unless the log is shown. */
export const callListeners = new Set<(call: Call) => void>();

async function call(method: string, args: unknown[]): Promise<unknown> {
  if (!callListeners.size) return ask(method, args);
  const started = Date.now();
  const tell = (how: Pick<Call, 'result' | 'error'>) => callListeners.forEach(
    listener => listener({ method, args, started, milliseconds: Date.now() - started, ...how }),
  );
  try {
    const result = await ask(method, args);
    tell({ result });
    return result;
  } catch (reason) {
    tell({ error: String(reason) });
    throw reason;
  }
}

async function ask(method: string, args: unknown[]): Promise<unknown> {
  let response: Response;
  try {
    response = await fetch(`/api/${method}`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${key}`, 'Content-Type': 'application/json' },
      body: JSON.stringify(args.map(value => value ?? null)),
    });
  } catch {
    throw new BackendError('KiAssist is not running.');
  }
  const answer = await response.json().catch(() => ({ error: `HTTP ${response.status}` }));
  if (!response.ok) throw new BackendError(answer.error ?? `HTTP ${response.status}`);
  return answer.result;
}

/** Every public method of the backend, by name. */
export const backend = new Proxy({} as BackendApi, {
  get: (_target, method) => (typeof method === 'string' && method !== 'then'
    ? (...args: unknown[]) => call(method, args)
    : undefined),
});

type Listener = (event: BackendEvent) => void;

const listeners = new Set<Listener>();
let socket: WebSocket | null = null;
let retryDelay = 500;
let retryTimer: ReturnType<typeof setTimeout> | undefined;
let wantsKiCad = false;

function connect() {
  const address = `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/events`;
  const opened = new WebSocket(address);
  socket = opened;
  opened.onopen = () => opened.send(JSON.stringify({ key, kicad: wantsKiCad, looking: document.hasFocus() }));
  opened.onmessage = (message) => {
    retryDelay = 500;
    for (const event of JSON.parse(message.data) as BackendEvent[]) emit(event);
  };
  opened.onclose = () => {
    emit({ type: 'disconnected' });
    retryTimer = setTimeout(connect, retryDelay);
    retryDelay = Math.min(retryDelay * 2, 5_000);
  };
}

// The system stops the timers of a page that cannot be seen.
document.addEventListener('visibilitychange', () => {
  if (document.hidden || socket?.readyState !== WebSocket.CLOSED) return;
  clearTimeout(retryTimer);
  connect();
});

/** Tell if the user looks at this page.  If they look at none, the system calls them when they are needed. */
function tellLooking() {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ looking: document.hasFocus() && !document.hidden }));
}
window.addEventListener('focus', tellLooking);
window.addEventListener('blur', tellLooking);
document.addEventListener('visibilitychange', tellLooking);

function emit(event: BackendEvent) {
  for (const listener of [...listeners]) listener(event);
}

/**
 * Follow what happens.  After every (re)connection a `state` event comes
 * first.  Returns a function that stops it.
 */
export function onEvent(listener: Listener): () => void {
  listeners.add(listener);
  if (!socket && key) connect();
  return () => listeners.delete(listener);
}

/** Also get `kicad` events. */
export function watchKiCad(): void {
  wantsKiCad = true;
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ kicad: true }));
}
