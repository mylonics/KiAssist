<script setup lang="ts">
/** The parts to buy, with stock and price when the user asks for them. */
import { computed, onMounted } from 'vue';
import type { BomLine } from '../../types/backend';
import { useDesign } from '../../composables/useDesign';

const emit = defineEmits<{ ask: [text: string] }>();
const design = useDesign();
const { bom, boards, busy, outdated, savedAs } = design;
onMounted(() => { if (!bom.value && !busy.value) void design.loadBom(false); });

const changed = computed(() => bom.value !== null && bom.value.boards !== boards.value);
const money = (amount: number) => amount.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: amount < 0.1 ? 4 : 2 });
const names = (line: BomLine) => (line.references.length > 6
  ? `${line.references.slice(0, 5).join(', ')} and ${line.references.length - 5} more` : line.references.join(', '));

/** The user picks a suggested part; the assistant enters it as a draft. */
function choose(line: BomLine, suggestion: { mpn: string; lcsc: string; manufacturer: string }) {
  emit('ask', `Enter the part ${suggestion.manufacturer} ${suggestion.mpn} (LCSC ${suggestion.lcsc}) into ${line.references.join(', ')} as a draft. `
    + 'Use the fields that the other parts of this design use for part numbers. Change nothing else.');
}
</script>

<template>
  <section>
    <form class="row" @submit.prevent="design.loadBom(Boolean(bom?.cost))">
      <label>Boards <input v-model.number="boards" class="field number" type="number" min="1" max="100000" required /></label>
      <button v-if="changed || outdated.parts" class="button primary" :disabled="busy">Update</button>
      <button
        type="button" class="button" :disabled="busy || !boards"
        title="Only part numbers are sent, or value and size such as “100nF 0402”."
        @click="design.loadBom(true)"
      >Look up stock and prices at JLCPCB</button>
    </form>
    <p v-if="outdated.parts && bom" class="notice">The design changed after this list was made.</p>
    <template v-if="bom">
      <p v-if="!bom.lines.length">There are no parts to buy.</p>
      <template v-else>
        <p>
          <b>{{ bom.part_count }} {{ bom.part_count === 1 ? 'part' : 'parts' }}</b> of {{ bom.lines.length }} {{ bom.lines.length === 1 ? 'kind' : 'kinds' }} on each board.
          <template v-if="bom.cost">
            <template v-if="bom.cost.total">
              About {{ money(bom.cost.total) }} {{ bom.cost.currency }} for {{ bom.boards }} {{ bom.boards === 1 ? 'board' : 'boards' }}<template v-if="!bom.cost.complete">, without what has no price ({{ bom.cost.without_price.length }})</template>.
              <span class="quiet">{{ bom.cost.note }}</span>
            </template>
            <template v-else>JLCPCB has no price for any of them.</template>
          </template>
        </p>
        <details v-if="bom.missing.length" class="notice" :open="bom.missing.length < 4">
          <summary>Missing for an order ({{ bom.missing.length }})</summary>
          <ul class="lines"><li v-for="line in bom.missing" :key="line">{{ line }}</li></ul>
        </details>
        <div class="scroll">
          <table>
            <thead>
              <tr>
                <th>Parts</th><th>Value</th><th>Part number</th><th class="number">Needed</th>
                <template v-if="bom.cost"><th class="number">In stock</th><th class="number">Price</th></template>
              </tr>
            </thead>
            <tbody>
              <tr v-for="line in bom.lines" :key="line.references[0]">
                <td><button class="link names" :title="line.references.join(', ')" @click="design.show(line.references)">{{ names(line) }}</button></td>
                <td>{{ line.value }}<div class="quiet">{{ line.footprint.split(':').pop() }}</div></td>
                <td>
                  <a v-if="line.offer?.url" :href="line.offer.url" target="_blank" rel="noopener">{{ line.mpn || line.offer.mpn }}</a>
                  <template v-else>{{ line.mpn || line.lcsc || '' }}</template>
                  <div v-if="line.manufacturer" class="quiet">{{ line.manufacturer }}</div>
                  <div v-if="line.note" class="quiet">{{ line.note }}</div>
                  <div v-for="suggestion in line.suggestions" :key="suggestion.lcsc" class="row">
                    <span>{{ suggestion.mpn }} <span class="quiet">{{ suggestion.manufacturer }}, {{ suggestion.stock.toLocaleString() }} in stock</span></span>
                    <button class="button small" @click="choose(line, suggestion)">Use it</button>
                  </div>
                </td>
                <td class="number">{{ line.needed.toLocaleString() }}</td>
                <template v-if="bom.cost">
                  <td :class="['number', { short: line.offer && !line.offer.enough_stock }]">{{ line.offer ? line.offer.stock.toLocaleString() : '' }}</td>
                  <td class="number">{{ line.offer?.cost != null ? money(line.offer.cost) : '' }}</td>
                </template>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
      <details v-if="bom.not_placed.length">
        <summary>Not placed ({{ bom.not_placed.reduce((sum, line) => sum + line.quantity, 0) }})</summary>
        <ul class="lines"><li v-for="line in bom.not_placed" :key="line.references[0]">{{ line.references.join(', ') }} <span class="quiet">{{ line.value }}</span></li></ul>
      </details>
      <div v-if="bom.lines.length" class="row">
        <button class="button" :disabled="busy" @click="design.saveBom('general')">Save as CSV</button>
        <button class="button" :disabled="busy" @click="design.saveBom('jlcpcb')">Save for JLCPCB</button>
        <span v-if="savedAs" class="quiet" role="status" :title="savedAs">Saved as {{ savedAs.split(/[\\/]/).pop() }} in the project's folder</span>
      </div>
    </template>
  </section>
</template>

<style scoped src="./design.css"></style>
<style scoped>
.names {
  text-align: left;
}
.short {
  color: #b91c1c;
  font-weight: 600;
}
@media (prefers-color-scheme: dark) {
  .short {
    color: #f87171;
  }
}
a {
  color: var(--accent-color);
}
</style>
