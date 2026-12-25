/** The project that KiAssist works on, and the ones to choose from. */
import { computed, ref, shallowRef } from 'vue';
import type { BackendApi, ContextLifecycleState, KiCadInstance, RecentProject } from '../types/backend';
import { onEvent } from '../shared/backend';
import { getApi, normalizeError, waitForApi } from './useApi';

export interface Project {
  name: string;
  path: string;
  /** What of it is open in KiCad. */
  open: boolean;
  schematicOpen: boolean;
  boardOpen: boolean;
  /** KiCad waits for a dialog and does not answer. */
  busy: boolean;
}

const LOOK_EVERY = 3_000;

const inKiCad = shallowRef<Project[]>([]);
const recent = shallowRef<Project[]>([]);
const chosen = ref('');
/** What the user wants to open while the assistant works on the open project. */
const held = shallowRef<Pick<Project, 'name' | 'path'> | null>(null);
/** False until the projects were read once. */
const loaded = ref(false);
const error = ref('');

const same = (one: string, other: string) => one.toLowerCase() === other.toLowerCase();
const nameOf = (path: string) => path.split(/[\\/]/).pop()!.replace(/\.kicad_pro$/, '');
/** *path* may be the project's file or its folder. */
const isAt = (project: Project, path: string) => same(project.path, path) || project.path.toLowerCase().startsWith(`${path.toLowerCase()}/`)
  || project.path.toLowerCase().startsWith(`${path.toLowerCase()}\\`);

const project = computed(() => (
  [...inKiCad.value, ...recent.value].find(one => same(one.path, chosen.value)) ?? null
));
/** The other ones, first those that are open. */
const others = computed(() => ({
  open: inKiCad.value.filter(one => !same(one.path, chosen.value)),
  recent: recent.value.filter(one => !same(one.path, chosen.value) && !inKiCad.value.some(open => same(open.path, one.path))),
}));

function fromKiCad(instance: KiCadInstance): Project {
  return {
    name: instance.display_name || instance.project_name, path: instance.project_path, open: true,
    schematicOpen: instance.schematic_open, boardOpen: instance.pcb_open, busy: Boolean(instance.busy),
  };
}

const fromList = ({ name, path }: RecentProject): Project => (
  { name, path, open: false, schematicOpen: false, boardOpen: false, busy: false }
);

let looking = false;
/** The project that another window chose, until it is in one of the lists. */
let wanted = '';

function follow(path: string) {
  wanted = path;
  const known = [...inKiCad.value, ...recent.value].find(one => isAt(one, path));
  if (!known) return;
  chosen.value = known.path;
  wanted = '';
}

async function look() {
  const api = getApi();
  if (!api || looking) return;
  looking = true;
  try {
    const found = await api.get_projects_list();
    if (!found.success) throw new Error(found.error || 'The projects could not be read.');
    inKiCad.value = found.open_projects.filter(instance => instance.project_path).map(fromKiCad);
    recent.value = found.recent_projects.map(fromList);
    error.value = '';
    if (wanted) follow(wanted);
    if (!chosen.value && !wanted) {
      const [first] = inKiCad.value.length ? inKiCad.value : recent.value;
      if (first && inKiCad.value.length < 2) await open(first);
    }
  } catch (reason) {
    error.value = normalizeError(reason);
  } finally {
    looking = false;
    loaded.value = true;
  }
}

/** Work on another project.  False while the assistant works on the open one, unless it may be stopped. */
async function open({ path }: Pick<Project, 'path'>, stop = false): Promise<boolean> {
  const result = await getApi()?.set_project_path(path, stop);
  if (!result || result.code === 'busy') return false;
  if (!result.success) throw new Error(result.error || 'The project could not be opened.');
  chosen.value = path;
  wanted = '';
  return true;
}

async function choose(next: Pick<Project, 'name' | 'path'> & { open?: boolean }, stop = false) {
  held.value = null;
  error.value = '';
  try {
    if (!await open(next, stop)) held.value = next;
    else if (!next.open) void getApi()?.add_recent_project(next.path).catch(() => null);
  } catch (reason) {
    error.value = normalizeError(reason);
  }
}
/** Stop the assistant for the project that was asked for. */
const openHeld = () => (held.value ? choose(held.value, true) : undefined);
const stay = () => { held.value = null; };

async function browse() {
  const api = getApi();
  if (!api) return;
  try {
    const result = await api.browse_for_project();
    if (!result.success || !result.path) {
      if (!result.cancelled && result.error) error.value = result.error;
      return;
    }
    await api.add_recent_project(result.path);
    await look();
    await choose({ path: result.path, name: nameOf(result.path) });
  } catch (reason) {
    error.value = normalizeError(reason);
  }
}

// ------------------------------------------------------- what it is about

/** KiAssist reads the design and asks a few questions, to know what the project is for. */
const about = shallowRef<ContextLifecycleState>({ success: true, state: 'idle' });
const describing = computed(() => about.value.state ?? 'idle');
/** The question to answer now. */
const question = computed(() => {
  const { state, questions = [], current_question_index: index = 0 } = about.value;
  return state === 'questioning' && questions[index] ? { ...questions[index], number: index + 1, of: questions.length } : null;
});
/** KiAssist reads or writes, and there is nothing to answer. */
const waiting = computed(() => ['extracting', 'refining', 'generating'].includes(describing.value));
let timer: ReturnType<typeof setTimeout> | undefined;

async function tellAbout(action: (api: BackendApi) => Promise<ContextLifecycleState>) {
  const api = getApi();
  if (!api) return;
  clearTimeout(timer);
  try {
    const result = await action(api);
    if (!result.success) throw new Error(result.error || 'The project could not be described.');
    about.value = result;
  } catch (reason) {
    about.value = { ...about.value, state: question.value ? 'questioning' : 'idle', error: normalizeError(reason) };
  }
  if (waiting.value) timer = setTimeout(() => void tellAbout(now => now.get_context_lifecycle_state()), 1_000);
}

function describe() {
  about.value = { success: true, state: 'extracting' };
  return tellAbout(api => api.start_context_lifecycle());
}
/** Answer the question; without a text it is left out. */
const tell = (text: string) => tellAbout(api => api.submit_context_answer(text || '__SKIP__'));
/** Give up, or put the finished description away. */
const endDescribing = () => tellAbout(api => api.cancel_context_lifecycle());

let started = false;

function start() {
  started = true;
  onEvent((event) => {
    // The dock can choose a project too.
    if (event.type === 'project' && !(project.value && isAt(project.value, event.path))) follow(event.path);
    if (event.type === 'state' && event.project_path && !chosen.value) follow(event.project_path);
  });
  void waitForApi().then(look);
  // Each look asks every KiCad, so it is left out while nobody sees the window.
  setInterval(() => { if (!document.hidden) void look(); }, LOOK_EVERY);
}

export function useProject() {
  if (!started) start();
  return { project, others, loaded, error, look, choose, browse, held, openHeld, stay, about, describing, question, waiting, describe, tell, endDescribing };
}
