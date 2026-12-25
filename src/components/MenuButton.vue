<script setup lang="ts">
/** A button that opens a short list of further actions. */
import { onBeforeUnmount, onMounted, ref } from 'vue';

defineProps<{ label: string; /** Opens upwards. */ up?: boolean; disabled?: boolean }>();

const open = ref(false);
const area = ref<HTMLElement | null>(null);
const close = () => { open.value = false; };
const closeOutside = (event: Event) => { if (!area.value?.contains(event.target as Node)) close(); };
onMounted(() => document.addEventListener('pointerdown', closeOutside));
onBeforeUnmount(() => document.removeEventListener('pointerdown', closeOutside));
</script>

<template>
  <span ref="area" class="menu-button" @keydown.esc.stop="close">
    <button type="button" aria-haspopup="true" :aria-expanded="open" :disabled="disabled" @click="open = !open">
      {{ label }} <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 6.5l4 4 4-4" /></svg>
    </button>
    <span v-if="open" :class="['menu', { up }]" @click="close"><slot /></span>
  </span>
</template>

<style scoped>
.menu-button {
  position: relative;
  display: inline-block;
}
.menu-button > button {
  display: inline-flex;
  gap: 4px;
  align-items: center;
  padding-inline-end: 7px;
}
svg {
  width: 14px;
  height: 14px;
  fill: none;
  stroke: currentcolor;
  stroke-width: 1.5;
}
.menu {
  position: absolute;
  z-index: 20;
  inset: calc(100% + 4px) 0 auto auto;
  display: grid;
  width: max-content;
  max-width: min(320px, 100vw - 48px);
  padding: 5px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--bg);
  box-shadow: 0 6px 24px rgb(0 0 0 / 0.18);
}
.menu.up {
  inset: auto 0 calc(100% + 4px) auto;
}
.menu :slotted(button) {
  padding: 6px 9px;
  border: 0;
  text-align: start;
}
</style>
