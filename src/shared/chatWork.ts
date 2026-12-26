/** The chat: what was said, the reply that is written right now, and what the user wants to send. */
import type {
  Added, ApprovalDecision, BackendEvent, KiCadSelection, MessageDraft, PictureComment, OpenRuns, RunAnswer, RunState, SessionInfo, SessionMessage,
  WaitingMessage,
} from '../types/backend';
import { backend, onEvent, place } from './backend';
import { clickedName, knownNames, NO_NAMES, type KnownNames } from './names';
import { Observable } from './observable';
import { applyEvent, timed } from './runs';
import { ago, clock } from './times';

const EMPTY: MessageDraft = { text: '', images: [] };
/** Where the page keeps what is written in its message box. */
const WRITTEN = `kiassist-written-${place || 'main'}`;
/** Seconds after the end of a limit, as clocks differ a little. */
const A_MOMENT = 30;

/** Within a sentence, "Yesterday" is "yesterday", but "Monday" stays. */
const lower = (when: string) => when.replace(/^(Just|Yesterday)/, word => word.toLowerCase());

export const isEmpty = (draft: MessageDraft) => !draft.text.trim() && !draft.images.length && !draft.added?.length;

export class ChatWork extends Observable {
  /** False until the backend was reached, and again when it is gone. */
  connected = false;
  history: SessionMessage[] = [];
  run: RunState | null = null;
  /** When the current activity began. */
  activitySince = 0;
  /** The running reply of another chat. */
  elsewhere: RunState | null = null;
  /** The question that was asked beside the reply, with its answer. */
  side: RunState | null = null;
  sideSince = 0;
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
  /** The chats with the words that the user looks for, or null while they look for nothing. */
  found: SessionInfo[] | null = null;
  sessionId: string | null = null;
  /** Chats whose reply ended while another chat was open, and how. */
  unseen: Record<string, 'Answered' | 'Failed'> = {};
  names: KnownNames = NO_NAMES;

  /** The user reads something further up, or opened it.  The chat does not move to its end then, and nothing in it gets shorter. */
  reading = false;
  /** The reply that shows all its steps because of that. */
  unfolded: string | null = null;

  private loads = 0;
  private words = '';
  /** Somebody looks at the list of chats. */
  private listed = false;
  private namesFrom = 0;

  start() {
    this.draft = { text: localStorage.getItem(WRITTEN) ?? '', images: [] };
    onEvent(event => { this.handle(event); this.changed(); });
  }

  get busy(): boolean {
    return Boolean(this.run && !this.run.done);
  }

  /** A reply is running, here or in another chat.  There is only one at a time. */
  get occupied(): boolean {
    return this.busy || Boolean(this.elsewhere);
  }

  /** Where the saved chat has the question of the running reply. */
  private get asking(): number {
    const { run } = this;
    return run ? this.history.findIndex(message => message.id === run.user_message_id) : -1;
  }

  /** What was said before the running reply. */
  get before(): SessionMessage[] {
    return this.asking < 0 ? this.history : this.history.slice(0, this.asking);
  }

  /** What was asked beside the running reply so far. */
  get beside(): SessionMessage[] {
    return this.asking < 0 ? [] : this.history.slice(this.asking + 1).filter(message => message.meta?.beside);
  }

  /** What the open chat is called. */
  get title(): string {
    const first = this.history.find(message => message.role === 'user' && !message.ui_only);
    const session = this.sessions.find(({ session_id: id }) => id === this.sessionId);
    // Without a name, the list has the start of the first message only.
    return ((session?.named && session.title) || first?.content || session?.title || this.run?.user_text || '').trim();
  }

  nameOf(sessionId: string | null): string {
    return this.sessions.find(session => session.session_id === sessionId)?.title ?? '';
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
        this.setRuns(event);
        void this.loadNames();
        void this.loadHistory();
        this.reloadChats();
        break;
      case 'project':
        this.project = event.path;
        this.names = NO_NAMES;
        this.unseen = {};
        void this.loadNames();
        this.leaveChat({ run: null, elsewhere: null, side: null });
        this.reloadChats();
        break;
      case 'chats':
        this.reloadChats();
        break;
      case 'session':
        this.sessionId = event.session_id;
        if (event.session_id) delete this.unseen[event.session_id];
        this.leaveChat(event);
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
        this.sessionId ??= event.run.session_id;
        if (event.run.session_id !== this.sessionId) {
          if (!event.run.side) this.elsewhere = event.run;
        } else if (event.run.side) {
          this.setSide(event.run);
        } else {
          this.setRun(event.run);
          if (this.side?.done) this.setSide(null);
          if (event.run.replaces) void this.loadHistory();
        }
        if (!event.run.side) this.reloadChats();
        break;
      case 'run_finished':
        if (event.run.side) {
          if (event.run.session_id !== this.sessionId) break;
          this.setSide(event.run);
          void this.loadHistory();
          break;
        }
        this.reloadChats();
        if (event.run.session_id !== this.sessionId) {
          this.elsewhere = null;
          if (!event.run.cancelled) this.unseen = { ...this.unseen, [event.run.session_id]: event.run.error ? 'Failed' : 'Answered' };
          void this.loadNames();
          break;
        }
        this.setRun(event.run);
        if (this.reading) this.unfolded = event.run.assistant_message_id;
        void this.loadHistory(event.run);
        void this.loadNames();
        break;
      default:
        for (const which of ['run', 'elsewhere', 'side'] as const) {
          const run = this[which];
          if (!run || !('stream_id' in event) || event.stream_id !== run.stream_id) continue;
          if (event.type === 'activity') this[which === 'side' ? 'sideSince' : 'activitySince'] = Date.now() - event.ms;
          applyEvent(run, event);
          this[which] = { ...run, parts: [...run.parts], tool_history: [...run.tool_history] };
        }
    }
  }

  private setRuns({ run, elsewhere, side }: OpenRuns) {
    this.setRun(run?.done ? null : run);
    this.elsewhere = elsewhere;
    this.setSide(side);
  }

  private setSide(side: RunState | null) {
    this.side = side && timed(side);
    this.sideSince = side ? Date.now() - side.activity_ms : 0;
  }

  private setRun(run: RunState | null) {
    this.run = run && timed(run);
    this.activitySince = run ? Date.now() - run.activity_ms : 0;
  }

  /** Another chat is shown from now on. */
  private leaveChat(runs: OpenRuns) {
    this.reading = false;
    this.setRuns(runs);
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
    // It gets its turn after the reply in the other chat.
    if (this.elsewhere) return this.later({ ...draft, selection });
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

  /** Ask beside the running reply, which goes on.  Returns the id of the answer, or nothing if there is none. */
  async askBeside(): Promise<string> {
    const { draft, sentSelection: selection } = this;
    this.setDraft(EMPTY);
    const result = await backend.ask_side(draft.text.trim(), selection, draft.images, draft.added)
      .catch((reason: Error) => ({ success: false, error: reason.message, code: undefined, stream_id: '' }));
    // The reply has just ended, so nothing is in the way.
    const sent = await (result.code === 'finished' ? this.begin(draft, selection) : this.attempt(Promise.resolve(result)));
    if (!sent) this.giveBack(draft);
    return result.stream_id ?? '';
  }

  stopSide() {
    return this.attempt(backend.stop_side());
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
    const when = message.at ? `At ${clock(message.at)}` : !this.occupied || !here ? 'Waits' : this.busy ? 'After this reply' : 'After the other reply';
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

  /** Read the list of chats, and keep it up to date from then on. */
  async loadSessions() {
    this.listed = true;
    const { project } = this;
    const result = await backend.get_sessions().catch(() => null);
    if (project !== this.project) return;
    this.sessions = result?.sessions ?? [];
    this.changed();
  }

  private reloadChats() {
    if (!this.listed) return;
    void this.loadSessions();
    if (this.words) void this.search(this.words);
  }

  /** Show only the chats in which *words* are. */
  async search(words: string) {
    this.words = words.trim();
    const found = this.words ? (await backend.get_sessions(null, this.words).catch(() => null))?.sessions ?? [] : null;
    if (this.words !== words.trim()) return; // the user typed on
    this.found = found;
    this.changed();
  }

  /** What to say about a chat in the list, and how much that matters. */
  stateOf({ session_id: id, ended, last_at: last }: SessionInfo, now: number): { text: string; kind: 'waits' | 'busy' | 'new' | 'failed' | '' } {
    const run = [this.run, this.elsewhere].find(one => one && !one.done && one.session_id === id);
    if (run) return run.approval || run.question ? { text: 'Waits for you', kind: 'waits' } : { text: 'Working', kind: 'busy' };
    const unseen = this.unseen[id];
    if (unseen) return { text: `${unseen}, ${lower(ago(last, now))}`, kind: unseen === 'Failed' ? 'failed' : 'new' };
    const how = { failed: 'Failed', stopped: 'Stopped', '': '' }[ended];
    return { text: how ? `${how}, ${lower(ago(last, now))}` : ago(last, now), kind: '' };
  }

  renameChat(sessionId: string, title: string) {
    return this.attempt(backend.rename_chat(sessionId, title));
  }

  deleteChat(sessionId: string) {
    return this.attempt(backend.delete_chat(sessionId));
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
