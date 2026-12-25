<script setup lang="ts">
/** The library has a part of this name: both side by side, and one question for symbol, footprint and 3D model together. */
import { computed } from 'vue';
import { useObserved } from '../../composables/useObserved';
import { partsPage } from '../../composables/usePartsPage';
import { listed } from '../../shared/partWork';
import type { ExistingPart } from '../../types/backend';

const page = useObserved(partsPage);
const there = computed(() => page.value.comparison);
const library = computed(() => there.value?.there.split(':')[0] ?? '');
const choices = computed(() => {
  const { adds, same_pins: samePins } = there.value!;
  const name = page.value.part?.name ?? '';
  const all: { id: ExistingPart; name: string; about: string }[] = [{ id: 'use', name: 'Use yours', about: 'as it is' }];
  if (adds.length) all.push({ id: 'update', name: 'Update yours', about: `with ${listed(adds.map(what => `the ${what}`))}. Its pins stay as they are` });
  all.push(
    { id: 'replace', name: 'Replace yours', about: samePins ? 'with all of this one' : 'with all of this one. Designs that use it get other pins when their symbols are updated' },
    { id: 'both', name: 'Keep both', about: `This one gets a number behind its name, ${name}_2, and its own footprint` },
  );
  return all;
});
</script>

<template>
  <section v-if="there" class="ask" aria-label="The part exists">
    <h3>{{ library }} already has {{ there.there.slice(library.length + 1) }}</h3>
    <table>
      <thead><tr><td /><th scope="col">Yours</th><th scope="col">This one</th></tr></thead>
      <tbody>
        <tr v-for="row in there.rows" :key="row.what">
          <th scope="row">{{ row.what }}</th>
          <td :class="{ warn: row.problem }">{{ row.yours }}</td>
          <td>{{ row.this }}</td>
        </tr>
      </tbody>
    </table>
    <fieldset>
      <legend class="quiet">What should happen with it?</legend>
      <label v-for="choice in choices" :key="choice.id" class="option">
        <input type="radio" name="existing" :value="choice.id" :checked="page.existing === choice.id" @change="partsPage.setExisting(choice.id)">
        <span><b>{{ choice.name }}</b> {{ choice.about }}</span>
      </label>
    </fieldset>
  </section>
</template>

<style scoped>
.ask {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--accent);
  border-radius: 8px;
}
table {
  width: 100%;
  table-layout: fixed;
}
th,
td {
  overflow-wrap: anywhere;
}
th[scope='row'] {
  font-weight: 400;
}
thead td {
  width: 128px;
}
legend {
  position: absolute;
  clip-path: inset(50%);
}
</style>
