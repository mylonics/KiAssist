<script setup lang="ts">
/** All that a simulation found: its curves, what it took for granted, and what it could not know. */
import { computed, ref } from 'vue';
import type { Simulation } from '../../types/backend';
import { chartsOf, simulationOf } from '../../shared/curves';
import CurveChart from './CurveChart.vue';

const props = defineProps<{ id: string }>();

const simulation = ref<Simulation | null>(null);
const problem = ref('');
simulationOf(props.id).then((found) => {
  simulation.value = found;
  if (!found) problem.value = 'This simulation is not kept any more. Ask for it again to see its curves.';
}, () => { problem.value = 'The simulation could not be read.'; });

const charts = computed(() => (simulation.value ? chartsOf(simulation.value) : []));
const notes = computed(() => {
  const { assumed = [], left_out: left = [], uncertain = [] } = simulation.value ?? {};
  return [{ title: 'Assumed', lines: assumed }, { title: 'Left out', lines: left }, { title: 'Uncertain', lines: uncertain }].filter(({ lines }) => lines.length);
});
</script>

<template>
  <div class="simulation">
    <p v-if="problem" class="problem" role="alert">{{ problem }}</p>
    <template v-else-if="simulation">
      <ul class="bullets"><li v-for="line in simulation.summary" :key="line">{{ line }}</li></ul>
      <CurveChart v-for="(chart, at) in charts" :key="at" :chart="chart" />
      <section v-for="{ title, lines } in notes" :key="title">
        <h3>{{ title }}</h3>
        <ul class="bullets"><li v-for="line in lines" :key="line">{{ line }}</li></ul>
      </section>
    </template>
    <p v-else class="quiet">The curves are loaded…</p>
  </div>
</template>

<style scoped>
.simulation {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  flex: 1;
  align-content: start;
  gap: 16px;
  min-height: 0;
  padding: 14px;
  overflow: hidden auto;
  overflow-wrap: anywhere;
}
</style>
