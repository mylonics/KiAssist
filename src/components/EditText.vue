<script setup lang="ts">
/** A text that becomes a box to write in when it is clicked. */
import { nextTick, ref } from 'vue';

const props = defineProps<{ value: string; label: string; disabled?: boolean; empty?: string }>();
const emit = defineEmits<{ save: [text: string] }>();

const editing = ref(false);
const text = ref('');
const box = ref<HTMLInputElement | null>(null);

async function edit() {
  text.value = props.value;
  editing.value = true;
  await nextTick();
  box.value?.select();
}
function finish(save: boolean) {
  if (!editing.value) return;
  editing.value = false;
  if (save && text.value.trim() !== props.value) emit('save', text.value.trim());
}
defineExpose({ edit });
</script>

<template>
  <input
    v-if="editing" ref="box" v-model="text" class="field" :aria-label="label"
    @keydown.enter.prevent="finish(true)" @keydown.esc.stop="finish(false)" @blur="finish(true)"
  >
  <button v-else type="button" class="value" :disabled="disabled" :title="`${value || 'Nothing'}. Click to change it`" :aria-label="`${label}: ${value || 'nothing'}. Change`" @click="edit">
    <template v-if="value">{{ value }}</template><span v-else class="quiet">{{ empty || 'none' }}</span>
  </button>
</template>

<style scoped>
.value {
  min-width: 24px;
  max-width: 100%;
  padding: 0 4px;
  margin-inline-start: -5px;
  overflow: hidden;
  border-color: transparent;
  border-radius: 4px;
  background: none;
  text-align: start;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.value:hover:not(:disabled) {
  border-color: var(--line);
}
.value:disabled {
  opacity: 1;
}
.field {
  margin-block: -4px;
  padding-block: 3px;
}
</style>
