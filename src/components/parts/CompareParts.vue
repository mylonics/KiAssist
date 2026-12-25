<script setup lang="ts">
/** The parts of the search side by side.  What differs stands out. */
import { computed, ref } from 'vue';
import { useObserved } from '../../composables/useObserved';
import { partsPage } from '../../composables/usePartsPage';
import { money } from '../../shared/partWork';

const page = useObserved(partsPage);
const all = computed(() => page.value.catalogue?.found ?? []);
/** Parts that the user does not want to see. */
const hidden = ref<string[]>([]);
const parts = computed(() => all.value.filter(part => !hidden.value.includes(part.lcsc)));

const rows = computed(() => {
  const names = [...new Set(parts.value.flatMap(part => Object.keys(part.specs)))];
  const made = [
    ...(parts.value.some(part => part.not_said.length) ? [{ name: 'Does not say', values: parts.value.map(part => part.not_said.join(', ')) }] : []),
    { name: 'Package', values: parts.value.map(part => part.package) },
    { name: 'Price', values: parts.value.map(part => (part.unit_price === null ? '' : money(part.unit_price))) },
    { name: 'In stock', values: parts.value.map(part => part.stock.toLocaleString()) },
    ...names.map(name => ({ name, values: parts.value.map(part => part.specs[name] ?? '') })),
  ];
  return made.map(row => ({ ...row, differs: new Set(row.values).size > 1 }));
});
</script>

<template>
  <div class="compare">
    <div class="row">
      <h2>{{ parts.length }} parts side by side</h2>
      <button v-if="hidden.length" type="button" class="link" @click="hidden = []">Show all {{ all.length }}</button>
      <button type="button" class="push" @click="partsPage.compare(false)">Close</button>
    </div>
    <p class="quiet">Values that are the same for all of them are grey.</p>
    <div class="scroll">
      <table>
        <thead>
          <tr>
            <td />
            <th v-for="part in parts" :key="part.lcsc" scope="col">
              <b>{{ part.mpn }}</b>
              <div>{{ part.manufacturer }}</div>
              <div class="row">
                <button type="button" :disabled="page.busy" @click="partsPage.openOffer(part)">Open</button>
                <button v-if="parts.length > 2" type="button" class="link" :aria-label="`Leave out ${part.mpn}`" @click="hidden.push(part.lcsc)">Leave out</button>
              </div>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rows" :key="row.name" :class="{ quiet: !row.differs }">
            <th scope="row">{{ row.name }}</th>
            <td v-for="(value, index) in row.values" :key="parts[index].lcsc">{{ value || '–' }}</td>
          </tr>
          <tr>
            <th scope="row">Datasheet</th>
            <td v-for="part in parts" :key="part.lcsc"><a v-if="part.datasheet" :href="part.datasheet" target="_blank" rel="noopener">Open</a></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<style scoped>
.compare {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 10px;
}
.scroll {
  overflow-x: auto;
}
thead th {
  min-width: 144px;
  font-weight: 400;
}
thead b {
  color: var(--ink);
}
thead .row {
  margin-top: 4px;
  white-space: nowrap;
}
</style>
