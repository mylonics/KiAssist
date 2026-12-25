<script setup lang="ts">
/** The user's libraries: what goes wrong with their parts in KiCad, and the repair of it. */
import { computed, onMounted, ref, watch } from 'vue';
import { useLibraries } from '../composables/useLibraries';
import { partsPage } from '../composables/usePartsPage';
import { useProviders } from '../composables/useProviders';
import { useWindow } from '../composables/useWindow';
import { count, listed } from '../shared/partWork';

const SHOWN = 12;
const PARTS_SHOWN = 100;

const {
  libraries, fromKiCad, loaded, chosen, library, health, failed, checking, repair, copied, busy, error,
  load, choose, checkAgain, show, make, undo, closeRepair,
} = useLibraries();
const { page, ask } = useWindow();
const { providerReady } = useProviders();
onMounted(load);

const GROUPS = [{ id: 'yours', name: 'Yours' }, { id: 'project', name: 'This project' }] as const;
const found = computed(() => health.get(chosen.value) ?? null);
const all = ref(false);
watch(chosen, () => { all.value = false; });
const repairable = computed(() => [...new Set(found.value?.problems.filter(one => one.repair).map(one => one.key))]);
const datasheets = computed(() => found.value?.no_datasheet ?? []);
const contents = computed(() => found.value && [
  found.value.symbols || library.value?.symbols ? count(found.value.symbols, 'symbol') : '',
  found.value.footprints || library.value?.footprints ? count(found.value.footprints, 'footprint') : '',
  found.value.models ? count(found.value.models, '3D model') : '',
].filter(Boolean).join(', '));

/** What the list on the left says about a library. */
function state(id: string): { text: string; tone: string } {
  const known = health.get(id), entry = libraries.value.find(one => one.id === id);
  if (checking.value === id) return { text: 'Checking…', tone: 'quiet' };
  if (failed.has(id) || (entry && !entry.readable)) return { text: 'Cannot be read', tone: 'warn' };
  if (!known) return { text: 'Not checked yet', tone: 'quiet' };
  const parts = new Set(known.problems.map(problem => problem.part)).size;
  if (parts) return { text: `${count(parts, 'part')} with problems`, tone: 'warn' };
  return { text: `${count(known.symbols || known.footprints, known.symbols ? 'symbol' : 'footprint')}, no problems`, tone: 'quiet' };
}

const inKiCad = ref(false);
const words = ref('');
const matching = computed(() => {
  const wanted = words.value.trim().toLowerCase();
  return fromKiCad.value.filter(name => name.toLowerCase().includes(wanted));
});
function open(id: string) {
  inKiCad.value = false;
  choose(id);
}
function openKiCads(name = '') {
  inKiCad.value = true;
  choose(name);
  if (name && !health.has(name)) void checkAgain();
}

function openPart(name: string) {
  void partsPage.openLibraryPart(`${chosen.value}:${name}`);
  page.value = 'parts';
}
/** What the library has, as far as the words fit. */
const looked = ref('');
watch(chosen, () => { looked.value = ''; });
const parts = computed(() => {
  const wanted = looked.value.trim().toLowerCase();
  return (found.value?.parts ?? []).filter(one => `${one.name} ${one.description}`.toLowerCase().includes(wanted));
});
function addPart() {
  partsPage.addTo(chosen.value);
  page.value = 'parts';
}
const lookForDatasheets = () => ask([
  `Look for the datasheet of ${listed(datasheets.value)} at the maker, and enter the link in my symbol library ${chosen.value}.`,
  `The library is ${library.value?.symbols}. Tell me which ones you did not find.`,
].join(' '), `Look for the datasheets of ${listed(datasheets.value)} and enter them in ${chosen.value}`);
const small = computed(() => found.value?.small.reduce((sum, one) => sum + one.parts.length, 0) ?? 0);
const names = (parts: string[]) => (parts.length > 6 ? `${parts.slice(0, 6).join(', ')} and ${parts.length - 6} more` : parts.join(', '));
const when = (time: string) => new Date(time).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });
</script>

<template>
  <div class="two">
    <nav aria-label="Libraries">
      <template v-for="group in GROUPS" :key="group.id">
        <template v-if="libraries.some(one => one.group === group.id)">
          <h4>{{ group.name }}</h4>
          <button
            v-for="one in libraries.filter(entry => entry.group === group.id)" :key="one.id" type="button"
            :aria-current="!inKiCad && one.id === chosen ? 'true' : undefined" @click="open(one.id)"
          ><b>{{ one.id }}</b><br><span :class="state(one.id).tone">{{ state(one.id).text }}</span></button>
        </template>
      </template>
      <p v-if="loaded && !libraries.length" class="quiet none">You have no library of your own yet. The first part you save makes one.</p>
      <template v-if="fromKiCad.length">
        <h4>KiCad’s</h4>
        <button type="button" :aria-current="inKiCad ? 'true' : undefined" @click="openKiCads()">{{ fromKiCad.length }} libraries</button>
      </template>
    </nav>

    <div>
      <template v-if="inKiCad">
        <h2>KiCad’s libraries</h2>
        <p class="quiet">They come with KiCad, and KiAssist does not change them. An update of KiCad would bring the old ones back.</p>
        <div class="row">
          <input v-model="words" class="field" type="search" aria-label="Library to check" placeholder="Name of a library to check, such as Amplifier" autocomplete="off" spellcheck="false">
        </div>
        <ul v-if="words.trim()" class="list names">
          <li v-for="name in matching" :key="name">
            <span class="what">{{ name }}</span>
            <button type="button" :disabled="Boolean(checking)" :aria-current="name === chosen ? 'true' : undefined" @click="openKiCads(name)">Check</button>
          </li>
          <li v-if="!matching.length" class="quiet">No library has this in its name.</li>
        </ul>
      </template>

      <p v-if="error" class="problem" role="alert">{{ error }}</p>
      <template v-if="chosen">
        <div class="row">
          <div>
            <h2>{{ chosen }}</h2>
            <p v-if="contents" class="quiet">{{ contents }}</p>
          </div>
          <span class="row push">
            <button type="button" :disabled="Boolean(checking) || busy || library?.readable === false" @click="checkAgain">Check again</button>
            <button v-if="library?.symbols && library.readable" type="button" @click="addPart">Add a part</button>
          </span>
        </div>
        <p v-if="library?.problem" class="warning">{{ library.problem }}</p>
        <p v-if="failed.has(chosen)" class="problem" role="alert">{{ failed.get(chosen) }}</p>
        <p v-if="checking === chosen" class="working" role="status">Checking what KiCad makes of it…</p>

        <template v-else-if="found">
          <div v-if="copied || found.undo" class="here">
            <p v-if="copied" role="status"><b>Repaired.</b> The files as they were are in {{ copied }}.</p>
            <p v-else>This library was repaired on {{ when(found.undo) }}.</p>
            <button v-if="found.undo" type="button" class="link" :disabled="busy" @click="undo">Take the repair back</button>
          </div>

          <section v-if="repair" class="card" aria-label="The repair">
            <h3>Before and after the repair</h3>
            <template v-for="change in repair.changes" :key="change.key">
              <h4 v-if="repair.changes.length > 1">{{ change.part }}</h4>
              <pre><template v-for="(line, index) in change.lines" :key="index"><span :class="{ '-': 'bad', '+': 'good' }[line[0]]">{{ line }}</span>{{ '\n' }}</template><span v-if="change.more" class="quiet">{{ change.more }} more lines</span></pre>
            </template>
            <p v-for="note in repair.notes" :key="note">{{ note }}</p>
            <div class="row">
              <button type="button" class="primary" :disabled="busy" @click="make">
                {{ busy ? 'Repairing…' : repair.changes.length > 1 ? `Repair these ${repair.changes.length}` : 'Repair this part' }}
              </button>
              <button type="button" :disabled="busy" @click="closeRepair">Cancel</button>
              <span class="quiet">{{ chosen }} is copied first, so you can go back.</span>
            </div>
          </section>

          <template v-if="found.problems.length || datasheets.length">
            <div v-if="repairable.length > 1 && !repair && !found.from_kicad" class="row">
              <span>KiAssist can repair {{ repairable.length }} of these parts.</span>
              <button type="button" :disabled="busy" @click="show(repairable)">Show all repairs</button>
            </div>
            <ul class="list">
              <li v-for="problem in all ? found.problems : found.problems.slice(0, SHOWN)" :key="problem.key + problem.message">
                <span class="what"><b>{{ problem.message }}</b><br><span class="quiet">{{ problem.why }}</span></span>
                <template v-if="found.from_kicad" />
                <button v-else-if="problem.repair" type="button" :class="{ primary: !repair }" :disabled="busy" @click="show([problem.key])">Show the repair</button>
                <button v-else-if="problem.kind === 'symbol'" type="button" title="Open it on the page Parts, where you can choose another footprint" @click="openPart(problem.part)">Open the part</button>
              </li>
              <li v-if="datasheets.length">
                <span class="what"><b>{{ listed(datasheets) }} {{ datasheets.length > 1 ? 'have' : 'has' }} no datasheet.</b><br><span class="quiet">The assistant can look for {{ datasheets.length > 1 ? 'them at their makers' : 'it at the maker' }}</span></span>
                <button v-if="!found.from_kicad" type="button" :disabled="!providerReady" :title="providerReady ? '' : 'No assistant is set up'" @click="lookForDatasheets">Look for {{ datasheets.length > 1 ? 'them' : 'it' }}</button>
              </li>
            </ul>
            <p v-if="!all && found.problems.length > SHOWN"><button type="button" class="link" @click="all = true">{{ found.problems.length - SHOWN }} more</button></p>
          </template>
          <p v-else><i class="dot" aria-hidden="true" /> <b>KiCad has no problem with this library.</b></p>

          <section v-if="found.parts.length" class="stack" aria-label="The parts of the library">
            <div class="row">
              <h3>Parts in it</h3>
              <input v-if="found.parts.length > SHOWN" v-model="looked" class="field push" type="search" aria-label="Part to find in this library" placeholder="Name or what it is" autocomplete="off" spellcheck="false">
            </div>
            <ul class="list inside">
              <li v-for="one in parts.slice(0, PARTS_SHOWN)" :key="one.name">
                <span class="what"><b>{{ one.name }}</b> <span class="quiet">{{ one.description }}</span></span>
                <button type="button" :aria-label="`Open ${one.name}`" @click="openPart(one.name)">Open</button>
              </li>
              <li v-if="!parts.length" class="quiet">No part has this in its name.</li>
              <li v-else-if="parts.length > PARTS_SHOWN" class="quiet">{{ parts.length - PARTS_SHOWN }} more. Write a part of the name to find them.</li>
            </ul>
          </section>

          <details v-if="small">
            <summary>Small things ({{ small }})</summary>
            <p class="quiet">They do not change how the parts work.</p>
            <ul class="lines">
              <li v-for="one in found.small" :key="one.what">{{ one.what }}: <span class="quiet">{{ names(one.parts) }}</span></li>
            </ul>
            <button
              v-if="found.small_repairs.length && !found.from_kicad" type="button" class="tidy" :disabled="busy" @click="show(found.small_repairs)"
            >Show the repair of {{ found.small_repairs.length === 1 ? 'one' : found.small_repairs.length }} of them</button>
          </details>
          <details v-if="library">
            <summary>Where it is</summary>
            <ul class="lines mono"><li v-if="library.symbols">{{ library.symbols }}</li><li v-if="library.footprints">{{ library.footprints }}</li></ul>
          </details>
        </template>
      </template>
      <p v-else-if="!loaded && !error" class="quiet">Reading KiCad’s list of libraries…</p>
    </div>
  </div>
</template>

<style scoped>
.none {
  padding: 4px 10px;
}
.names {
  max-height: 260px;
  overflow-y: auto;
}
.here {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--tint);
  overflow-wrap: anywhere;
}
.card {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px;
}
pre {
  max-height: 320px;
  white-space: pre;
}
.inside {
  max-height: 340px;
  overflow-y: auto;
}
.row > .field.push {
  flex: 0 1 240px;
}
.tidy {
  margin-top: 8px;
}
</style>
