/** Everything the dock shows: the chat, the running reply, and KiCad. */
import { useSyncExternalStore } from 'react';
import { backend, onEvent, watchKiCad } from '../shared/backend';
import { applyEvent } from '../shared/runs';
import type {
  ApprovalDecision, BackendEvent, KiCadDocument, KiCadSelection, ProviderInfo, RunState, SessionMessage,
} from '../types/backend';

function folderOf(path: string): string {
  const clean = path.replace(/\\/g, '/').replace(/\/+$/, '');
  return (clean.endsWith('.kicad_pro') ? clean.slice(0, clean.lastIndexOf('/')) : clean).toLowerCase();
}

/** The name of a file or folder, without KiCad's extension. */
export function nameOf(path: string): string {
  return path.split(/[\\/]/).filter(Boolean).pop()?.replace(/\.kicad_(pro|sch|pcb)$/, '') ?? path;
}

class DockStore {
  /** False until the backend was reached, and again when it is gone. */
  connected = false;
  history: SessionMessage[] = [];
  run: RunState | null = null;
  /** When the current activity began. */
  activitySince = 0;
  project: string | null = null;
  editsAllowed = false;
  documents: KiCadDocument[] = [];
  selection: KiCadSelection | null = null;
  /** The user does not want to send the current selection along. */
  selectionDropped = false;
  provider: ProviderInfo | null = null;
  model = '';
  problem = '';

  private version = 0;
  private listeners = new Set<() => void>();
  private announced = false;
  private loads = 0;

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getVersion = () => this.version;

  private changed() {
    if (this.announced) return;
    this.announced = true;
    queueMicrotask(() => {
      this.announced = false;
      this.version += 1;
      this.listeners.forEach(listener => listener());
    });
  }

  start() {
    watchKiCad();
    onEvent(event => { this.handle(event); this.changed(); });
  }

  get busy(): boolean {
    return Boolean(this.run && !this.run.done);
  }

  /** What to call the project. */
  get projectName(): string {
    if (!this.project) return '';
    const folder = folderOf(this.project);
    const open = this.documents.find(document => folderOf(document.project_dir) === folder);
    return open?.project_name || nameOf(this.project);
  }

  /** A design that is open in KiCad but belongs to another project. */
  get otherProject(): KiCadDocument | null {
    const current = this.project ? folderOf(this.project) : '';
    if (this.documents.some(document => folderOf(document.project_dir) === current)) return null;
    return this.documents[0] ?? null;
  }

  private handle(event: BackendEvent) {
    switch (event.type) {
      case 'disconnected':
        this.connected = false;
        break;
      case 'state':
        this.connected = true;
        this.project = event.project_path;
        this.editsAllowed = event.edits_allowed;
        this.setRun(event.run?.done ? null : event.run);
        void this.loadHistory();
        void this.loadModel();
        break;
      case 'project':
        this.project = event.path;
        this.setRun(null);
        void this.loadHistory();
        break;
      case 'session':
        this.setRun(null);
        void this.loadHistory();
        break;
      case 'edits_allowed':
        this.editsAllowed = event.allowed;
        break;
      case 'kicad':
        if (JSON.stringify(event.selection) !== JSON.stringify(this.selection)) this.selectionDropped = false;
        this.documents = event.documents;
        this.selection = event.selection;
        // The first design that is open is most likely the one to work on.
        if (!this.project && !this.busy && this.documents.length) void this.useProject(this.documents[0]);
        break;
      case 'run_started':
        this.setRun(event.run);
        if (event.run.replaces) void this.loadHistory();
        void this.loadModel();
        break;
      case 'run_finished':
        this.setRun(event.run);
        void this.loadHistory(event.run);
        break;
      default:
        if (!this.run) return;
        if (event.type === 'activity') this.activitySince = Date.now();
        applyEvent(this.run, event);
        this.run = { ...this.run, parts: [...this.run.parts], tool_history: [...this.run.tool_history] };
    }
  }

  private setRun(run: RunState | null) {
    this.run = run;
    this.activitySince = run ? Date.now() - run.activity_ms : 0;
  }

  /** Read the chat again; *finished* is part of it from then on. */
  private async loadHistory(finished?: RunState) {
    const load = ++this.loads;
    const result = await backend.get_active_session().catch(() => null);
    if (load !== this.loads || !result?.success) return;
    this.history = result.messages ?? [];
    this.editsAllowed = result.edits_allowed ?? false;
    if (finished && this.run?.stream_id === finished.stream_id) this.setRun(null);
    this.changed();
  }

  private async loadModel() {
    const result = await backend.get_providers().catch(() => null);
    if (!result?.success) return;
    this.provider = result.providers?.find(entry => entry.id === result.current_provider) ?? null;
    this.model = result.current_model ?? '';
    this.changed();
  }

  /** Show why an action failed.  Returns true when it worked. */
  private async attempt(action: Promise<{ success: boolean; error?: string }>): Promise<boolean> {
    let error = '';
    try {
      const result = await action;
      if (!result.success) error = result.error ?? 'It did not work.';
    } catch (reason) {
      error = reason instanceof Error ? reason.message : String(reason);
    }
    this.problem = error;
    this.changed();
    return !error;
  }

  clearProblem() {
    this.problem = '';
    this.changed();
  }

  /** Send a message.  While a reply runs, it is stopped and goes on from here. */
  send(text: string): Promise<boolean> {
    const selection = this.selectionDropped ? null : this.selection;
    return this.attempt(this.busy
      ? backend.steer_stream(text, null, selection)
      : backend.start_stream_message(text, null, false, null, selection));
  }

  stop() {
    return this.attempt(backend.cancel_stream(this.run?.stream_id));
  }

  answer(decision: ApprovalDecision) {
    const { run } = this;
    if (!run?.approval) return Promise.resolve(false);
    return this.attempt(backend.respond_to_approval(run.stream_id, run.approval.id, decision));
  }

  skip(draftId: string, skip: number[]) {
    const { run } = this;
    if (!run?.approval) return Promise.resolve(false);
    return this.attempt(backend.skip_changes(run.stream_id, run.approval.id, draftId, skip));
  }

  allowEdits(allowed: boolean) {
    return this.attempt(backend.set_edits_allowed(allowed));
  }

  useProject(document: KiCadDocument) {
    return this.attempt(backend.set_project_path(document.project_dir));
  }

  newChat() {
    return this.attempt(backend.new_chat_session());
  }

  undo(draftId: string) {
    return this.attempt(backend.undo_draft(draftId));
  }

  review() {
    return this.attempt(backend.open_review());
  }

  openMainWindow() {
    return this.attempt(backend.open_main_window());
  }

  dropSelection() {
    this.selectionDropped = true;
    this.changed();
  }
}

export const dock = new DockStore();

/** Render again whenever the store changes. */
export function useDock(): DockStore {
  useSyncExternalStore(dock.subscribe, dock.getVersion);
  return dock;
}
