/** The chat: what was said, the reply that is written right now, and what the user wants to send. */
import type {
  Added, ApprovalDecision, BackendEvent, KiCadSelection, MessageDraft, PictureComment, RunAnswer, RunState, SessionInfo, SessionMessage,
  WaitingMessage,
} from '../types/backend';
import { backend, onEvent, place } from './backend';
import { clickedName, knownNames, NO_NAMES, type KnownNames } from './names';
import { Observable } from './observable';
import { applyEvent } from './runs';
import { clock } from './times';

const EMPTY: MessageDraft = { text: '', images: [] };
/** Where the page keeps what is written in its message box. */
const WRITTEN = `kiassist-written-${place || 'main'}`;
/** Seconds after the end of a limit, as clocks differ a little. */
const A_MOMENT = 30;

export const isEmpty = (draft: MessageDraft) => !draft.text.trim() && !draft.images.length && !draft.added?.length;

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
  draft: MessageDraft = EMPTY;
  /** Messages that are sent later. */
  waiting: WaitingMessage[] = [];
  sessions: SessionInfo[] = [];
  sessionId: string | null = null;
  names: KnownNames = NO_NAMES;

  /** The user reads something further up, or opened it.  The chat does not move to its end then, and nothing in it gets shorter. */
  reading = false;
  /** The reply that shows all its steps because of that. */
  unfolded: string | null = null;

  private loads = 0;
  private namesFrom = 0;

  start() {
    this.draft = { text: localStorage.getItem(WRITTEN) ?? '', images: [] };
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
        this.waiting = event.waiting;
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
      case 'waiting':
        this.waiting = event.waiting;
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
        if (this.reading) this.unfolded = event.run.assistant_message_id;
        void this.loadHistory(event.run);
        void this.loadNames();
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
    this.reading = false;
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
  async attempt(action: Promise<{ success: boolean; error?: string }>): Promise<boolean> {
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

  /** Read the names again if that is long ago: the user may have changed the design in KiCad. */
  refreshNames() {
    if (Date.now() - this.namesFrom > 10_000) void this.loadNames();
  }

  /** Read which parts and nets there are, to make them clickable and to pick from. */
  private async loadNames() {
    this.namesFrom = Date.now();
    const found = await backend.get_design_names().catch(() => null);
    if (!found?.success) return;
    this.names = knownNames(found);
    this.changed();
  }

  // -------------------------------------------------------------- sending

  setDraft(draft: MessageDraft) {
    this.draft = draft;
    // Text to change an earlier message with means nothing without that message.
    if (draft.text && !draft.replaces) localStorage.setItem(WRITTEN, draft.text);
    else localStorage.removeItem(WRITTEN);
    this.changed();
  }

  /** Put a message that was not sent in front of what is in the message box. */
  private giveBack(message: MessageDraft) {
    const both = [message, this.draft];
    this.setDraft({
      text: both.map(draft => draft.text).filter(Boolean).join('\n\n'), images: both.flatMap(draft => draft.images),
      added: both.flatMap(draft => draft.added ?? []),
      replaces: message.replaces ?? this.draft.replaces,
    });
  }

  private get sentSelection() {
    return this.selectionDropped ? null : this.selection;
  }

  /** Send what the message box holds.  While a reply runs, the assistant gets it with its next step. */
  async send(): Promise<boolean> {
    const { sentSelection: selection } = this;
    const draft = { ...this.draft, text: this.draft.text.trim() };
    this.setDraft(EMPTY);
    let sent = false;
    if (this.busy && !draft.replaces) {
      const result = await backend.correct_stream(draft.text, selection, draft.images, draft.added).catch(() => null);
      if (result?.success) return true;
      if (result && result.code !== 'finished') sent = await this.attempt(Promise.resolve(result));
      else sent = await this.begin(draft, selection);
    } else {
      sent = await this.begin(draft, selection);
    }
    if (!sent) this.giveBack(draft);
    return sent;
  }

  /** Stop the running reply, and go on with what the message box holds. */
  async redirect(): Promise<boolean> {
    const { draft, sentSelection: selection } = this;
    this.setDraft(EMPTY);
    const sent = await this.attempt(backend.steer_stream(draft.text, null, selection, draft.added));
    if (!sent) this.giveBack(draft);
    return sent;
  }

  private begin(draft: MessageDraft, selection: KiCadSelection | null) {
    return this.attempt(backend.start_stream_message(
      draft.text, null, this.raw, draft.replaces ?? null, selection, draft.images, draft.shown ?? '', draft.added,
    ));
  }

  /** Keep the message until the reply is finished. */
  async sendLater(): Promise<boolean> {
    const { draft, sentSelection: selection } = this;
    this.setDraft(EMPTY);
    const kept = await this.later({ ...draft, selection });
    if (!kept) this.giveBack(draft);
    return kept;
  }

  /** Give a message to the backend.  If it cannot be sent, it waits there and says why. */
  private later(draft: MessageDraft, at: number | null = null) {
    return this.attempt(backend.send_later(draft, at).then(() => ({ success: true })));
  }

  dropWaiting(message: WaitingMessage) {
    return this.attempt(backend.drop_waiting(message.id));
  }

  sendWaiting(message: WaitingMessage) {
    return this.attempt(backend.send_waiting(message.id).then(({ success, code, error }) => ({ success: success || !code, error })));
  }

  /** Take a message that waits back into the message box. */
  async editWaiting(message: WaitingMessage) {
    if (await this.dropWaiting(message)) this.giveBack(message);
  }

  /** When a message is sent that waits, and where. */
  sentWhen(message: WaitingMessage): string {
    const here = message.apart || !message.session_id || message.session_id === this.sessionId;
    const when = message.at ? `At ${clock(message.at)}` : this.busy && here ? 'After this reply' : 'Waits';
    return when + (message.apart ? ', in a chat of its own' : here ? '' : ', in another chat');
  }

  /** What other pages asked for, and is not started yet. */
  get asked(): number {
    return this.waiting.filter(message => message.apart && !message.problem).length;
  }

  withdraw(correctionId: string) {
    return this.attempt(backend.withdraw_correction(correctionId).then(result => ({
      ...result, error: 'The assistant has this message already.',
    })));
  }

  /**
   * Ask for something from another place, such as the check of the design.  It gets a chat of its own, once the running
   * reply is finished.  The chat shows *shown* in place of a long *text*.
   */
  ask(text: string, shown = ''): Promise<boolean> {
    return this.later({ text, shown, images: [], apart: true });
  }

  /** It was asked for, and waits for the end of the running reply. */
  waits(text: string): boolean {
    return this.waiting.some(message => message.text === text && !message.problem);
  }

  /** Write an earlier message again; what came after it is replaced. */
  edit(message: SessionMessage) {
    this.setDraft({
      text: message.meta?.asked ?? message.content, images: message.images ?? [], added: message.meta?.added, replaces: message.id,
    });
  }

  /** Put a file or findings into the message box.  Findings that are there already stay, and are one with the new ones. */
  add(what: Added, merge?: (known: Added) => Added) {
    const { draft } = this;
    const known = merge && draft.added?.find(({ kind }) => kind === what.kind);
    this.setDraft({ ...draft, added: known ? draft.added!.map(one => (one === known ? merge(known) : one)) : [...draft.added ?? [], what] });
  }

  /** What *reply* answers, to be asked again in its place. */
  private askedFor(reply: SessionMessage): MessageDraft | null {
    const earlier = this.history.slice(0, this.history.indexOf(reply)).reverse();
    const asked = earlier.find(message => message.role === 'user' && !message.ui_only);
    if (!asked) return null;
    const { content, images = [], id: replaces, meta } = asked;
    const draft = { text: content, images, added: meta?.added, replaces };
    return meta?.asked ? { ...draft, text: meta.asked, shown: content } : draft;
  }

  /** Ask again for *reply*, which is replaced. */
  again(reply: SessionMessage) {
    const asked = this.askedFor(reply);
    return asked ? this.begin(asked, null) : Promise.resolve(false);
  }

  /** What to do about *reply*, which a limit stopped: go on, by itself once the limit is over. */
  goOnLabel({ meta }: SessionMessage): string {
    if (!meta?.resets_at || this.waiting.some(message => message.at && message.session_id === this.sessionId)) return '';
    return meta.resets_at * 1000 > Date.now() ? `Go on at ${clock(meta.resets_at)}` : 'Go on';
  }

  goOn(reply: SessionMessage) {
    const at = (reply.meta.resets_at ?? 0) + A_MOMENT;
    // It only counts for the chat if something was done or said.
    const draft = (reply.ui_only && this.askedFor(reply)) || { text: 'Go on where you stopped.', images: [] };
    return this.later(draft, at * 1000 > Date.now() ? at : null);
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

  /** Draft the change that waits for an answer again, without some of its parts. */
  skip(draftId: string, skip: number[]) {
    const { run } = this;
    if (!run?.approval) return Promise.resolve(false);
    return this.attempt(backend.skip_changes(run.stream_id, run.approval.id, draftId, skip));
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

  /** Follow clicks on parts and nets that are named in a text.  What a click opens stays where it is, so this has to know first. */
  clicked = (event: { target: EventTarget | null }) => {
    if ((event.target as Element).closest('details:not([open]) > summary, .work[aria-expanded="false"]')) this.reading = true;
    const name = clickedName(event.target);
    if (name) void this.showInKiCad(name.references, name.nets);
  };
}
