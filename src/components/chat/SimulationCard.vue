<script setup lang="ts">
/** The curves that a simulation drew, small.  All of them stand beside the chat. */
import { computed, ref } from 'vue';
import type { Simulation } from '../../types/backend';
import { useBeside } from '../../composables/useBeside';
import { chartsOf, simulationOf } from '../../shared/curves';
import CurveChart from '../beside/CurveChart.vue';

const props = defineProps<{ id: string; title: string }>();

const { possible, openCurves } = useBeside();
const simulation = ref<Simulation | null>(null);
/** Only the latest are kept. */
const gone = ref(false);
simulationOf(props.id).then((found) => {
  simulation.value = found;
  gone.value = !found;
}, () => { gone.value = true; });
const charts = computed(() => (simulation.value ? chartsOf(simulation.value) : []));
</script>

<template>
  <section v-if="charts.length" class="card" :aria-label="`Simulation: ${title}`">
    <CurveChart :chart="charts[0]" :height="170" />
    <div v-if="possible" class="row">
      <span class="quiet">{{ charts.length > 1 ? `The first of ${charts.length} charts` : 'Simulated, not measured' }}</span>
      <button type="button" @click="openCurves(id)">Enlarge</button>
    </div>
  </section>
  <p v-else-if="gone" class="quiet">The curves of “{{ title }}” are not kept any more.</p>
</template>

<style scoped>
.row .quiet {
  flex: 1;
}
</style>
