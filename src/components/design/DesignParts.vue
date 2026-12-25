<script setup lang="ts">
/** The parts to buy, with stock and price when the user asks for them. */
import { computed, onMounted } from 'vue';
import type { BomLine, PartChoice } from '../../types/backend';
import { useDesign } from '../../composables/useDesign';
import { partsPage } from '../../composables/usePartsPage';
import { useWindow } from '../../composables/useWindow';
import { someOf } from '../../shared/partWork';

const { page } = useWindow();
const design = useDesign();
const { bom, boards, busy, outdated, savedAs, written } = design;
onMounted(() => { if ((!bom.value || outdated.parts) && !busy.value) void design.loadBom(Boolean(bom.value?.cost)); });

const changed = computed(() => bom.value !== null && bom.value.boards !== boards.value);
const money = (amount: number) => amount.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: amount < 0.1 ? 4 : 2 });

const isOpen = (line: BomLine) => !line.mpn && !line.lcsc;
const open = computed(() => bom.value?.lines.filter(isOpen) ?? []);
/** Parts that a line could get, the one that the design uses already first. */
const choices = (line: BomLine) => [
  ...(line.twin ? [{ ...line.twin, about: `as ${someOf(line.twin.references)}` }] : []),
  ...(line.suggestions ?? []).filter(one => one.mpn !== line.twin?.mpn).map(one => ({ ...one, about: `${one.manufacturer}, ${one.stock.toLocaleString()} in stock` })),
].map(({ mpn, manufacturer, lcsc, about }) => ({ mpn, manufacturer, lcsc, about }));
const first = computed<PartChoice[]>(() => open.value.flatMap((line) => {
  const [best] = choices(line);
  return best ? [{ references: line.references, mpn: best.mpn, manufacturer: best.manufacturer, lcsc: best.lcsc }] : [];
}));
function find(line: BomLine) {
  page.value = 'parts';
  void partsPage.findFor(line.references);
}
</script>

<template>
  <section class="stack">
    <form class="row" @submit.prevent="design.loadBom(Boolean(bom?.cost))">
      <label class="row">Boards <input v-model.number="boards" class="field short" type="number" min="1" max="100000" required></label>
      <button v-if="changed || outdated.parts" class="primary" :disabled="busy">Update</button>
      <button
        type="button" :disabled="busy || !boards"
        title="Only part numbers are sent, or value and size such as “100nF 0402”."
        @click="design.loadBom(true)"
      >Look up stock and prices at JLCPCB</button>
    </form>
    <p v-if="outdated.parts && bom" class="warning">The design changed after this list was made.</p>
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
        <p v-if="written" class="done" role="status">
          <b>{{ someOf(written.references) }} {{ written.references.length > 1 ? 'have' : 'has' }} a part number now.</b>
          <button type="button" class="link" :disabled="busy" @click="design.takeBackParts()">Undo</button>
        </p>
        <div v-if="open.length" class="row warning">
          <span>{{ open.length }} of {{ bom.lines.length }} {{ bom.lines.length === 1 ? 'kind' : 'kinds' }} {{ open.length === 1 ? 'has' : 'have' }} no part number, which an order needs.</span>
          <button
            v-if="first.length > 1" type="button" :disabled="busy" title="Writes the part that is listed first in each row into the schematic. One Undo takes all of it back"
            @click="design.useParts(first)"
          >Use the first choice for {{ first.length === open.length ? 'all' : '' }} {{ first.length }}</button>
        </div>
        <details v-if="bom.missing_besides_numbers.length" class="warning" :open="bom.missing_besides_numbers.length < 4">
          <summary>Also missing for an order ({{ bom.missing_besides_numbers.length }})</summary>
          <ul class="lines"><li v-for="line in bom.missing_besides_numbers" :key="line">{{ line }}</li></ul>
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
                <td><button type="button" class="link names" :title="line.references.join(', ')" @click="design.show(line.references)">{{ someOf(line.references) }}</button></td>
                <td>{{ line.value }}<div class="quiet">{{ line.footprint.split(':').pop() }}</div></td>
                <td>
                  <a v-if="line.offer?.url" :href="line.offer.url" target="_blank" rel="noopener">{{ line.mpn || line.offer.mpn }}</a>
                  <template v-else>{{ line.mpn || line.lcsc || '' }}</template>
                  <div v-if="line.manufacturer" class="quiet">{{ line.manufacturer }}</div>
                  <template v-if="isOpen(line)">
                    <div v-for="choice in choices(line)" :key="choice.mpn || choice.lcsc" class="row choice">
                      <span>{{ choice.mpn || choice.lcsc }} <span class="quiet">{{ choice.about }}</span></span>
                      <button type="button" :disabled="busy" @click="design.useParts([{ ...choice, references: line.references }])">Use it</button>
                    </div>
                    <button type="button" class="link" @click="find(line)">Find {{ choices(line).length ? 'another one' : 'a part' }}</button>
                  </template>
                  <div v-else-if="line.note" class="quiet">{{ line.note }}</div>
                </td>
                <td class="number">{{ line.needed.toLocaleString() }}</td>
                <template v-if="bom.cost">
                  <td :class="['number', { bad: line.offer && !line.offer.enough_stock }]">{{ line.offer ? line.offer.stock.toLocaleString() : '' }}</td>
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
        <button type="button" :disabled="busy" @click="design.saveBom('general')">Save as CSV</button>
        <button type="button" :disabled="busy" @click="design.saveBom('jlcpcb')">Save for JLCPCB</button>
        <span v-if="savedAs" class="quiet" role="status" :title="savedAs">Saved as {{ savedAs.split(/[\\/]/).pop() }} in the project's folder</span>
      </div>
    </template>
  </section>
</template>

<style scoped>
.choice {
  justify-content: space-between;
  margin-bottom: 4px;
}
.done {
  display: flex;
  gap: 12px;
  padding: 7px 10px;
  border-radius: 8px;
  background: var(--tint);
}
.row.warning > span {
  flex: 1;
}
</style>
