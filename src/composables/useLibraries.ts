/** The user's libraries and those of the project: what is wrong with them, and their repair. */
import { computed, reactive, ref, shallowRef } from 'vue';
import type { ApiResult, LibraryHealth, LibraryRepair, OwnLibrary } from '../types/backend';
import { backend, onEvent } from '../shared/backend';

const libraries = shallowRef<OwnLibrary[]>([]);
/** The names of the libraries that come with KiCad. */
const fromKiCad = shallowRef<string[]>([]);
const loaded = ref(false);
const chosen = ref('');
/** What was found, by the name of the library. */
const health = reactive(new Map<string, LibraryHealth>());
/** Why a library could not be checked. */
const failed = reactive(new Map<string, string>());
/** The library that is being checked. */
const checking = ref('');
const repair = shallowRef<LibraryRepair | null>(null);
/** Where the copy from before the last repair is. */
const copied = ref('');
const busy = ref(false);
const error = ref('');

const library = computed(() => libraries.value.find(one => one.id === chosen.value) ?? null);
let round = 0;

async function attempt<T extends ApiResult>(work: () => Promise<T>): Promise<T | null> {
  error.value = '';
  try {
    const result = await work();
    if (result.success) return result;
    error.value = result.error || 'It did not work.';
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : String(reason);
  }
  return null;
}

async function check(name: string) {
  checking.value = name;
  const result = await backend.check_library(name).catch((reason: Error) => ({ success: false, error: reason.message, health: undefined }));
  if (result.health) {
    health.set(name, result.health);
    failed.delete(name);
  } else failed.set(name, result.error ?? 'It could not be checked.');
  if (checking.value === name) checking.value = '';
}

/** Read KiCad's list, and check what was not checked yet, one library after the other. */
async function load() {
  const mine = ++round;
  const result = await attempt(() => backend.list_libraries());
  if (!result || mine !== round) return;
  libraries.value = result.libraries;
  fromKiCad.value = result.from_kicad;
  loaded.value = true;
  if (!libraries.value.some(one => one.id === chosen.value) && !fromKiCad.value.includes(chosen.value)) choose(libraries.value[0]?.id ?? '');
  for (const one of libraries.value) {
    if (mine !== round) return;
    if (one.readable && !health.has(one.id) && !failed.has(one.id)) await check(one.id);
  }
}

function choose(name: string) {
  chosen.value = name;
  repair.value = null;
  copied.value = '';
  error.value = '';
}

async function checkAgain() {
  repair.value = null;
  copied.value = '';
  await check(chosen.value);
}

/** Show what the repair of some parts changes; of all when none are named. */
async function show(parts: string[] = []) {
  busy.value = true;
  copied.value = '';
  const result = await attempt(() => backend.show_library_repair(chosen.value, parts));
  busy.value = false;
  repair.value = result?.repair ?? null;
}

async function make() {
  if (!repair.value) return;
  const { id, library: name } = repair.value;
  busy.value = true;
  const made = await attempt(() => backend.make_library_repair(id));
  repair.value = null;
  if (made) {
    copied.value = made.copy ?? '';
    await check(name);
  }
  busy.value = false;
}

async function undo() {
  busy.value = true;
  if (await attempt(() => backend.undo_library_repair(chosen.value))) {
    copied.value = '';
    await check(chosen.value);
  }
  busy.value = false;
}

onEvent((event) => {
  if (event.type !== 'project') return;
  health.clear();
  failed.clear();
  loaded.value = false;
  if (libraries.value.length) void load();
});

export function useLibraries() {
  return {
    libraries, fromKiCad, loaded, chosen, library, health, failed, checking, repair, copied, busy, error,
    load, choose, checkAgain, show, make, undo, closeRepair: () => { repair.value = null; },
  };
}
