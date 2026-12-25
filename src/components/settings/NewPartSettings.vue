<script setup lang="ts">
/** Settings: where new parts go, the fields of their symbols, and the symbols of simple parts. */
import { computed, onMounted, ref, shallowRef } from 'vue';
import type { FieldRule, NewPartSettings } from '../../types/backend';
import { partsPage } from '../../composables/usePartsPage';
import { backend } from '../../shared/backend';
import LibrarySearch from '../parts/LibrarySearch.vue';

const KINDS: Record<string, string> = { resistor: 'Resistor', capacitor: 'Capacitor', inductor: 'Inductor', diode: 'Diode' };
const NEW = '\n';

const settings = shallowRef<NewPartSettings | null>(null);
const problem = ref('');

async function run(work: () => Promise<NewPartSettings>) {
  const result = await work().catch((reason: Error) => ({ success: false, error: reason.message }) as NewPartSettings);
  problem.value = result.success ? '' : result.error ?? 'This was not saved.';
  if (result.success) settings.value = result;
  return result.success;
}
async function save(changes: Parameters<typeof backend.set_new_part_settings>[0]) {
  const saved = await run(() => backend.set_new_part_settings(changes));
  if (saved) void partsPage.loadTargets();
  return saved;
}
onMounted(() => run(() => backend.get_new_part_settings()));

// ------------------------------------------------------------ where they go
const naming = ref(false);
const name = ref('');
/** The library is listed even when KiCad does not know it yet. */
const libraries = computed(() => {
  const now = settings.value;
  if (!now) return [];
  const known = now.libraries.some(one => now.symbols === one.id || now.symbols === one.path);
  return now.symbols && !known ? [...now.libraries, { id: now.symbols, path: now.symbols }] : now.libraries;
});
const library = computed(() => libraries.value.find(one => settings.value?.symbols === one.id || settings.value?.symbols === one.path)?.id ?? '');

function chooseLibrary(event: Event) {
  const select = event.target as HTMLSelectElement;
  if (select.value === NEW) {
    select.value = library.value;
    naming.value = true;
  } else void save({ goes: 'library', symbols: select.value });
}
function intoLibrary() {
  if (library.value || libraries.value.length) void save({ goes: 'library', symbols: library.value || libraries.value[0].id });
  else naming.value = true;
}
async function newLibrary() {
  const made = await backend.new_part_library(name.value).catch((reason: Error) => ({ success: false, error: reason.message, target: '' }));
  if (!made.success || !made.target) problem.value = made.error ?? 'It did not work.';
  else if (await save({ goes: 'library', symbols: made.target })) naming.value = false;
}
const short = (id: string) => id.split(/[\\/]/).pop()?.replace(/\.kicad_sym$/, '') ?? id;

// ------------------------------------------------------------------ fields
const renaming = ref('');
const text = ref('');
const adding = ref('');
const setFields = (fields: FieldRule[]) => save({ fields: fields.map(({ name, used, known }) => ({ name, used, known })) });
const change = (field: FieldRule, to: Partial<FieldRule>) => setFields(settings.value!.fields.map(one => (one === field ? { ...one, ...to } : one)));
async function rename(field: FieldRule) {
  if (!text.value.trim() || text.value.trim() === field.name || await change(field, { name: text.value.trim() })) renaming.value = '';
}
async function addField() {
  if (await setFields([...settings.value!.fields, { name: adding.value.trim(), used: true, known: '', about: '' }])) adding.value = '';
}
const remove = (field: FieldRule) => setFields(settings.value!.fields.filter(one => one !== field));

// ----------------------------------------------------------- simple parts
const choosing = ref('');
async function chooseSymbol(kind: string, link: string) {
  if (await save({ simple: { [kind]: link } })) choosing.value = '';
}
</script>

<template>
  <p v-if="problem" class="problem" role="alert">{{ problem }}</p>
  <template v-if="settings">
    <h3>Where they go</h3>
    <fieldset aria-label="Where new parts go">
      <label class="option">
        <input type="radio" name="goes" :checked="settings.goes === 'project'" @change="save({ goes: 'project' })">
        <span><b>Into the project</b>. The project keeps every part it uses, also on another computer</span>
      </label>
      <label class="option">
        <input type="radio" name="goes" :checked="settings.goes === 'library'" @change="intoLibrary">
        <span><b>Into my library</b>. The part is there for all projects</span>
      </label>
      <div v-if="settings.goes === 'library' || naming" class="below">
        <form v-if="naming" class="row" @submit.prevent="newLibrary" @keydown.esc="naming = false">
          <input v-model="name" class="field" autofocus aria-label="Name of the new library" placeholder="Name of the new library">
          <button class="primary" :disabled="!name.trim()">Use it</button>
          <button type="button" @click="naming = false">Cancel</button>
        </form>
        <select v-else :value="library" aria-label="My library" @change="chooseLibrary">
          <option v-for="one in libraries" :key="one.id" :value="one.id">{{ short(one.id) }}</option>
          <option :value="NEW">A new library…</option>
        </select>
        <details v-if="!naming && library">
          <summary>Its footprints and 3D models</summary>
          <div class="places">
            <label for="footprints">Footprints</label>
            <select id="footprints" :value="settings.footprints" @change="save({ footprints: ($event.target as HTMLSelectElement).value })">
              <option value="">Beside the symbols</option>
              <option v-if="settings.footprints && !settings.footprint_libraries.includes(settings.footprints)" :value="settings.footprints">{{ settings.footprints }}</option>
              <option v-for="one in settings.footprint_libraries" :key="one" :value="one">{{ one }}</option>
            </select>
            <label for="models">3D models</label>
            <input
              id="models" class="field" :value="settings.models" placeholder="In a folder of the footprint library, where KiCad always finds them" spellcheck="false"
              @change="save({ models: ($event.target as HTMLInputElement).value })"
            >
          </div>
        </details>
      </div>
    </fieldset>

    <h3>Fields on the symbol</h3>
    <ul class="list">
      <li v-for="field in settings.fields" :key="field.name">
        <form v-if="renaming === field.name" class="row what" @submit.prevent="rename(field)" @keydown.esc="renaming = ''">
          <input v-model="text" class="field" autofocus :aria-label="`New name of ${field.name}`">
          <button :disabled="!text.trim()">Rename</button>
          <button type="button" @click="renaming = ''">Cancel</button>
        </form>
        <template v-else>
          <span class="what">{{ field.about || field.name }} <span class="quiet">{{ field.about ? `as ${field.name}` : 'one of yours, empty until you fill it in' }}</span></span>
          <button type="button" class="link" :aria-label="`Rename ${field.name}`" @click="renaming = text = field.name">Rename</button>
          <button v-if="!field.known" type="button" class="link" :aria-label="`Remove ${field.name}`" @click="remove(field)">Remove</button>
        </template>
        <input type="checkbox" role="switch" :checked="field.used" :aria-label="field.about || field.name" @change="change(field, { used: ($event.target as HTMLInputElement).checked })">
      </li>
    </ul>
    <form class="row" @submit.prevent="addField">
      <input v-model="adding" class="field" aria-label="Another field" placeholder="Another field, such as Project or Checked by">
      <button :disabled="!adding.trim()">Add</button>
    </form>
    <p class="quiet">Reference, value, footprint, datasheet and description are always there. KiCad needs them.</p>

    <h3>Symbols for simple parts</h3>
    <ul class="list">
      <li v-for="(link, kind) in settings.simple" :key="kind" :class="{ open: choosing === kind }">
        <span class="what">{{ KINDS[kind] ?? kind }} <span class="mono quiet">{{ link }}</span></span>
        <button v-if="link !== settings.usual_simple[kind]" type="button" class="link" @click="save({ simple: { [kind]: settings!.usual_simple[kind] } })">Use the usual one</button>
        <button type="button" class="link" :aria-expanded="choosing === kind" @click="choosing = choosing === kind ? '' : String(kind)">{{ choosing === kind ? 'Close' : 'Change' }}</button>
        <div v-if="choosing === kind" class="stack search"><LibrarySearch kind="symbol" :words="link.split(':').pop() ?? ''" @choose="chooseSymbol(String(kind), $event)" /></div>
      </li>
    </ul>
    <p class="quiet">Their footprints and 3D models are KiCad’s, by size.</p>
  </template>
</template>

<style scoped>
.below {
  display: grid;
  gap: 8px;
  justify-items: start;
  padding-inline-start: 22px;
}
.below > form,
.below > details {
  width: 100%;
}
.places {
  display: grid;
  grid-template-columns: 90px minmax(0, 1fr);
  gap: 6px;
  align-items: center;
  justify-items: start;
}
form .field {
  flex: 1;
}
li.open {
  flex-wrap: wrap;
}
.search {
  flex: 1 0 100%;
}
</style>
