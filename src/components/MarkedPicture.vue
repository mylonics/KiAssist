<script setup lang="ts">
/** A drawing of a sheet or board with the changes marked. */
import { computed } from 'vue';
import type { DraftPicture } from '../types/backend';

const props = defineProps<{ picture: DraftPicture; whole?: boolean; label: string }>();

const viewBox = computed(() => {
  const { width, height, view } = props.picture;
  return (props.whole ? [0, 0, width, height] : view).join(' ');
});
</script>

<template>
  <svg :viewBox="viewBox" role="img" :aria-label="label">
    <image :href="picture.image" x="0" y="0" :width="picture.width" :height="picture.height" />
    <rect
      v-for="(mark, index) in picture.marks" :key="index" :class="mark.kind"
      :x="mark.x" :y="mark.y" :width="mark.width" :height="mark.height" rx="0.5" vector-effect="non-scaling-stroke"
    />
  </svg>
</template>

<style scoped>
svg {
  display: block;
  width: 100%;
  height: 16rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  background: #fff;
}
rect {
  fill: none;
  stroke-width: 2px;
}
rect.added {
  stroke: #15803d;
}
rect.changed {
  stroke: #b45309;
  stroke-dasharray: 6 3;
}
rect.removed {
  stroke: #b91c1c;
  stroke-dasharray: 2 3;
}
</style>
