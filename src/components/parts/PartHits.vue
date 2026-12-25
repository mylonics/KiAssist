<script setup lang="ts">
/** What was found, by where it is: here, in KiCad's libraries, at JLCPCB, on other sites. */
import { computed } from 'vue';
import { useObserved } from '../../composables/useObserved';
import { partsPage } from '../../composables/usePartsPage';
import { useWindow } from '../../composables/useWindow';
import { backend } from '../../shared/backend';
import { count, listed, money } from '../../shared/partWork';
import type { FoundPart, PartInBrief } from '../../types/backend';

const page = useObserved(partsPage);
const { ask } = useWindow();

const own = computed(() => page.value.own);
const found = computed(() => page.value.catalogue?.found ?? []);
const notes = computed(() => [...new Set([...(own.value?.notes ?? []), ...(page.value.catalogue?.notes ?? [])])]);
const looking = computed(() => Boolean(page.value.searched) && !own.value);

const nameOf = (libId: string) => libId.slice(libId.indexOf(':') + 1);
const notSaid = (names: string[]) => `Its entry does not say: ${names.join(', ')}`;
const has = (one: { has_symbol: boolean; has_footprint: boolean; has_model: boolean }) => [
  one.has_symbol && 'symbol', one.has_footprint && 'footprint', one.has_model && '3D',
].filter(Boolean).join(', ');
const lacks = (part: PartInBrief) => (part.missing.length ? `no ${part.missing.join(', no ')}` : 'complete');
const about = (part: FoundPart) => [part.manufacturer, part.package].filter(Boolean).join(', ');

function askAssistant() {
  const { searched, maxPrice, quantity } = page.value;
  const price = maxPrice ? ` One may cost at most ${maxPrice} USD.` : '';
  ask(`Find a part for me: ${searched}.${price}${quantity > 1 ? ` I need ${quantity} of them.` : ''}`);
}
const show = (references: string[]) => void backend.show_in_kicad(references).catch(() => null);
</script>

<template>
  <div aria-label="What was found" role="region">
    <template v-if="page.files.length || page.fileProblems.length">
      <h4>{{ page.files.length ? `${count(page.files.length, 'part')} from your files` : 'Your files' }}</h4>
      <button
        v-for="part in page.files" :key="part.id" type="button" class="hit" :aria-current="page.part?.id === part.id"
        :disabled="page.busy && !page.opening" @click="partsPage.openFile(part.id)"
      >
        <b>{{ part.name }}</b><span>{{ lacks(part) }}</span><span class="wide">{{ part.source }}</span>
      </button>
      <p v-for="problem in page.fileProblems" :key="problem" class="note problem" role="alert">{{ problem }}</p>
      <p v-if="page.files.length > 1" class="note quiet">Each file stays its own part. Open one to join it with another.</p>
    </template>

    <template v-if="page.searched">
      <h4>In this design and your libraries</h4>
      <p v-if="looking" class="note quiet">Looking…</p>
      <template v-else>
        <button
          v-for="one in own?.in_design" :key="one.references.join()" type="button" class="hit" title="Show it in KiCad"
          @click="show(one.references)"
        >
          <b>{{ listed(one.references) }}</b><span>in the design</span>
          <span class="wide">{{ [one.mpn || one.value, nameOf(one.footprint)].filter(Boolean).join(', ') }}</span>
          <span v-if="one.not_said.length" class="wide">{{ notSaid(one.not_said) }}</span>
        </button>
        <button
          v-for="one in own?.in_libraries" :key="one.lib_id" type="button" class="hit" :disabled="page.busy && !page.opening"
          :aria-current="page.shown === `library:${one.lib_id}`" @click="partsPage.openLibraryPart(one.lib_id)"
        >
          <b>{{ one.lib_id }}</b><span />
          <span class="wide">{{ one.description }}</span>
          <span v-if="one.not_said.length" class="wide">{{ notSaid(one.not_said) }}</span>
        </button>
        <p v-if="!own?.in_design.length && !own?.in_libraries.length" class="note quiet">No such part.</p>
      </template>

      <template v-if="own?.simple.length">
        <h4>With your symbol and KiCad’s footprint</h4>
        <button
          v-for="one in own.simple" :key="one.text" type="button" class="hit" :disabled="page.busy && !page.opening"
          :aria-current="page.shown === `simple:${one.text}`" @click="partsPage.openSimple(one)"
        >
          <b>{{ one.text }}</b><span />
          <span class="wide">{{ one.symbol }}{{ one.footprint ? ` with ${nameOf(one.footprint)}` : ', no footprint yet' }}</span>
        </button>
      </template>

      <template v-if="own?.in_kicad.length">
        <h4>KiCad’s libraries</h4>
        <button
          v-for="one in own.in_kicad" :key="one.lib_id" type="button" class="hit" :disabled="page.busy && !page.opening"
          :aria-current="page.shown === `library:${one.lib_id}`" @click="partsPage.openLibraryPart(one.lib_id)"
        >
          <b>{{ one.lib_id }}</b><span />
          <span class="wide">{{ one.footprint ? one.description : `${one.description || 'Symbol'}. You choose the footprint` }}</span>
        </button>
      </template>

      <div v-if="page.searching || page.catalogue || page.catalogueProblem" class="head">
        <h4>JLCPCB</h4>
        <button v-if="found.length > 1" type="button" class="link" @click="partsPage.compare(!page.comparing)">
          {{ page.comparing ? 'Stop comparing' : 'Compare them' }}
        </button>
      </div>
      <p v-if="page.searching" class="note quiet row">
        <span role="status">{{ page.searchStage || 'Asking JLCPCB' }}…</span>
        <button type="button" class="link" @click="partsPage.stop()">Stop</button>
      </p>
      <p v-if="page.catalogueProblem" class="note problem" role="alert">{{ page.catalogueProblem }}</p>
      <button
        v-for="part in found" :key="part.lcsc" type="button" class="hit" :disabled="page.busy && !page.opening"
        :aria-current="page.shown === `catalogue:${part.lcsc}`" @click="partsPage.openOffer(part)"
      >
        <b>{{ part.mpn }}</b><span>{{ part.unit_price === null ? 'no price' : money(part.unit_price) }}</span>
        <span>{{ about(part) }}</span>
        <span :class="{ bad: !part.stock }" :title="part.basic ? 'A basic part is always on JLCPCB’s machines, so there is no extra fee for assembly' : undefined">
          {{ part.basic ? 'basic, ' : '' }}{{ part.stock ? `${part.stock.toLocaleString()} in stock` : 'not in stock' }}
        </span>
        <span v-if="part.not_said.length" class="wide warn">{{ notSaid(part.not_said) }}</span>
      </button>
      <p v-if="page.catalogue && !found.length" class="note quiet">Nothing found.</p>
      <p v-for="note in notes" :key="note" class="note quiet">{{ note }}</p>

      <template v-if="page.sites.length">
        <h4>CAD files on other sites</h4>
        <a v-for="site in page.sites" :key="site.url" class="hit" :href="site.url" target="_blank" rel="noopener">
          <b>{{ site.site }}</b><span>opens the site</span>
          <span class="wide">{{ has(site) || 'Symbol and footprint' }}. Drop the downloaded file here</span>
        </a>
      </template>

      <p v-if="!page.searching && !looking" class="note"><button type="button" class="link" @click="askAssistant">Ask the assistant to choose one</button></p>
    </template>
  </div>
</template>

<style scoped>
h4 {
  padding: 10px 16px 4px;
}
.head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  padding-inline-end: 16px;
}
.head .link {
  font-size: 12px;
}
.hit {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 0 10px;
  width: 100%;
  padding: 7px 16px 7px 13px;
  border: 0;
  border-inline-start: 3px solid transparent;
  border-radius: 0;
  color: inherit;
  text-align: start;
  text-decoration: none;
  overflow-wrap: anywhere;
}
.hit:hover:not(:disabled) {
  background: var(--raised);
}
.hit:disabled {
  opacity: 1;
}
.hit[aria-current='true'] {
  border-inline-start-color: var(--accent);
  background: var(--tint);
}
.hit:focus-visible {
  outline-offset: -2px;
}
.hit span {
  color: var(--muted);
  font-size: 12px;
}
.hit span:nth-child(2),
.hit span:nth-child(4) {
  text-align: end;
}
.hit .wide {
  grid-column: 1 / -1;
  text-align: start;
}
.hit .warn {
  color: var(--warn);
}
.hit .bad {
  color: var(--bad);
}
.note {
  padding: 2px 16px 6px;
  overflow-wrap: anywhere;
}
</style>
