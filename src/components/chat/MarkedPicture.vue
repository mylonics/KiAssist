<script setup lang="ts">
/** A drawing of a sheet or board with the changes marked. */
import { computed } from 'vue';
import type { DraftPicture } from '../../types/backend';

const props = defineProps<{
  picture: DraftPicture; label: string;
  /** The whole page, and not only what changes. */
  whole?: boolean;
  /** What to show instead: x, y, width and height in millimetres. */
  box?: [number, number, number, number];
  /** Without the marks. */
  plain?: boolean;
}>();

const viewBox = computed(() => {
  const { width, height, view } = props.picture;
  return (props.box ?? (props.whole ? [0, 0, width, height] : view)).join(' ');
});
</script>

<template>
  <svg :class="{ copper: picture.board }" :viewBox="viewBox" role="img" :aria-label="label">
    <image :href="picture.image" x="0" y="0" :width="picture.width" :height="picture.height" />
    <rect
      v-for="(mark, index) in plain ? [] : picture.marks" :key="index" :class="['mark', mark.kind]"
      :x="mark.x" :y="mark.y" :width="mark.width" :height="mark.height" rx="0.5" vector-effect="non-scaling-stroke"
    />
    <slot />
  </svg>
</template>
