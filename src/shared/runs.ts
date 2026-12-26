/** Keeps a copy of a run up to date with the backend's events. */
import type { BackendEvent, Plan, RunPart, RunState, SessionMessage, StreamToolEntry } from '../types/backend';
import { lasting } from './times';

/** Note when the running steps of *run* began, as this window sees it. */
export function timed(run: RunState): RunState {
  run.tool_history.forEach(began);
  return run;
}

function began(step: StreamToolEntry): StreamToolEntry {
  if (step.running) step.since = Date.now() - step.duration_ms;
  return step;
}

/** The last thing the assistant thought, short enough for a line. */
export function lastThought(thoughts = ''): string {
  const lines = thoughts.split('\n').map(line => line.replace(/[*#`_]+/g, '').trim()).filter(Boolean);
  return lines.pop()?.split(/(?<=[.!?])\s+/).pop() ?? '';
}

/** Apply *event* to *run*; events of other runs change nothing. */
export function applyEvent(run: RunState, event: BackendEvent): void {
  if (!('stream_id' in event) || event.stream_id !== run.stream_id) return;
  if (event.type === 'thinking') run.thought = (run.thought ?? '') + event.text;
  else if (['text', 'tool', 'activity', 'part'].includes(event.type)) run.thought = '';
  switch (event.type) {
    case 'text': {
      run.text += event.text;
      const last = run.parts[run.parts.length - 1];
      if (last?.type === 'text') last.text += event.text;
      else run.parts.push({ type: 'text', text: event.text });
      break;
    }
    case 'thinking':
      run.thinking += event.text;
      break;
    case 'tool':
      if (event.index === run.tool_history.length) run.parts.push({ type: 'tool', index: event.index });
      run.tool_history[event.index] = began(event.step);
      break;
    case 'activity':
      run.activity = event.label;
      run.activity_ms = event.ms;
      break;
    case 'approval':
      run.approval = event.approval;
      break;
    case 'question':
      run.question = event.question;
      break;
    case 'plan':
      run.plan = event.plan;
      break;
    case 'corrections':
      run.corrections = event.corrections;
      break;
    case 'part':
      run.parts.push(event.part);
      break;
    case 'usage':
      run.usage = event.usage;
      run.context_window = event.context_window;
      break;
    case 'log':
      run.log_id = event.log_id;
      break;
  }
}

/** What a finished step leaves behind that can be opened or taken back. */
type Outcome = { type: 'draft'; id: string } | { type: 'drawn'; name: string } | { type: 'curves'; id: string; title: string };

function outcomeOf(step: StreamToolEntry): Outcome | null {
  if (step.running || step.is_error) return null;
  if (step.name === 'kicad_place') return { type: 'draft', id: String(step.arguments.draft_id ?? '') };
  if (step.name === 'part_draw') return { type: 'drawn', name: String(step.arguments.name ?? '') };
  if (step.shows && 'simulation' in step.shows) return { type: 'curves', id: step.shows.simulation, title: step.shows.title };
  return null;
}

/** A piece of a reply as it is shown: steps in a row stand together, followed by what came of them. */
export type Piece =
  | { type: 'text' | 'user' | 'note'; text: string; added?: string[] }
  | { type: 'steps'; steps: StreamToolEntry[] }
  | Outcome;

export function piecesOf(parts: RunPart[], steps: StreamToolEntry[]): Piece[] {
  const pieces: Piece[] = [];
  let group: StreamToolEntry[] = [];
  const flush = () => {
    if (!group.length) return;
    pieces.push({ type: 'steps', steps: group });
    pieces.push(...group.map(outcomeOf).filter(outcome => outcome !== null));
    group = [];
  };
  for (const part of parts) {
    if (part.type === 'tool') {
      if (steps[part.index]) group.push(steps[part.index]);
    } else if (part.text.trim() || part.added?.length) {
      flush();
      pieces.push({ type: part.type, text: part.text, added: part.added });
    }
  }
  flush();
  // A simulation is often repeated until it is right.
  const last = new Map(pieces.flatMap(piece => (piece.type === 'curves' ? [[piece.title, piece] as const] : [])));
  return pieces.filter(piece => piece.type !== 'curves' || last.get(piece.title) === piece);
}

/** A saved reply in order; chats of earlier versions only know its text and its tools. */
export function savedPieces({ content, meta }: SessionMessage): Piece[] {
  const steps = meta?.tool_history ?? [];
  const text: RunPart[] = content ? [{ type: 'text', text: content }] : [];
  return piecesOf(meta?.parts ?? [...text, ...steps.map((_, index) => ({ type: 'tool' as const, index }))], steps);
}

/** What led to an answer, which is put away behind one line. */
export interface Work {
  /** Such as "Worked for 2 min 14 s, 15 steps, 2 did not work". */
  label: string;
  hidden: Set<Piece>;
}

/** Text before a step that is longer than this says more than what comes next. */
const REMARK = 300;
/** Fewer lines are shown as they are. */
const WORTH_IT = 3;

/** Find what of a finished reply can be put away: its steps, and what was said about the next one. */
export function workOf(pieces: Piece[], milliseconds?: number): Work | null {
  const answer = pieces.map(piece => piece.type).lastIndexOf('text');
  const hidden = pieces.filter((piece, index) => piece.type === 'steps' || piece.type === 'note'
    || (piece.type === 'text' && index !== answer && piece.text.trim().length <= REMARK && pieces[index + 1]?.type === 'steps'));
  const steps = hidden.flatMap(piece => (piece.type === 'steps' ? piece.steps : []));
  if (!steps.length || hidden.filter(piece => piece.type !== 'steps').length + steps.length < WORTH_IT) return null;
  const failed = steps.filter(step => step.is_error).length;
  const label = [
    milliseconds ? `Worked for ${lasting(milliseconds)}` : '', `${steps.length} ${steps.length === 1 ? 'step' : 'steps'}`,
    failed ? `${failed} did not work` : '',
  ].filter(Boolean).join(', ');
  return { label, hidden: new Set(hidden) };
}

/** Where a plan is: the step that is worked on, or how many are finished. */
export function planState({ steps }: Plan): string {
  const now = steps.findIndex(step => step.state === 'doing');
  if (now >= 0) return `Step ${now + 1} of ${steps.length}: ${steps[now].text}`;
  return `${steps.filter(step => step.state === 'done' || step.state === 'skipped').length} of ${steps.length} done`;
}
