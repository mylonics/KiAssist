<script setup lang="ts">
/** Finds a part by what it has to do: what the user has first, then JLCPCB's catalogue. */
import { computed, onMounted, ref, watch } from 'vue';
import type { FoundPart } from '../types/backend';
import type { ImportedComponent } from '../types/importer';
import { usePartSearch } from '../composables/usePartSearch';

const emit = defineEmits<{
  ask: [text: string];
  'component-imported': [component: ImportedComponent, warnings: string[]];
}>();
const {
  words, maxPrice, quantity, order, busy, canStop, stage, error, result, compared, search, load, showInKiCad, close, stop,
} = usePartSearch();

const input = ref<HTMLInputElement | null>(null);
onMounted(() => input.value?.focus());

const money = (amount: number) => amount.toLocaleString(undefined, {
  style: 'currency', currency: 'USD', maximumFractionDigits: amount < 0.1 ? 4 : 2,
});
const missing = (names: string[]) => `Its entry does not say: ${names.join(', ')}`;
const hasOwn = computed(() => Boolean(result.value && result.value.in_design.length + result.value.in_libraries.length));

/** The parts are shown side by side instead of as a list. */
const comparing = ref(false);
const chosen = computed(() => compared.value
  .map(lcsc => result.value?.found.find(part => part.lcsc === lcsc))
  .filter((part): part is FoundPart => Boolean(part)));
watch(result, () => { comparing.value = false; });
/** Every value of the chosen parts, and if they differ in it. */
const comparison = computed(() => {
  const names = [...new Set(chosen.value.flatMap(part => Object.keys(part.specs)))];
  const rows = [
    { name: 'Package', values: chosen.value.map(part => part.package) },
    { name: 'Price', values: chosen.value.map(part => (part.unit_price === null ? '' : money(part.unit_price))) },
    { name: 'In stock', values: chosen.value.map(part => part.stock.toLocaleString()) },
    ...names.map(name => ({ name, values: chosen.value.map(part => part.specs[name] ?? '') })),
  ];
  if (chosen.value.some(part => part.not_said.length)) {
    rows.unshift({ name: 'Does not say', values: chosen.value.map(part => part.not_said.join(', ')) });
  }
  return rows.map(row => ({ ...row, differs: new Set(row.values).size > 1 }));
});

function pick(part: FoundPart) {
  void load(part, (component, warnings) => emit('component-imported', component, warnings));
}

function askAssistant() {
  const price = maxPrice.value ? ` One may cost at most ${maxPrice.value} USD.` : '';
  const pieces = quantity.value > 1 ? ` I need ${quantity.value} of them.` : '';
  emit('ask', `Find a part for me: ${words.value.trim()}.${price}${pieces}`);
}

function use(libId: string) {
  emit('ask', `I want to use ${libId} from my library in this design. Draft it into the schematic, and ask me what it connects to if the design does not say.`);
}
</script>

<template>
  <div class="search">
    <header>
      <h2>Find a part</h2>
      <button class="button" @click="close">Back</button>
    </header>
    <div class="content">
      <form @submit.prevent="search">
        <div class="row">
          <input
            ref="input" v-model="words" class="field wide" type="search" aria-label="What the part is and has to do"
            placeholder="LDO 3.3V 500mA SOT-23-5" required
          />
          <button class="button primary" :disabled="busy || !words.trim()">Search</button>
          <button
            type="button" class="button" :disabled="busy || !words.trim()"
            title="Describe it in your own words. The assistant searches, reads datasheets and recommends one."
            @click="askAssistant"
          >Ask the assistant</button>
        </div>
        <div class="row">
          <label>Up to <input v-model.number="maxPrice" class="field number" type="number" min="0.0001" step="any" placeholder="any" /> USD each</label>
          <label>for <input v-model.number="quantity" class="field number" type="number" min="1" step="1" required /> pieces</label>
          <label>
            First
            <select v-model="order" class="field">
              <option value="common">common parts</option>
              <option value="price">the cheapest</option>
            </select>
          </label>
        </div>
        <p class="quiet">Name the kind of part, then its values. Only these words are sent to JLCPCB.</p>
      </form>

      <p v-if="error" class="problem" role="alert">{{ error }}</p>
      <div v-if="busy" class="working">
        <span role="status">{{ stage || 'Searching' }}…</span>
        <button v-if="canStop" class="button small" @click="stop">Stop</button>
      </div>

      <template v-if="result">
        <section v-if="hasOwn">
          <h3>You already have</h3>
          <ul class="lines">
            <li v-for="part in result.in_design" :key="part.references[0]">
              <div class="row">
                <b>{{ part.mpn || part.value }}</b>
                <span>in this design as <button class="link" title="Show it in KiCad" @click="showInKiCad(part.references)">{{ part.references.join(', ') }}</button></span>
                <span class="quiet">{{ part.footprint.split(':').pop() }}</span>
              </div>
              <div v-if="part.not_said.length" class="quiet">{{ missing(part.not_said) }}</div>
            </li>
            <li v-for="part in result.in_libraries" :key="part.lib_id">
              <div class="row">
                <b>{{ part.lib_id }}</b> in your library
                <span class="quiet">{{ part.description }}</span>
                <button class="button small" @click="use(part.lib_id)">Use it</button>
              </div>
              <div v-if="part.not_said.length" class="quiet">{{ missing(part.not_said) }}</div>
            </li>
          </ul>
        </section>

        <p v-for="note in result.notes" :key="note" class="notice">{{ note }}</p>

        <section v-if="result.found.length">
          <div class="bar">
            <h3>From JLCPCB’s catalogue</h3>
            <button v-if="chosen.length > 1" class="button small" @click="comparing = !comparing">
              {{ comparing ? 'Back to the list' : `Compare ${chosen.length} parts` }}
            </button>
          </div>
          <div v-if="comparing && chosen.length > 1" class="scroll">
            <table>
              <thead>
                <tr>
                  <td></td>
                  <th v-for="part in chosen" :key="part.lcsc" scope="col">
                    {{ part.mpn }}
                    <div class="quiet">{{ part.manufacturer }}</div>
                    <button class="button small" :disabled="busy" @click="pick(part)">Preview and import</button>
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in comparison" :key="row.name" :class="{ same: !row.differs }">
                  <th scope="row">{{ row.name }}</th>
                  <td v-for="(value, index) in row.values" :key="chosen[index].lcsc">{{ value || '–' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <article v-for="part in result.found" v-else :key="part.lcsc">
            <div class="head">
              <div>
                <b>{{ part.mpn }}</b> <span class="quiet">{{ part.manufacturer }}, {{ part.package }}</span>
              </div>
              <div class="row">
                <span v-if="part.basic" class="quiet" title="Always on JLCPCB’s machines, so there is no extra fee for assembly">basic part</span>
                <span :class="part.stock ? 'quiet' : 'none'">{{ part.stock.toLocaleString() }} in stock</span>
                <b v-if="part.unit_price !== null">{{ money(part.unit_price) }}</b><span v-else class="quiet">no price</span>
              </div>
            </div>
            <p v-if="part.not_said.length" class="notice">{{ missing(part.not_said) }}. Check it in the datasheet.</p>
            <dl v-if="Object.keys(part.specs).length">
              <div v-for="(value, name) in part.specs" :key="name"><dt>{{ name }}</dt><dd>{{ value }}</dd></div>
            </dl>
            <p v-else class="quiet">{{ part.description }}</p>
            <div class="row">
              <button
                class="button" :disabled="busy" title="Shows the symbol, footprint and 3D model before anything is saved"
                @click="pick(part)"
              >Preview and import</button>
              <label><input v-model="compared" type="checkbox" :value="part.lcsc" /> Compare</label>
              <a v-if="part.datasheet" :href="part.datasheet" target="_blank" rel="noopener">Datasheet</a>
              <a v-if="part.url" :href="part.url" target="_blank" rel="noopener">{{ part.lcsc }} at LCSC</a>
            </div>
          </article>
        </section>
      </template>
    </div>
  </div>
</template>

<style scoped src="./design/design.css"></style>
<style scoped>
.search {
  display: flex;
  flex-direction: column;
  height: 100%;
  color: var(--text-primary);
}
header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 0.375rem 0.75rem;
  border-bottom: 1px solid var(--border-color);
  background: var(--bg-secondary);
}
h2 {
  font-size: 0.875rem;
}
.content {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 0.875rem;
  overflow-y: auto;
  padding: 1rem;
  font-size: 0.875rem;
  line-height: 1.45;
}
.content > * {
  flex-shrink: 0;
  width: 100%;
  max-width: 64rem;
}
form {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}
.working {
  position: sticky;
  top: -1rem;
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  padding: 0.5rem 0.75rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-secondary);
}
/* Stays in sight, so that parts from all over the list can be compared. */
.bar {
  position: sticky;
  top: -1rem;
  z-index: 1;
  display: flex;
  align-items: center;
  gap: 0.75rem;
  min-height: 2.25rem;
  background: var(--bg-secondary);
}
.bar h3 {
  margin: 0;
}
article {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  padding: 0.75rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-lg);
  background: var(--bg-primary);
}
.head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 0.125rem 1rem;
}
.none {
  color: #b91c1c;
  font-weight: 600;
}
dl {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(15rem, 1fr));
  gap: 0.125rem 1rem;
  margin: 0;
  font-size: 0.8125rem;
}
dl > div {
  display: flex;
  gap: 0.375rem;
  min-width: 0;
}
dt {
  flex-shrink: 0;
  max-width: 60%;
  color: var(--text-secondary);
}
dd {
  margin: 0;
  overflow-wrap: anywhere;
}
thead th {
  color: var(--text-primary);
}
tbody th {
  font-weight: 400;
  white-space: normal;
}
/* What is the same in all of them does not help to choose. */
.same {
  color: var(--text-secondary);
}
a {
  color: var(--accent-color);
}
@media (prefers-color-scheme: dark) {
  .none {
    color: #f87171;
  }
}
</style>
