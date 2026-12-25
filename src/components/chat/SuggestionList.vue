<script setup lang="ts">
/** What can be picked after "@" or "/", above the message box.  The message box keeps the focus and moves through it. */
import { computed, nextTick, ref, watch } from 'vue';
import type { Suggestion } from '../../shared/suggest';

const props = defineProps<{ id: string; suggestions: Suggestion[]; at: number }>();
const emit = defineEmits<{ pick: [suggestion: Suggestion] }>();

const rows = computed(() => props.suggestions.map((suggestion, index) => ({
  ...suggestion, title: suggestion.group !== props.suggestions[index - 1]?.group ? suggestion.group : '',
})));
const list = ref<HTMLElement | null>(null);
watch(() => [props.at, props.suggestions], async () => {
  await nextTick();
  list.value?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
});
</script>

<template>
  <div :id="id" ref="list" class="suggestions" role="listbox" aria-label="To pick from">
    <template v-for="(row, index) in rows" :key="row.text">
      <p v-if="row.title" class="quiet">{{ row.title }}</p>
      <!-- A press would take the focus from the message box. -->
      <div :id="`${id}-${index}`" role="option" :aria-selected="index === at" @mousedown.prevent @click="emit('pick', suggestions[index])">
        <b>{{ row.name }}</b><span class="quiet">{{ row.about }}</span>
      </div>
    </template>
  </div>
</template>

<style scoped>
.suggestions {
  position: absolute;
  z-index: 3;
  inset: auto 0 calc(100% + 6px);
  max-height: 260px;
  padding: 4px;
  overflow: hidden auto;
  border: 1px solid var(--edge);
  border-radius: 10px;
  background: var(--bg);
  box-shadow: 0 4px 16px rgb(0 0 0 / 0.16);
}
p {
  padding: 4px 8px 2px;
  font-size: 12px;
}
[role='option'] {
  display: flex;
  gap: 8px;
  align-items: baseline;
  padding: 4px 8px;
  border-radius: 6px;
  cursor: pointer;
}
[role='option']:hover {
  background: var(--raised);
}
[role='option'][aria-selected='true'] {
  background: var(--tint);
}
b {
  flex: none;
  max-width: 60%;
  overflow-wrap: anywhere;
}
span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
