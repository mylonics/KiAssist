<script setup lang="ts">
/** One tool call: what it does and what came of it.  The raw call is one click away. */
import { computed } from 'vue';
import type { StreamToolEntry } from '../../types/backend';
import { useBeside } from '../../composables/useBeside';
import { lasting } from '../../shared/times';
import WorkingText from './WorkingText.vue';

const props = defineProps<{ step: StreamToolEntry }>();

const { possible, openStep } = useBeside();
const label = computed(() => props.step.label.replace(/…$/, ''));
const state = computed(() => (props.step.running ? 'busy' : props.step.is_error ? 'failed' : ''));
</script>

<template>
  <details class="step">
    <summary>
      <i :class="['dot', state]" aria-hidden="true" />
      <span v-if="step.running" class="what running">
        <WorkingText :label="label" :since="step.since ?? 0" /><span v-if="step.stage" class="stage">{{ step.stage }}</span>
      </span>
      <span v-else class="what">{{ label }}</span>
      <button v-if="step.shows && possible" type="button" class="link result" @click.prevent="openStep(step)">{{ step.result }}</button>
      <span v-else-if="!step.running" class="result">{{ step.result ?? (step.is_error ? 'It did not work' : '') }}</span>
    </summary>
    <p><code>{{ step.name }}</code><template v-if="!step.running"> in {{ step.duration_ms < 1000 ? `${step.duration_ms} ms` : lasting(step.duration_ms) }}</template></p>
    <p v-if="step.is_error && step.result">{{ step.result }}</p>
    <pre v-if="Object.keys(step.arguments).length">{{ JSON.stringify(step.arguments, null, 2) }}</pre>
    <pre v-if="step.content_summary">{{ step.content_summary }}</pre>
  </details>
</template>
