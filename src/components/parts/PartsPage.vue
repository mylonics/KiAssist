<script setup lang="ts">
/** One place to find a part, look at it, and put it into the schematic. */
import { computed, onMounted, ref, watch } from 'vue';
import { useDesign } from '../../composables/useDesign';
import { useKiCad } from '../../composables/useKiCad';
import { useObserved } from '../../composables/useObserved';
import { partsPage } from '../../composables/usePartsPage';
import { useProject } from '../../composables/useProject';
import { useWindow } from '../../composables/useWindow';
import { count, listed, someOf } from '../../shared/partWork';
import type { SelectedPart } from '../../types/backend';
import CompareParts from './CompareParts.vue';
import PartFoot from './PartFoot.vue';
import PartHits from './PartHits.vue';
import PartLoading from './PartLoading.vue';
import PartUnknown from './PartUnknown.vue';
import PartView from './PartView.vue';

const page = useObserved(partsPage);
const { references } = useKiCad();
const { project } = useProject();
partsPage.start();

const box = ref<HTMLInputElement | null>(null);
const chooser = ref<HTMLInputElement | null>(null);
onMounted(() => box.value?.focus());
/** A value such as "Conn_01x04" describes the symbol, and then only the user can say what to look for. */
const unsaid = computed(() => Boolean(page.value.wanted && !page.value.wanted.search && !page.value.searched));
watch(() => page.value.wanted, () => { if (unsaid.value) box.value?.focus(); });

let timer: ReturnType<typeof setTimeout> | undefined;
watch([() => references.value.join(' '), () => project.value?.path], ([names]) => {
  clearTimeout(timer);
  timer = setTimeout(() => void partsPage.look(names ? names.split(' ') : []), 250);
}, { immediate: true });

const { tab } = useDesign();
const { page: shownPage } = useWindow();
/** What the parts are that a part is looked for. */
const about = ({ value, size, mpn, lcsc }: SelectedPart) => (
  [value, size, mpn || lcsc || 'no part number'].filter((text, index, all) => text && all.indexOf(text) === index).join(', ')
);
function backToList() {
  partsPage.forgetWanted();
  tab.value = 'parts';
  shownPage.value = 'design';
}
const nothingYet = computed(() => !page.value.searched && !page.value.files.length && !page.value.shown);
/** In a small window there is room for the list or for the part. */
const onPart = computed(() => Boolean(nothingYet.value || page.value.shown || page.value.unknown || page.value.comparing || page.value.outcome));

const filtering = ref(false);
const filters = computed(() => {
  const { maxPrice, quantity, order } = page.value;
  return [maxPrice ? `Up to ${maxPrice} USD each` : 'Any price', count(quantity, 'piece'), order === 'price' ? 'cheapest first' : 'common parts first'].join(', ');
});

/** Parts of the design that still need a number, to begin with. */
const { bom, busy, outdated, loadBom } = useDesign();
const SHOWN = 5;
const withoutNumber = computed(() => (project.value ? bom.value?.lines.filter(line => !line.mpn && !line.lcsc) ?? [] : []));
onMounted(() => { if (project.value && nothingYet.value && (!bom.value || outdated.parts) && !busy.value) void loadBom(Boolean(bom.value?.cost)); });

function search(event: Event) {
  (event.target as HTMLFormElement).querySelector('input')?.blur();
  void partsPage.search();
}
/** The order and the price are asked again with the same words. */
function limit() {
  if (page.value.searched) void partsPage.search();
}

const dropping = ref(false);
function take(list: FileList | null | undefined) {
  dropping.value = false;
  if (list?.length) void partsPage.addFiles([...list]);
}
function chosen(event: Event) {
  const input = event.target as HTMLInputElement;
  take(input.files);
  input.value = '';
}
function drop(event: DragEvent) {
  const link = event.dataTransfer?.getData('text/uri-list') || event.dataTransfer?.getData('text/plain');
  if (event.dataTransfer?.files.length) take(event.dataTransfer.files);
  else if (link) void partsPage.search(link.trim());
  dropping.value = false;
}
function left(event: DragEvent) {
  if (!(event.currentTarget as HTMLElement).contains(event.relatedTarget as Node | null)) dropping.value = false;
}
</script>

<template>
  <div :class="['parts', { dropping, 'on-part': onPart, 'nothing-yet': nothingYet }]" @dragover.prevent="dropping = true" @dragleave="left" @drop.prevent="drop">
    <form class="find" role="search" @submit.prevent="search">
      <div class="row">
        <input
          ref="box" class="field" type="search" aria-label="Part to find" autocomplete="off" spellcheck="false"
          placeholder="LM358DR, resistor 4.7k 0603, LDO 3.3V 500mA SOT-23-5, or a link"
          :value="page.words" @input="partsPage.set('words', ($event.target as HTMLInputElement).value)"
        >
        <button class="primary" :disabled="!page.words.trim()">Find</button>
        <button type="button" @click="chooser?.click()">Choose files…</button>
        <input ref="chooser" type="file" multiple hidden accept=".zip,.kicad_sym,.kicad_mod,.lib,.mod,.step,.stp,.wrl" @change="chosen">
      </div>
      <div class="row wrap">
        <span class="quiet">Only these words are sent to JLCPCB.</span>
        <span v-if="!filtering" class="push quiet">{{ filters }} <button type="button" class="link" @click="filtering = true">Change</button></span>
        <span v-else class="row push limits">
          <label>Up to <input
            class="field short" type="number" min="0.0001" step="any" placeholder="any" :value="page.maxPrice"
            @change="partsPage.set('maxPrice', Number(($event.target as HTMLInputElement).value) || ''); limit()"
          > USD each</label>
          <label>for <input
            class="field short" type="number" min="1" step="1" :value="page.quantity"
            @change="partsPage.set('quantity', Number(($event.target as HTMLInputElement).value) || 1); limit()"
          > pieces</label>
          <select aria-label="Order" :value="page.order" @change="partsPage.set('order', ($event.target as HTMLSelectElement).value as 'common' | 'price'); limit()">
            <option value="common">Common parts first</option>
            <option value="price">Cheapest first</option>
          </select>
          <button type="button" class="link" @click="filtering = false">Done</button>
        </span>
      </div>
      <p v-if="page.wanted" class="here">
        <span><b>A part for {{ listed(page.wanted.references) }} from the parts list.</b> {{ about(page.wanted) }}.{{ unsaid ? ' Its value names no part a shop knows. Write what you need above.' : '' }}</span>
        <button type="button" class="link" @click="backToList">Back to the parts list</button>
        <button type="button" class="link" @click="partsPage.forgetWanted()">Look for something else</button>
      </p>
      <p v-else-if="references.length" class="here">
        <span><b>{{ listed(references) }} {{ references.length > 1 ? 'are' : 'is' }} selected in KiCad.</b> {{ page.selected ? `${about(page.selected)}.` : '' }}</span>
        <button v-if="page.selected?.search" type="button" class="link" @click="partsPage.search(page.selected.search)">
          Find {{ page.selected.mpn || page.selected.lcsc ? 'this part' : 'a part' }} for {{ listed(references) }}
        </button>
      </p>
      <p v-if="page.into" class="here">
        <span><b>New parts go into {{ page.into === 'project' ? page.targets?.project : page.into }}.</b></span>
        <button type="button" class="link" @click="partsPage.addTo('')">Put them where the settings say</button>
      </p>
    </form>

    <PartHits class="hits" />

    <section class="part" aria-label="The part">
      <div class="body">
        <button v-if="!nothingYet" type="button" class="link to-list" @click="partsPage.closePart()">← What was found</button>
        <CompareParts v-if="page.comparing" />
        <PartUnknown v-else-if="page.unknown" @file="chooser?.click()" />
        <PartLoading v-else-if="page.opening" />
        <PartView v-else-if="page.part" :key="page.part.id" @file="chooser?.click()" />
        <div v-else-if="nothingYet && !page.busy" class="empty">
          <h2>Find a part</h2>
          <p class="quiet">
            KiAssist looks in this design, in your libraries and KiCad’s, and at JLCPCB. You see the symbol, the footprint and the
            3D model before anything is saved.
          </p>
          <p class="quiet">Write a part number, a value, a link, or what the part has to do. Files from a maker or a CAD site can be dropped anywhere on this page: ZIP, .kicad_sym, .kicad_mod, .lib, .step.</p>
          <template v-if="withoutNumber.length">
            <h3>In this design without a part number</h3>
            <ul class="list">
              <li v-for="line in withoutNumber.slice(0, SHOWN)" :key="line.references[0]">
                <span class="what"><b>{{ someOf(line.references) }}</b> <span class="quiet">{{ [line.value, line.footprint.split(':').pop()].filter(Boolean).join(', ') }}</span></span>
                <button type="button" @click="partsPage.findFor(line.references)">Find a part</button>
              </li>
            </ul>
            <p v-if="withoutNumber.length > SHOWN"><button type="button" class="link" @click="backToList">{{ withoutNumber.length - SHOWN }} more in the parts list</button></p>
          </template>
        </div>
        <p v-else-if="!page.busy && !page.searching" class="quiet">Choose a part on the left.</p>
      </div>
      <PartFoot />
    </section>
    <p v-if="dropping" class="drop" aria-hidden="true">Drop the files here</p>
  </div>
</template>

<style scoped>
.parts {
  position: relative;
  display: grid;
  grid-template-columns: 340px minmax(0, 1fr);
  grid-template-rows: auto minmax(0, 1fr);
  min-height: 0;
}
.nothing-yet {
  grid-template-columns: minmax(0, 1fr);
}
.nothing-yet > .hits {
  display: none;
}
.nothing-yet .empty {
  margin-inline: auto;
}
.find {
  display: grid;
  grid-column: 1 / -1;
  gap: 8px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--line);
}
.find .field:not(.short) {
  flex: 1;
  padding: 7px 10px;
}
.wrap {
  flex-wrap: wrap;
}
.limits .field,
.limits select {
  padding-block: 2px;
}
.limits .field {
  width: 64px;
}
.here {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  padding: 6px 10px;
  border-radius: 8px;
  background: var(--tint);
}
.hits {
  overflow-y: auto;
  border-inline-end: 1px solid var(--line);
}
.part {
  display: grid;
  grid-template-rows: minmax(0, 1fr) auto;
  min-width: 0;
  min-height: 0;
}
.body {
  padding: 14px 16px;
  overflow-y: auto;
}
.empty {
  display: grid;
  gap: 8px;
  max-width: 600px;
  padding-top: 24px;
}
.empty h3 {
  margin-top: 12px;
}
.to-list {
  display: none;
  margin-bottom: 10px;
}
@media (max-width: 900px) {
  .parts {
    grid-template-columns: minmax(0, 1fr);
  }
  .on-part .hits,
  .parts:not(.on-part) .part {
    display: none;
  }
  .hits {
    border: 0;
  }
  .to-list {
    display: block;
  }
}
.drop {
  position: absolute;
  inset: 8px;
  display: grid;
  place-items: center;
  border: 2px dashed var(--accent);
  border-radius: 10px;
  background: color-mix(in srgb, var(--tint) 88%, transparent);
  color: var(--accent);
  font-size: 16px;
  font-weight: 600;
  pointer-events: none;
}
</style>
