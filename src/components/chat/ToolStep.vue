<script setup lang="ts">
/** One tool call: what it does and what came of it.  The raw call is one click away. */
import { computed } from 'vue';
import type { StreamToolEntry } from '../../types/backend';
import WorkingText from './WorkingText.vue';

const props = defineProps<{ step: StreamToolEntry; since: number }>();

const label = computed(() => props.step.label.replace(/…$/, ''));
const state = computed(() => (props.step.running ? 'busy' : props.step.is_error ? 'failed' : ''));
</script>

<template>
  <details class="step">
    <summary>
      <i :class="['dot', state]" aria-hidden="true" />
      <span class="what"><WorkingText v-if="step.running" :label="label" :since="since" /><template v-else>{{ label }}</template></span>
      <span class="result">{{ step.running ? '' : step.result ?? (step.is_error ? 'It did not work' : '') }}</span>
    </summary>
    <p><code>{{ step.name }}</code><template v-if="!step.running"> in {{ step.duration_ms }} ms</template></p>
    <p v-if="step.is_error && step.result">{{ step.result }}</p>
    <pre v-if="Object.keys(step.arguments).length">{{ JSON.stringify(step.arguments, null, 2) }}</pre>
    <pre v-if="step.content_summary">{{ step.content_summary }}</pre>
  </details>
</template>
