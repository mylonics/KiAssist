/** Everything the dock shows: the chat, the running reply, and KiCad. */
import { useSyncExternalStore } from 'react';
import { backend, onEvent, place, watchKiCad } from '../shared/backend';
import { clickedName, knownNames, NO_NAMES, type KnownNames } from '../shared/names';
import { applyEvent } from '../shared/runs';
import type {
  ApprovalDecision, BackendEvent, DesignReview, KiCadDocument, KiCadSelection, PictureComment, ProviderInfo, RunAnswer,
  RunState, SessionInfo, SessionMessage,
} from '../types/backend';

/** A message that is written but not sent. */
export interface Draft {
  text: string;
  images: string[];
  /** The earlier message that this one takes the place of. */
  replaces?: string;
}

export const EMPTY: Draft = { text: '', images: [] };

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
  /** What the message box holds. */
  draft: Draft = EMPTY;
  /** Messages to send one by one once the reply is finished. */
  queue: Draft[] = [];
  view: 'chat' | 'check' | 'chats' = 'chat';
  sessions: SessionInfo[] = [];
  sessionId: string | null = null;
  /** The last check of the design. */
  check: DesignReview | null = null;
  /** The design changed after the check. */
  checkOutdated = false;
  names: KnownNames = NO_NAMES;

  /** What was added to the running reply from this window, by id. */
  private corrections = new Map<string, Draft>();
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
        this.sessionId = event.session_id;
        this.editsAllowed = event.edits_allowed;
        this.check = event.review;
        this.setRun(event.run?.done ? null : event.run);
        void this.loadNames();
        void this.loadHistory();
        void this.loadModel();
        break;
      case 'project':
        this.project = event.path;
        this.queue = [];
        this.names = NO_NAMES;
        void this.loadNames();
        this.setRun(null);
        void this.loadHistory();
        break;
      case 'providers':
        void this.loadModel();
        break;
      case 'session':
        this.sessionId = event.session_id;
        this.queue = [];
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
        this.keepCorrections(event.run);
        void this.loadHistory(event.run);
        void this.loadNames();
        void this.lookAtCheck();
        if (event.run.cancelled || event.run.error) this.queue = [];
        else void this.sendNext();
        break;
      case 'review':
        this.check = event.review;
        this.checkOutdated = false;
        break;
      case 'draft':
        void this.lookAtCheck();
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
    this.sessionId = result.session_id ?? null;
    this.editsAllowed = result.edits_allowed ?? false;
    if (finished && this.run?.stream_id === finished.stream_id) this.setRun(null);
    this.changed();
  }

  /** Look again if Claude Code or Codex can be used.  The event `providers` tells what changed. */
  checkProvider() {
    if (this.provider) void backend.fetch_provider_models(this.provider.id).catch(() => null);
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

  /** Read which parts and nets there are, to make them clickable. */
  private async loadNames() {
    const found = await backend.get_design_names().catch(() => null);
    if (!found?.success) return;
    this.names = knownNames(found);
    this.changed();
  }

  private async lookAtCheck() {
    if (!this.check?.finished) return;
    const result = await backend.get_review().catch(() => null);
    if (!result?.success) return;
    this.checkOutdated = result.outdated;
    this.changed();
  }

  setDraft(draft: Draft) {
    this.draft = draft;
    this.changed();
  }

  /** What the assistant did not get any more goes back into the message box. */
  private keepCorrections(run: RunState) {
    const left = run.corrections.map(correction => this.corrections.get(correction.id)).filter(draft => draft !== undefined);
    this.corrections.clear();
    if (!left.length) return;
    const all = [...left, this.draft];
    this.draft = {
      ...this.draft, text: all.map(draft => draft.text).filter(Boolean).join('\n\n'), images: all.flatMap(draft => draft.images),
    };
  }

  /** Send what the message box holds.  While a reply runs, the assistant gets it with its next step. */
  async send(): Promise<boolean> {
    const { draft } = this;
    const selection = this.selectionDropped ? null : this.selection;
    this.setDraft(EMPTY);
    let sent = false;
    if (this.busy && !draft.replaces) {
      const result = await backend.correct_stream(draft.text, selection, draft.images).catch(() => null);
      if (result?.success) {
        this.corrections.set(result.correction_id ?? '', draft);
        return true;
      }
      if (result && result.code !== 'finished') sent = await this.attempt(Promise.resolve(result));
      else sent = await this.begin(draft, selection);
    } else {
      sent = await this.begin(draft, selection);
    }
    if (!sent && this.draft === EMPTY) this.setDraft(draft);
    return sent;
  }

  private begin(draft: Draft, selection: KiCadSelection | null) {
    return this.attempt(backend.start_stream_message(draft.text, null, false, draft.replaces ?? null, selection, draft.images));
  }

  /** Keep the message until the reply is finished. */
  sendLater() {
    this.queue = [...this.queue, this.draft];
    this.setDraft(EMPTY);
  }

  dropQueued(draft: Draft) {
    this.queue = this.queue.filter(entry => entry !== draft);
    this.changed();
  }

  private async sendNext() {
    const [next, ...rest] = this.queue;
    if (!next || place === 'review') return;
    this.queue = rest;
    if (!await this.begin(next, null)) {
      this.queue = [next, ...rest];
      this.changed();
    }
  }

  withdraw(correctionId: string) {
    return this.attempt(backend.withdraw_correction(correctionId).then(result => ({
      ...result, error: 'The assistant has this message already.',
    })));
  }

  /** Ask for something from another view, in the chat. */
  async ask(text: string): Promise<boolean> {
    this.show('chat');
    if (this.busy) return this.attempt(backend.correct_stream(text, null, []));
    return this.begin({ text, images: [] }, null);
  }

  /** Write an earlier message again; what came after it is replaced. */
  edit(message: SessionMessage) {
    this.setDraft({ text: message.content, images: message.images ?? [], replaces: message.id });
  }

  stop() {
    return this.attempt(backend.cancel_stream(this.run?.stream_id));
  }

  answer(decision: ApprovalDecision, reason = '', comments: PictureComment[] = []) {
    const { run } = this;
    if (!run?.approval) return Promise.resolve(false);
    return this.attempt(backend.respond_to_approval(run.stream_id, run.approval.id, decision, reason, comments));
  }

  answerQuestion(answer: RunAnswer) {
    const { run } = this;
    if (!run?.question) return Promise.resolve(false);
    return this.attempt(backend.answer_question(run.stream_id, run.question.id, answer));
  }

  show(view: DockStore['view']) {
    this.view = view;
    if (view === 'chats') void this.loadSessions();
    if (view === 'check') void this.lookAtCheck();
    this.changed();
  }

  private async loadSessions() {
    const result = await backend.get_sessions().catch(() => null);
    this.sessions = result?.sessions ?? [];
    this.changed();
  }

  async openChat(sessionId: string) {
    if (await this.attempt(backend.resume_session(sessionId))) this.show('chat');
  }

  startCheck(withModel: boolean) {
    return this.attempt(backend.start_review(withModel));
  }

  stopCheck() {
    return this.attempt(backend.cancel_review());
  }

  dismiss(findingId: string, reason: string) {
    return this.attempt(backend.dismiss_finding(findingId, reason));
  }

  restore(findingId: string) {
    return this.attempt(backend.restore_finding(findingId));
  }

  showInKiCad(references: string[], nets: string[] = [], ids: string[] = [], board: boolean | null = null) {
    return this.attempt(backend.show_in_kicad(references, nets, ids, board));
  }

  /** Follow clicks on parts and nets that are named in a text. */
  followName = (event: { target: EventTarget | null }) => {
    const name = clickedName(event.target);
    if (name) void this.showInKiCad(name.references, name.nets);
  };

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
    this.show('chat');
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
