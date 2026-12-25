<script setup lang="ts">
/** A reply that failed: why, and what can be done. */
import { computed } from 'vue';
import { useWindow } from '../../composables/useWindow';
import { failureOf } from './failure';

const props = defineProps<{ error: string; provider?: string }>();

const { openSettings } = useWindow();
const failure = computed(() => failureOf(props.error, props.provider));
</script>

<template>
  <div class="card failure" role="alert">
    <p><b>{{ failure.title }}</b></p>
    <p class="why">{{ error }}</p>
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
