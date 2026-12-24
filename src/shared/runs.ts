/** Keeps a copy of a run up to date with the backend's events. */
import type { BackendEvent, RunState } from '../types/backend';

/** When the current activity began, by this computer's clock. */
export function activityStart(run: RunState): number {
  return Date.now() - run.activity_ms;
}

/** Apply *event* to *run*; events of other runs change nothing. */
export function applyEvent(run: RunState, event: BackendEvent): void {
  if (!('stream_id' in event) || event.stream_id !== run.stream_id) return;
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
      run.tool_history[event.index] = event.step;
      break;
    case 'activity':
      run.activity = event.label;
      run.activity_ms = 0;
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
