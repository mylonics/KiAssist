<script setup lang="ts">
/** A picture to move around in: drag, scroll to zoom, or use the buttons.  A click tells where, while a place is picked. */
import { computed, ref, watch } from 'vue';
import MarkedPicture from '../components/chat/MarkedPicture.vue';
import type { DraftPicture, PictureComment } from '../types/backend';

type Box = [x: number, y: number, width: number, height: number];

const props = defineProps<{
  picture: DraftPicture; marks: boolean; picking: boolean;
  /** Those of all sheets, numbered as in their list. */
  comments: PictureComment[];
}>();
const emit = defineEmits<{ pick: [x: number, y: number] }>();

const box = ref<Box>(props.picture.view);
const area = ref<HTMLElement | null>(null);
let drag: { x: number; y: number; box: Box } | null = null;

const showChanges = () => { box.value = props.picture.view; };
const showPage = () => { box.value = [0, 0, props.picture.width, props.picture.height]; };
watch(() => [props.picture.title, ...props.picture.view].join(), showChanges);

const pins = computed(() => props.comments.map((comment, index) => ({ ...comment, number: index + 1 })).filter(({ title }) => title === props.picture.title));
const pinSize = computed(() => Math.max(box.value[2], box.value[3] * 1.4) * 0.013);

/** Millimetres of the drawing for one pixel of the screen. */
function scale([, , width, height]: Box): number {
  const rect = area.value!.getBoundingClientRect();
  return Math.max(width / rect.width, height / rect.height);
}

/** Make the drawing larger or smaller around a point of the screen, or its middle. */
function zoom(factor: number, at?: { x: number; y: number }) {
  const [x, y, width, height] = box.value;
  const size = Math.min(Math.max(width * factor, 5), props.picture.width * 3);
  const used = size / width;
  const rect = area.value!.getBoundingClientRect();
  const mm = scale(box.value);
  // The drawing is centred in the area.
  const px = x + width / 2 + (at ? (at.x - rect.left - rect.width / 2) * mm : 0);
  const py = y + height / 2 + (at ? (at.y - rect.top - rect.height / 2) * mm : 0);
  box.value = [px - (px - x) * used, py - (py - y) * used, size, height * used];
}
const onWheel = (event: WheelEvent) => zoom(Math.exp(Math.min(Math.max(event.deltaY, -60), 60) * 0.004), { x: event.clientX, y: event.clientY });

function onDown(event: PointerEvent) {
  if (event.button !== 0) return;
  area.value!.setPointerCapture(event.pointerId);
  drag = { x: event.clientX, y: event.clientY, box: box.value };
}
function onMove(event: PointerEvent) {
  if (!drag) return;
  const { x, y, box: from } = drag;
  const mm = scale(from);
  box.value = [from[0] - (event.clientX - x) * mm, from[1] - (event.clientY - y) * mm, from[2], from[3]];
}
function onUp(event: PointerEvent) {
  const from = drag;
  drag = null;
  if (!props.picking || !from || Math.hypot(event.clientX - from.x, event.clientY - from.y) > 4) return;
  const matrix = area.value!.querySelector('svg')!.getScreenCTM();
  if (!matrix) return;
  const { x, y } = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
  emit('pick', Math.round(x * 10) / 10, Math.round(y * 10) / 10);
}
</script>

<template>
  <div class="viewer">
    <div
      ref="area" :class="['viewer-area', { picking }]" @wheel.prevent="onWheel"
      @pointerdown="onDown" @pointermove="onMove" @pointerup="onUp" @pointercancel="drag = null"
    >
      <MarkedPicture :picture="picture" :box="box" :plain="!marks" :label="`${picture.title}${marks ? ', with the changes marked' : ''}`">
        <g v-for="pin in pins" :key="pin.number" class="pin" :transform="`translate(${pin.x} ${pin.y})`">
          <circle :r="pinSize" />
          <text :y="pinSize * 0.36" :font-size="pinSize * 1.1" text-anchor="middle">{{ pin.number }}</text>
        </g>
      </MarkedPicture>
    </div>
    <div class="viewer-tools">
      <slot />
      <span class="group">
        <button type="button" aria-label="Zoom in" @click="zoom(0.7)">+</button>
        <button type="button" aria-label="Zoom out" @click="zoom(1 / 0.7)">−</button>
        <button type="button" @click="showChanges">Changes</button>
        <button type="button" @click="showPage">Whole page</button>
      </span>
    </div>
  </div>
</template>
