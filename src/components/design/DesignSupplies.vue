<script setup lang="ts">
/** Which part makes each supply and what hangs on it, and the pins of a part. */
import { computed, onMounted, ref } from 'vue';
import type { PowerRail } from '../../types/backend';
import { useDesign } from '../../composables/useDesign';

const design = useDesign();
const { rails, parts, pinoutOf, pins, busy, outdated } = design;
onMounted(() => { if (!rails.value && !busy.value) void design.loadSupplies(); });

/** The supplies, each below the one it is made from. */
const tree = computed(() => {
  const found: { rail: PowerRail; depth: number }[] = [];
  const waiting = new Map((rails.value ?? []).map(rail => [rail.net, rail]));
  const add = (rail: PowerRail, depth: number) => {
    waiting.delete(rail.net);
    found.push({ rail, depth });
    for (const other of [...waiting.values()]) {
      if (waiting.has(other.net) && other.feeds.some(feed => feed.from.includes(rail.net))) add(other, depth + 1);
    }
  };
  const known = new Set(waiting.keys());
  for (const rail of [...waiting.values()]) {
    if (waiting.has(rail.net) && !rail.feeds.some(feed => feed.from.some(net => net !== rail.net && known.has(net)))) add(rail, 0);
  }
  for (const rail of [...waiting.values()]) if (waiting.has(rail.net)) add(rail, 0); // supplies that feed each other
  return found;
});

const wanted = ref('');
const copied = ref(false);
function showPins() {
  const reference = wanted.value.trim().split(' ')[0].toUpperCase();
  if (reference) void design.loadPins(reference);
}
async function copyPins() {
  const cell = (text: string) => (/[",\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text);
  const rows = [['Pin', 'Name', 'Kind', 'Net', 'Connected to'], ...pins.value.map(row => [row.pin, row.name, row.kind, row.net, row.to])];
  await navigator.clipboard.writeText(rows.map(row => row.map(cell).join(',')).join('\n'));
  copied.value = true;
  setTimeout(() => { copied.value = false; }, 2_000);
}
</script>

<template>
  <section>
    <p v-if="outdated.supplies" class="notice">The design changed after this. <button class="link" @click="design.loadSupplies()">Read it again</button></p>
    <template v-if="rails">
      <p v-if="!rails.length">No supplies were found.</p>
      <div v-else class="scroll">
        <table>
          <thead><tr><th>Supply</th><th>Made by</th><th>Used by</th><th>Capacitors</th></tr></thead>
          <tbody>
            <tr v-for="{ rail, depth } in tree" :key="rail.net">
              <td :style="{ paddingLeft: `${depth * 1.25}rem` }">
                <span v-if="depth" class="quiet" aria-hidden="true">└ </span>
                <button class="link" title="Show in KiCad" @click="design.show([], [rail.net])">{{ rail.net }}</button>
                <div v-if="rail.volts !== null" class="quiet" :title="rail.volts_from">{{ rail.volts_certain ? '' : 'about ' }}{{ rail.volts }} V</div>
              </td>
              <td>
                <div v-for="feed in rail.feeds" :key="feed.part" :title="feed.why">
                  <button class="link" @click="design.show([feed.part])">{{ feed.part }}</button> {{ feed.value }}
                  <span class="quiet">{{ feed.kind }}<template v-if="feed.from.length"> from {{ feed.from.join(', ') }}</template>{{ feed.certain && feed.from_certain ? '' : ', not certain' }}</span>
                </div>
                <div v-if="rail.connectors.length">
                  <span class="quiet">Connector</span>
                  <template v-for="part in rail.connectors" :key="part">{{ ' ' }}<button class="link" @click="design.show([part])">{{ part }}</button></template>
                </div>
                <span v-if="!rail.feeds.length && !rail.connectors.length">No source found</span>
              </td>
              <td>
                <template v-for="load in rail.loads" :key="load.part">
                  <button class="link" :title="`Pins ${load.pins.join(', ')}`" @click="design.show([load.part])">{{ load.part }}</button>{{ ' ' }}
                </template>
                <span v-if="!rail.loads.length" class="quiet">nothing</span>
              </td>
              <td :title="rail.capacitors.join(', ')">{{ rail.capacitors.length ? rail.capacitance_text : 'none' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>

    <h3 class="second">Pins of a part</h3>
    <form class="row" @submit.prevent="showPins">
      <input v-model="wanted" class="field" list="design-parts" aria-label="Part" placeholder="U1" />
      <datalist id="design-parts"><option v-for="part in parts" :key="part.reference" :value="part.reference">{{ part.value }}</option></datalist>
      <button class="button" :disabled="busy || !wanted.trim()">Show pins</button>
      <button v-if="pins.length" type="button" class="button" @click="copyPins">{{ copied ? 'Copied' : 'Copy as CSV' }}</button>
    </form>
    <div v-if="pins.length" class="scroll">
      <table :aria-label="`Pins of ${pinoutOf}`">
        <thead><tr><th>{{ pinoutOf }}</th><th>Name</th><th>Kind</th><th>Net</th><th>Connected to</th></tr></thead>
        <tbody>
          <tr v-for="row in pins" :key="row.pin">
            <td>{{ row.pin }}</td><td>{{ row.name }}</td><td class="quiet">{{ row.kind }}</td>
            <td><button v-if="row.net" class="link" title="Show in KiCad" @click="design.show([], [row.net])">{{ row.net }}</button></td>
            <td>{{ row.to }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<style scoped src="./design.css"></style>
<style scoped>
.second {
  margin: 1rem 0 0;
}
</style>
