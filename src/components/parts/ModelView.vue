<script setup lang="ts">
/** The 3D model of a part on its footprint.  Drag it to look at it from another side. */
import { onBeforeUnmount, onMounted, ref, watch } from 'vue';
import type { PartModel, Point3 } from '../../types/backend';
import type { ModelScene } from './modelScene';

const props = defineProps<{ model: PartModel; name: string; canZoom?: boolean; offset?: Point3; rotate?: Point3 }>();

const area = ref<HTMLElement | null>(null);
const problem = ref('');
const reading = ref(true);
let scene: ModelScene | null = null;
let closed = false;

function place() {
  const { offset, rotate, scale } = props.model;
  scene?.place(props.offset ?? offset ?? [0, 0, 0], props.rotate ?? rotate ?? [0, 0, 0], scale ?? [1, 1, 1]);
}

async function show() {
  reading.value = true;
  problem.value = '';
  try {
    const { ModelScene } = await import('./modelScene'); // it is large, and most pages do without it
    if (closed || !area.value) return;
    scene ??= new ModelScene(area.value, Boolean(props.canZoom));
    place();
    await scene.show(props.model.step ?? '', props.model.footprint ?? '');
  } catch (reason) {
    problem.value = reason instanceof Error ? reason.message : String(reason);
  } finally {
    reading.value = false;
  }
}

onMounted(show);
watch(() => props.model, show);
watch(() => [props.offset, props.rotate], place, { deep: true });
onBeforeUnmount(() => {
  closed = true;
  scene?.dispose();
});
defineExpose({ fit: () => scene?.fit() });
</script>

<template>
  <div class="model">
    <div ref="area" class="area" role="img" :aria-label="`3D model of ${name}`" />
    <p v-if="reading || problem" :class="['note', problem ? 'problem' : 'quiet']">{{ problem || 'Reading the 3D model…' }}</p>
  </div>
</template>

<style scoped>
.model,
.area {
  position: relative;
  width: 100%;
  height: 100%;
}
.area {
  position: absolute;
  inset: 0;
  overflow: hidden;
  background: var(--raised);
  cursor: grab;
}
.area:active {
  cursor: grabbing;
}
.note {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  padding: 8px;
  text-align: center;
  pointer-events: none;
}
</style>
