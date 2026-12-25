<script setup lang="ts">
/** Finding a part and putting it into the schematic, starting from what is selected there. */
import { computed } from 'vue';
import { useObserved } from '../composables/useObserved';
import { useProviders } from '../composables/useProviders';
import { connectRequest, count, isPartNumber, listed, money } from '../shared/partWork';
import PartCard from './PartCard.vue';
import { parts, useDescribed } from './parts';
import { useDock } from './useDock';

const { chat, hindrance, ask, draftBoard } = useDock();
const { providerReady } = useProviders();
const page = useObserved(parts);
const references = useDescribed();

const names = computed(() => listed(references.value));
const about = computed(() => {
  const { selected } = page.value;
  const facts = selected ? [selected.value, selected.size, selected.mpn || selected.lcsc || 'no part number'] : [];
  return facts.filter((text, index) => text && facts.indexOf(text) === index).join(', ');
});
const placed = computed(() => (page.value.outcome?.kind === 'placed' ? page.value.outcome : null));
const used = computed(() => (page.value.outcome?.kind === 'used' ? page.value.outcome : null));
const done = computed(() => placed.value ?? used.value);
/** KiCad selects what was just placed. */
const isThat = computed(() => used.value || placed.value?.reference === references.value.join(' '));
const number = computed(() => page.value.words.trim());
/** What is still to be done for the part that was placed. */
const left = computed(() => placed.value?.left ?? null);
const openPins = computed(() => left.value?.openPins.length ?? 0);
const isLeft = computed(() => Boolean(left.value && (left.value.missingUnits.length || openPins.value || left.value.hasBoard)));

function another() {
  parts.setWords('');
  void parts.search();
}
</script>

<template>
  <div class="parts">
    <div v-if="names && !isThat" class="here">
      <p><b>{{ names }} {{ references.length > 1 ? 'are' : 'is' }} selected.</b>{{ about ? ` ${about}.` : '' }}</p>
      <button v-if="page.selected?.search" type="button" class="link" :disabled="page.busy" @click="parts.search(page.selected.search)">
        Find {{ page.selected.mpn || page.selected.lcsc ? 'this part' : 'a part' }} for {{ names }}
      </button>
    </div>

    <template v-if="done">
      <div class="here">
        <p v-if="placed"><b>{{ placed.reference }} is in the schematic</b>{{ placed.near ? `, next to ${placed.near}` : '' }}.</p>
        <p v-if="used"><b>{{ listed(used.references) }} {{ used.references.length > 1 ? 'have' : 'has' }} the part number {{ used.number }}</b> now.</p>
        <p v-if="done.inFile">It is saved in the file, because the schematic is not open in KiCad.</p>
        <div class="actions">
          <button v-if="placed && !placed.inFile" type="button" @click="chat.showInKiCad([placed.reference], [], [], false)">Show</button>
          <button v-if="done.draftId" type="button" :disabled="page.busy" @click="parts.undo(done.draftId)">Undo</button>
        </div>
      </div>
      <p v-if="placed && !left" class="quiet">Looking at what is left to do…</p>
      <section v-if="placed && left && isLeft">
        <h3>Still to do</h3>
        <ul class="own">
          <li v-if="left.missingUnits.length" class="split">
            <span>{{ count(left.missingUnits.length, 'unit') }} of {{ placed.reference }} {{ left.missingUnits.length > 1 ? 'are' : 'is' }} not placed</span>
            <button type="button" :disabled="page.busy" @click="parts.placeMissingUnits()">Place</button>
          </li>
          <li v-if="openPins" class="split">
            <span>{{ openPins === left.pins ? `The ${count(openPins, 'pin')}` : `${count(openPins, 'pin')} of ${left.pins}` }} {{ openPins > 1 ? 'are' : 'is' }} not connected</span>
            <button v-if="providerReady" type="button" @click="ask(connectRequest(placed.reference), `Draft the connections of ${placed.reference}`)">Draft it</button>
          </li>
          <li v-if="left.hasBoard" class="split">
            <span>{{ placed.reference }} is not on the board</span>
            <button type="button" @click="draftBoard()">Draft it</button>
          </li>
        </ul>
      </section>
      <p v-for="warning in page.warnings" :key="warning" class="warning">{{ warning }}</p>
      <p v-if="!page.busy"><button type="button" class="link" @click="another">Find another part</button></p>
    </template>

    <template v-else>
      <form class="row" @submit.prevent="parts.search()">
        <input
          class="field" type="search" :value="page.words" aria-label="Part to find" autocomplete="off" spellcheck="false"
          placeholder="Part number, or what it does" @input="parts.setWords(($event.target as HTMLInputElement).value)"
        >
        <button :disabled="page.busy || !number">Find</button>
      </form>
      <PartCard v-if="page.part" :key="page.part.id" :part="page.part" />
      <template v-else-if="page.found">
        <section v-if="page.found.in_design.length">
          <h3>In this design</h3>
          <ul class="own">
            <li v-for="one in page.found.in_design" :key="one.references.join()" class="split">
              <span>{{ listed(one.references) }} <span class="quiet">{{ one.mpn || one.value }}</span></span>
              <button type="button" @click="chat.showInKiCad(one.references)">Show</button>
            </li>
          </ul>
        </section>
        <section v-if="page.found.in_libraries.length">
          <h3>In your libraries</h3>
          <ul class="own">
            <li v-for="one in page.found.in_libraries" :key="one.lib_id" class="split">
              <span class="clip" :title="one.description">{{ one.lib_id }} <span class="quiet">{{ one.description }}</span></span>
              <button type="button" :disabled="page.busy || Boolean(hindrance)" @click="parts.placeSymbol(one.lib_id, references[0] ?? '')">Place</button>
            </li>
          </ul>
        </section>
        <section>
          <h3 v-if="page.found.found.length && (page.found.in_design.length || page.found.in_libraries.length)">At JLCPCB</h3>
          <ul class="offers">
            <li v-for="part in page.found.found" :key="part.lcsc">
              <button type="button" :disabled="page.busy" @click="parts.open(part)">
                <span class="split"><b>{{ part.mpn }}</b><span v-if="part.unit_price !== null">{{ money(part.unit_price) }}</span></span>
                <span class="quiet">{{ [part.manufacturer, part.package].filter(Boolean).join(', ') }}{{ part.stock > 0 ? `, ${part.stock.toLocaleString()} in stock` : ', not in stock' }}</span>
                <span v-if="part.not_said.length" class="quiet">Its entry does not say: {{ part.not_said.join(', ') }}</span>
              </button>
            </li>
          </ul>
          <p v-for="note in page.found.notes" :key="note" class="quiet">{{ note }}</p>
          <button v-if="!page.found.found.length && isPartNumber(number)" type="button" :disabled="page.busy" @click="parts.openNumber(number)">Look for {{ number }} elsewhere</button>
        </section>
      </template>
      <p v-else-if="!page.busy" class="quiet">
        A part number, or what the part has to do, such as “LDO 3.3V 500mA SOT-23-5”. Only these words are sent to JLCPCB.
      </p>
    </template>
  </div>
</template>
