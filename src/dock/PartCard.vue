<script setup lang="ts">
/** A part that was fetched: its symbol, its footprint, and what is known about it. */
import { computed, onMounted, ref } from 'vue';
import { useObserved } from '../composables/useObserved';
import { count, money, pinsAndPads, unitName } from '../shared/partWork';
import type { LoadedPart } from '../types/backend';
import { parts } from './parts';

const props = defineProps<{ part: LoadedPart }>();

const page = useObserved(parts);
const maker = computed(() => (
  [page.value.offer?.manufacturer || props.part.manufacturer, page.value.offer?.package || props.part.package].filter(Boolean).join(', ')
));
/** What else the search has found. */
const others = computed(() => (page.value.found?.found.length ?? 0) - (page.value.offer ? 1 : 0));

const unit = ref(0);
const symbol = computed(() => props.part.symbol_pictures[Math.min(unit.value, props.part.symbol_pictures.length - 1)]);

const top = ref<HTMLElement | null>(null);
// It takes the place of a list that may be scrolled.
onMounted(() => top.value?.scrollIntoView({ block: 'nearest' }));
</script>

<template>
  <div ref="top" class="split">
    <div>
      <h3>{{ part.name }}</h3>
      <p class="quiet">{{ maker }}</p>
    </div>
    <span v-if="page.offer && page.offer.unit_price !== null" class="quiet">{{ money(page.offer.unit_price) }}</span>
  </div>
  <div v-if="symbol || part.footprint_picture">
    <div class="views">
      <img v-if="symbol" class="paper" :src="symbol" :alt="`Symbol of ${part.name}`">
      <img v-if="part.footprint_picture" class="copper" :src="part.footprint_picture" :alt="`Footprint of ${part.name}`">
    </div>
    <div v-if="part.symbol_pictures.length > 1" class="units" role="group" aria-label="Unit of the symbol">
      <button v-for="(_, index) in part.symbol_pictures" :key="index" type="button" :aria-pressed="index === unit" @click="unit = index">{{ unitName(index) }}</button>
    </div>
  </div>
  <p v-if="part.mismatch" class="problem">{{ part.mismatch }}</p>
  <ul v-else class="facts">
    <li v-if="part.has_symbol && part.has_footprint" class="has">{{ pinsAndPads(part) }}</li>
    <li v-if="!part.has_footprint" class="quiet">No footprint</li>
    <li :class="part.has_model ? 'has' : 'quiet'">{{ part.has_model ? '3D model' : 'No 3D model' }}</li>
  </ul>
  <p v-for="warning in part.warnings" :key="warning" class="warning">{{ warning }}</p>
  <p v-if="part.description">{{ part.description }}</p>
  <p v-if="/^https?:/.test(part.datasheet)"><a :href="part.datasheet" target="_blank" rel="noreferrer">Datasheet</a></p>
  <p v-if="others > 0"><button type="button" class="link" :disabled="page.busy" @click="parts.close()">{{ count(others, 'other part') }}</button></p>
</template>
