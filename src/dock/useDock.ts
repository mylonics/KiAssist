/** Which page the dock shows, and the project that it is about. */
import { computed, ref } from 'vue';
import { useBoard } from '../composables/useBoard';
import { useChat } from '../composables/useChat';
import { useKiCad } from '../composables/useKiCad';
import { useObserved } from '../composables/useObserved';
import { useProviders } from '../composables/useProviders';
import { backend, onEvent, place, startView } from '../shared/backend';
import type { DockView, KiCadDocument } from '../types/backend';
import { parts } from './parts';

const view = ref<DockView>(startView || 'chat');
/** The page of the chat shows the earlier ones. */
const earlier = ref(false);

function folderOf(path: string): string {
  const clean = path.replace(/\\/g, '/').replace(/\/+$/, '');
  return (clean.endsWith('.kicad_pro') ? clean.slice(0, clean.lastIndexOf('/')) : clean).toLowerCase();
}

/** The name of a file or folder, without KiCad's extension. */
export function nameOf(path: string): string {
  return path.split(/[\\/]/).filter(Boolean).pop()?.replace(/\.kicad_(pro|sch|pcb)$/, '') ?? path;
}

const useProject = (document: KiCadDocument) => useChat().attempt(backend.set_project_path(document.project_dir));

/** Follow what happens, whatever the dock shows. */
export function startDock() {
  const chat = useChat();
  const { documents } = useKiCad();
  const { loadProviders } = useProviders();
  parts.start();
  useBoard();
  onEvent((event) => {
    if (event.type === 'state') void loadProviders();
    // The button in the PCB Editor was pressed again.
    else if (event.type === 'dock_view' && place === 'window') view.value = event.view;
    // The first design that is open is most likely the one to work on.
    else if (event.type === 'kicad' && documents.value.length && !chat.project && !chat.busy) void useProject(documents.value[0]);
  });
}

export function useDock() {
  const chat = useObserved(useChat());
  const { documents } = useKiCad();

  const project = computed(() => (chat.value.project ? folderOf(chat.value.project) : ''));
  const isOf = (document: KiCadDocument) => folderOf(document.project_dir) === project.value;
  /** What to call the project. */
  const projectName = computed(() => (
    chat.value.project ? documents.value.find(isOf)?.project_name || nameOf(chat.value.project) : ''
  ));
  /** A design that is open in KiCad but belongs to another project. */
  const otherProject = computed(() => (documents.value.some(isOf) ? null : documents.value[0] ?? null));
  /** KiCad's PCB Editor is open, or the user is on the page about the board already. */
  const hasBoardPage = computed(() => (
    view.value === 'board' || (place !== 'panel' && documents.value.some(document => document.kind === 'board'))
  ));
  /** Why the design cannot be changed now, if there is a reason. */
  const hindrance = computed(() => {
    if (!chat.value.project) return 'Open a project first.';
    return otherProject.value ? 'KiCad shows another project than KiAssist. Choose “Work on it” above first.' : '';
  });

  return {
    view, earlier, chat, documents, projectName, otherProject, hasBoardPage, hindrance, useProject,
    /** Ask the assistant, in a chat of its own. */
    ask(text: string, shown = '') {
      // While a reply runs it only waits, so the user can go on where they are.
      if (!chat.value.busy) {
        earlier.value = false;
        view.value = 'chat';
      }
      void chat.value.ask(text, shown);
    },
    /** Show KiAssist's window, and there the settings of a provider if one is given. */
    openMainWindow: (settings?: string) => void chat.value.attempt(backend.open_main_window(settings)),
    draftBoard() {
      view.value = 'board';
      void useBoard().draftUpdate();
    },
  };
}
