<script setup lang="ts">
/** A reply that failed: why, and what can be done. */
import { computed } from 'vue';
import { useWindow } from '../../composables/useWindow';
import { clock } from '../../shared/times';
import { failureOf } from './failure';

const props = defineProps<{ error: string; provider?: string; /** When the limit that caused it is over. */ resetsAt?: number | null }>();

const { openSettings } = useWindow();
const failure = computed(() => failureOf(props.error, props.provider, Boolean(props.resetsAt)));
</script>

<template>
  <div class="card failure" role="alert">
    <p><b>{{ failure.title }}</b></p>
    <p class="why">{{ error }}</p>
    <p v-if="resetsAt">{{ resetsAt * 1000 > Date.now() ? 'It is over at' : 'It was over at' }} {{ clock(resetsAt) }}.</p>
    <div class="row">
      <slot />
      <button v-if="failure.settings" type="button" @click="openSettings('assistant', failure.settings)">Open the settings</button>
    </div>
  </div>
</template>

<style scoped>
.failure {
  border-color: var(--bad);
}
.why {
  max-height: 220px;
  overflow: auto;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
</style>
