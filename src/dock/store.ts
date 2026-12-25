/** Everything the dock shows: the chat, the check of the design, and KiCad. */
import { backend, place, startView, watchKiCad } from '../shared/backend';
import { ChatWork } from '../shared/chatWork';
import type { BackendEvent, DesignReview, DockView, KiCadDocument, ProviderInfo } from '../types/backend';
import { useObservable } from './observable';

function folderOf(path: string): string {
  const clean = path.replace(/\\/g, '/').replace(/\/+$/, '');
  return (clean.endsWith('.kicad_pro') ? clean.slice(0, clean.lastIndexOf('/')) : clean).toLowerCase();
}

/** The name of a file or folder, without KiCad's extension. */
export function nameOf(path: string): string {
  return path.split(/[\\/]/).filter(Boolean).pop()?.replace(/\.kicad_(pro|sch|pcb)$/, '') ?? path;
}

class DockStore extends ChatWork {
  documents: KiCadDocument[] = [];
  provider: ProviderInfo | null = null;
  model = '';
  view: DockView | 'chats' = startView || 'chat';
  /** The last check of the design. */
  check: DesignReview | null = null;
  /** The design changed after the check. */
  checkOutdated = false;

  start() {
    watchKiCad();
    super.start();
  }

  /** What to call the project. */
  get projectName(): string {
    if (!this.project) return '';
    const folder = folderOf(this.project);
    const open = this.documents.find(document => folderOf(document.project_dir) === folder);
    return open?.project_name || nameOf(this.project);
  }

  /** KiCad's PCB Editor is open, or the user is on the page about the board already. */
  get hasBoardPage(): boolean {
    return this.view === 'board' || (place !== 'panel' && this.documents.some(document => document.kind === 'board'));
  }

  /** A design that is open in KiCad but belongs to another project. */
  get otherProject(): KiCadDocument | null {
    const current = this.project ? folderOf(this.project) : '';
    if (this.documents.some(document => folderOf(document.project_dir) === current)) return null;
    return this.documents[0] ?? null;
  }

  protected handle(event: BackendEvent) {
    super.handle(event);
    switch (event.type) {
      case 'state':
        this.check = event.review;
        void this.loadModel();
        break;
      case 'providers':
      case 'run_started':
        void this.loadModel();
        break;
      case 'kicad':
        this.documents = event.documents;
        // The first design that is open is most likely the one to work on.
        if (!this.project && !this.busy && this.documents.length) void this.useProject(this.documents[0]);
        break;
      case 'dock_view': // the button in the PCB Editor was pressed again
        if (place === 'window') this.show(event.view);
        break;
      case 'review':
        this.check = event.review;
        this.checkOutdated = false;
        break;
      case 'run_finished':
      case 'draft':
        void this.lookAtCheck();
        break;
    }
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

  private async lookAtCheck() {
    if (!this.check?.finished) return;
    const result = await backend.get_review().catch(() => null);
    if (!result?.success) return;
    this.checkOutdated = result.outdated;
    this.changed();
  }

  show(view: DockStore['view']) {
    this.view = view;
    if (view === 'chats') void this.loadSessions();
    if (view === 'check') void this.lookAtCheck();
    this.changed();
  }

  ask(text: string, shown = '') {
    // While a reply runs it only waits, so the user can go on where they are.
    if (!this.busy) this.show('chat');
    return super.ask(text, shown);
  }

  async openChat(sessionId: string) {
    const opened = await super.openChat(sessionId);
    if (opened) this.show('chat');
    return opened;
  }

  newChat() {
    this.show('chat');
    return super.newChat();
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

  skip(draftId: string, skip: number[]) {
    const { run } = this;
    if (!run?.approval) return Promise.resolve(false);
    return this.attempt(backend.skip_changes(run.stream_id, run.approval.id, draftId, skip));
  }

  useProject(document: KiCadDocument) {
    return this.attempt(backend.set_project_path(document.project_dir));
  }

  openMainWindow() {
    return this.attempt(backend.open_main_window());
  }
}

export const dock = new DockStore();

export const useDock = () => useObservable(dock);
