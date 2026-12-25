<script setup lang="ts">
/** The 3D model in large, and moving it on the footprint. */
import { computed, onMounted, reactive, ref } from 'vue';
import type { PartModel, Point3 } from '../../types/backend';
import ModelView from './ModelView.vue';

const props = defineProps<{ model: PartModel; name: string; save: (offset: Point3, rotate: Point3) => Promise<boolean> }>();
const emit = defineEmits<{ close: [] }>();

const AXES = ['X', 'Y', 'Z'];
const place = reactive<{ offset: Point3; rotate: Point3 }>({
  offset: [...(props.model.offset ?? [0, 0, 0])], rotate: [...(props.model.rotate ?? [0, 0, 0])],
});
const moved = computed(() => JSON.stringify([place.offset, place.rotate]) !== JSON.stringify([props.model.offset, props.model.rotate]));

const dialog = ref<HTMLDialogElement | null>(null);
const view = ref<InstanceType<typeof ModelView> | null>(null);
onMounted(() => dialog.value?.showModal());

function turn(axis: number) {
  place.rotate[axis] = (place.rotate[axis] + 90) % 360;
}
function set(what: 'offset' | 'rotate', axis: number, event: Event) {
  const number = Number((event.target as HTMLInputElement).value);
  if (Number.isFinite(number)) place[what][axis] = number;
}
async function save() {
  if (await props.save([...place.offset], [...place.rotate])) emit('close');
}
</script>

<template>
  <dialog ref="dialog" :aria-label="`3D model of ${name}`" @close="emit('close')" @click.self="dialog?.close()">
    <div class="inner">
      <header class="row">
        <h2>{{ name }}</h2>
        <button type="button" class="push" @click="view?.fit()">Show all</button>
        <button type="button" @click="dialog?.close()">Close</button>
      </header>
      <ModelView ref="view" class="view" can-zoom :model="model" :name="name" :offset="place.offset" :rotate="place.rotate" />
      <p class="quiet">Drag to turn it, scroll to zoom, and drag with the right button to move the view.</p>
      <form v-if="model.movable" class="place" @submit.prevent="save">
        <fieldset v-for="[what, name_, unit, step] in ([['offset', 'Position', 'mm', 0.1], ['rotate', 'Turned', '°', 1]] as const)" :key="what">
          <legend>{{ name_ }}, {{ unit }}</legend>
          <div class="row">
            <label v-for="(axis, index) in AXES" :key="axis">
              {{ axis }}
              <input class="field short" type="number" :step="step" :value="place[what][index]" @input="set(what, index, $event)">
              <button v-if="what === 'rotate'" type="button" :aria-label="`Turn by 90° around ${axis}`" title="Turn by 90°" @click="turn(index)">+90</button>
            </label>
          </div>
        </fieldset>
        <button class="primary" :disabled="!moved">Keep this position</button>
      </form>
      <p v-else class="quiet">The footprint is one of a library, so the 3D model is not moved from here.</p>
    </div>
  </dialog>
</template>

<style scoped>
.view {
  height: min(520px, calc(100vh - 260px));
  overflow: hidden;
  border-radius: 8px;
}
.place {
  display: flex;
  flex-wrap: wrap;
  gap: 12px 24px;
  align-items: end;
  justify-content: space-between;
}
label {
  display: flex;
  gap: 5px;
  align-items: center;
}
</style>
