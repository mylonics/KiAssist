/** The chat: what was said, the reply that is written right now, and what the user wants to send. */
import type {
  ApprovalDecision, BackendEvent, KiCadSelection, PictureComment, RunAnswer, RunState, SessionInfo, SessionMessage,
} from '../types/backend';
import { backend, onEvent } from './backend';
import { clickedName, knownNames, NO_NAMES, type KnownNames } from './names';
import { Observable } from './observable';
import { applyEvent } from './runs';

/** A message that is written but not sent. */
export interface Draft {
  text: string;
  images: string[];
  /** The earlier message that this one takes the place of. */
  replaces?: string;
}

const EMPTY: Draft = { text: '', images: [] };

export const isEmpty = (draft: Draft) => !draft.text.trim() && !draft.images.length;

export class ChatWork extends Observable {
  /** False until the backend was reached, and again when it is gone. */
  connected = false;
  history: SessionMessage[] = [];
  run: RunState | null = null;
  /** When the current activity began. */
  activitySince = 0;
  project: string | null = null;
  editsAllowed = false;
  selection: KiCadSelection | null = null;
  /** The user does not want to send the current selection along. */
  selectionDropped = false;
  /** Sends messages alone: without instructions, earlier messages and tools. */
  raw = false;
  problem = '';
  /** What the message box holds. */
  draft: Draft = EMPTY;
  /** Messages to send one by one once the reply is finished. */
  queue: Draft[] = [];
  sessions: SessionInfo[] = [];
  sessionId: string | null = null;
  names: KnownNames = NO_NAMES;

  /** What was added to the running reply from this window, by id. */
  private corrections = new Map<string, Draft>();
  private loads = 0;

  start() {
    onEvent(event => { this.handle(event); this.changed(); });
  }

  get busy(): boolean {
    return Boolean(this.run && !this.run.done);
  }

  /** What was said before the running reply.  The saved chat already has its question. */
  get before(): SessionMessage[] {
    const { run } = this;
    return run ? this.history.filter(message => message.id !== run.user_message_id && message.id !== run.assistant_message_id) : this.history;
  }

  /** The assistant does something besides its steps and its text. */
  get thinking(): boolean {
    const { run } = this;
    return Boolean(run && !run.done && !run.approval && !run.question && !run.tool_history.some(step => step.running));
  }

  protected handle(event: BackendEvent) {
    switch (event.type) {
      case 'disconnected':
        this.connected = false;
        break;
      case 'state':
        this.connected = true;
        this.project = event.project_path;
        this.sessionId = event.session_id;
        this.editsAllowed = event.edits_allowed;
        this.setRun(event.run?.done ? null : event.run);
        void this.loadNames();
        void this.loadHistory();
        break;
      case 'project':
        this.project = event.path;
        this.names = NO_NAMES;
        void this.loadNames();
        this.leaveChat();
        break;
      case 'session':
        this.sessionId = event.session_id;
        this.leaveChat();
        break;
      case 'edits_allowed':
        this.editsAllowed = event.allowed;
        break;
      case 'kicad':
        if (JSON.stringify(event.selection) === JSON.stringify(this.selection)) break;
        this.selectionDropped = false;
        this.selection = event.selection;
        break;
      case 'run_started':
        this.setRun(event.run);
        if (event.run.replaces) void this.loadHistory();
        break;
      case 'run_finished':
        this.setRun(event.run);
        void this.loadHistory(event.run);
        void this.loadNames();
        this.goOn(event.run);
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

  /** Another chat is shown from now on. */
  private leaveChat() {
    this.giveBack(this.queue);
    this.queue = [];
    this.setRun(null);
    void this.loadHistory();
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

  /** Show why an action failed.  Returns true when it worked. */
  protected async attempt(action: Promise<{ success: boolean; error?: string }>): Promise<boolean> {
    let error = '';
    try {
      const result = await action;
      if (!result.success) error = result.error || 'It did not work.';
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

  // -------------------------------------------------------------- sending

  setDraft(draft: Draft) {
    this.draft = draft;
    this.changed();
  }

  /** Put messages that were not sent in front of what is in the message box. */
  private giveBack(drafts: Draft[]) {
    if (!drafts.length) return;
    const all = [...drafts, this.draft];
    this.setDraft({
      text: all.map(draft => draft.text).filter(Boolean).join('\n\n'), images: all.flatMap(draft => draft.images),
      replaces: all.find(draft => draft.replaces)?.replaces,
    });
  }

  /** A reply is finished: send what waited for it, and give back what the assistant did not get any more. */
  private goOn(run: RunState) {
    const left = run.corrections.map(correction => this.corrections.get(correction.id)).filter(draft => draft !== undefined);
    this.corrections.clear();
    const stopped = run.cancelled || run.error;
    this.giveBack(stopped ? [...left, ...this.queue] : left);
    if (stopped) this.queue = [];
    else void this.sendNext();
  }

  private get sentSelection() {
    return this.selectionDropped ? null : this.selection;
  }

  /** Send what the message box holds.  While a reply runs, the assistant gets it with its next step. */
  async send(): Promise<boolean> {
    const { draft, sentSelection: selection } = this;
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
    if (!sent) this.giveBack([draft]);
    return sent;
  }

  /** Stop the running reply, and go on with what the message box holds. */
  async redirect(): Promise<boolean> {
    const { draft, sentSelection: selection } = this;
    this.setDraft(EMPTY);
    const sent = await this.attempt(backend.steer_stream(draft.text, null, selection));
    if (!sent) this.giveBack([draft]);
    return sent;
  }

  private begin(draft: Draft, selection: KiCadSelection | null) {
    return this.attempt(backend.start_stream_message(draft.text, null, this.raw, draft.replaces ?? null, selection, draft.images));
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
    if (!next) return;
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

  /** Ask for something from another place, such as the check of the design. */
  ask(text: string): Promise<boolean> {
    if (this.busy) return this.attempt(backend.correct_stream(text, null, []));
    return this.begin({ text, images: [] }, null);
  }

  /** Write an earlier message again; what came after it is replaced. */
  edit(message: SessionMessage) {
    this.setDraft({ text: message.content, images: message.images ?? [], replaces: message.id });
  }

  /** Ask again for *reply*, which is replaced. */
  again(reply: SessionMessage) {
    const earlier = this.history.slice(0, this.history.indexOf(reply)).reverse();
    const asked = earlier.find(message => message.role === 'user' && !message.ui_only);
    if (!asked) return Promise.resolve(false);
    return this.begin({ text: asked.content, images: asked.images ?? [], replaces: asked.id }, null);
  }

  stop() {
    return this.attempt(backend.cancel_stream(this.run?.stream_id));
  }

  dropSelection() {
    this.selectionDropped = true;
    this.changed();
  }

  // ------------------------------------------------------------ answering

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

  allowEdits(allowed: boolean) {
    return this.attempt(backend.set_edits_allowed(allowed));
  }

  undo(draftId: string) {
    return this.attempt(backend.undo_draft(draftId));
  }

  review() {
    return this.attempt(backend.open_review());
  }

  // ---------------------------------------------------------------- chats

  async loadSessions() {
    const result = await backend.get_sessions().catch(() => null);
    this.sessions = result?.sessions ?? [];
    this.changed();
  }

  openChat(sessionId: string) {
    return this.attempt(backend.resume_session(sessionId));
  }

  newChat() {
    return this.attempt(backend.new_chat_session());
  }

  // ---------------------------------------------------------------- KiCad

  showInKiCad(references: string[], nets: string[] = [], ids: string[] = [], board: boolean | null = null) {
    return this.attempt(backend.show_in_kicad(references, nets, ids, board));
  }

  /** Follow clicks on parts and nets that are named in a text. */
  followName = (event: { target: EventTarget | null }) => {
    const name = clickedName(event.target);
    if (name) void this.showInKiCad(name.references, name.nets);
  };
}
