<script setup lang="ts">
/** Who answers: every model that can be used right now. */
import { computed } from 'vue';
import { useProviders } from '../composables/useProviders';
import { useWindow } from '../composables/useWindow';

const { providers, selectedProvider, selectedModel, setProvider } = useProviders();
const { openSettings } = useWindow();

const MORE = '…';
const chosen = computed(() => JSON.stringify([selectedProvider.value, selectedModel.value]));
const groups = computed(() => providers.value
  .filter(one => one.ready || one.id === selectedProvider.value)
  .map(one => ({ ...one, models: one.models.filter(model => model.downloaded !== false || model.id === selectedModel.value) }))
  .filter(one => one.models.length));

function choose(event: Event) {
  const select = event.target as HTMLSelectElement;
  if (select.value === MORE) {
    select.value = chosen.value;
    openSettings('assistant');
  } else void setProvider(...JSON.parse(select.value) as [string, string]);
}
</script>

<template>
  <select :value="chosen" aria-label="Who answers" title="Who answers" @change="choose">
    <optgroup v-for="group in groups" :key="group.id" :label="group.name">
      <option v-for="model in group.models" :key="model.id" :value="JSON.stringify([group.id, model.id])">{{ model.name }}</option>
    </optgroup>
    <option :value="MORE">More in the settings…</option>
  </select>
</template>
