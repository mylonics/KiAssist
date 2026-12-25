<script setup lang="ts">
/** Another symbol or footprint for the part: its own one, those that came with it, or one of the libraries. */
import { useObserved } from '../../composables/useObserved';
import { partsPage } from '../../composables/usePartsPage';
import LibrarySearch from './LibrarySearch.vue';

const props = defineProps<{ kind: 'symbol' | 'footprint'; words: string }>();
const emit = defineEmits<{ close: [] }>();

const page = useObserved(partsPage);

async function choose(link: string) {
  const done = props.kind === 'symbol' ? await partsPage.chooseSymbol(link) : await partsPage.chooseFootprint(link);
  if (done) emit('close');
}
</script>

<template>
  <section class="chooser" :aria-label="`Another ${kind}`" @keydown.esc="emit('close')">
    <div class="row">
      <h3>Another {{ kind }}</h3>
      <button type="button" class="link push" @click="emit('close')">Close</button>
    </div>
    <template v-if="page.part">
      <div v-if="kind === 'footprint' && page.part.footprints.length" class="row wrap">
        <span class="quiet">Came with it:</span>
        <button v-for="name in page.part.footprints" :key="name" type="button" :disabled="page.busy" @click="choose(name)">{{ name }}</button>
      </div>
      <p v-if="kind === 'symbol' ? page.part.own_symbol : page.part.own_footprint">
        <button type="button" class="link" :disabled="page.busy" @click="choose('')">
          Take the one from {{ kind === 'symbol' ? page.part.own_symbol : page.part.own_footprint }} again
        </button>
      </p>
    </template>
    <LibrarySearch :kind="kind" :words="words" :disabled="page.busy" @choose="choose" />
  </section>
</template>

<style scoped>
.chooser {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--accent);
  border-radius: 8px;
}
.wrap {
  flex-wrap: wrap;
}
</style>
