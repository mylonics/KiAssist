<script setup lang="ts">
/** Footprints that the selected parts could have instead of their own. */
import { computed, ref } from 'vue';
import { useBoard } from '../composables/useBoard';
import { useObserved } from '../composables/useObserved';
import { listed } from '../shared/partWork';
import type { OtherFootprints } from '../types/backend';

const props = defineProps<{ others: OtherFootprints }>();

const board = useObserved(useBoard());
const words = ref('');
const library = computed(() => props.others.footprint.slice(0, props.others.footprint.indexOf(':')));
const nameOf = (link: string) => link.slice(link.indexOf(':') + 1);
const compared = computed(() => [
  { link: props.others.footprint, label: 'Now' },
  ...(board.value.chosen ? [{ link: board.value.chosen, label: 'Then' }] : []),
]);
</script>

<template>
  <h3>Another footprint for {{ listed(others.references) }}</h3>
  <div class="compared">
    <figure v-for="{ link, label } in compared" :key="label">
      <img v-if="board.pictures[link]" class="copper" :src="board.pictures[link]" :alt="`Footprint ${nameOf(link)}`">
      <div v-else class="copper" />
      <figcaption><b>{{ label }}</b><br>{{ nameOf(link) }}</figcaption>
    </figure>
  </div>
  <form class="row" @submit.prevent="board.findOthers(others.references, words)">
    <input
      v-model="words" class="field" type="search" aria-label="Footprint to find" autocomplete="off" spellcheck="false"
      placeholder="Search all libraries, such as 0603"
    >
    <button>Find</button>
  </form>
  <p v-if="!others.found.length">No other footprint has the same pads.</p>
  <ul class="offers">
    <li v-for="one in others.found" :key="one.link">
      <button type="button" :aria-pressed="one.link === board.chosen" @click="board.choose(one.link)">
        <span>{{ one.name }}</span>
        <span v-if="one.library !== library" class="quiet">{{ one.library }}</span>
      </button>
    </li>
  </ul>
  <p class="quiet">These have the same pads. Whether the part fits is in its datasheet.</p>
</template>
