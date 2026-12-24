<script setup lang="ts">
/** One tool call: what it does and what came of it.  The raw call is one click away. */
import { computed } from 'vue';
import type { StreamToolEntry } from '../types/backend';

const props = defineProps<{ step: StreamToolEntry; /** How long it has been running. */ seconds?: number }>();

const label = computed(() => props.step.label.replace(/…$/, ''));
const result = computed(() => {
  if (props.step.running) return props.seconds && props.seconds >= 3 ? `${props.seconds} s` : '';
  return props.step.result ?? (props.step.is_error ? 'It did not work.' : '');
});
</script>

<template>
  <details class="step" :class="{ failed: step.is_error, running: step.running }">
    <summary>
      <span class="mark" aria-hidden="true">{{ step.running ? '…' : step.is_error ? '!' : '✓' }}</span>
      <span class="what">{{ label }}</span>
      <span v-if="result" class="result">{{ result }}</span>
    </summary>
    <p><code>{{ step.name }}</code><template v-if="!step.running"> in {{ step.duration_ms }} ms</template></p>
    <pre v-if="Object.keys(step.arguments).length">{{ JSON.stringify(step.arguments, null, 2) }}</pre>
    <pre v-if="step.content_summary">{{ step.content_summary }}</pre>
  </details>
</template>

<style scoped>
.step {
  margin: 0.125rem 0;
  font-size: 0.8125rem;
  color: var(--text-secondary);
}
summary {
  display: flex;
  gap: 0.375rem;
  align-items: baseline;
  cursor: pointer;
  list-style: none;
}
summary::-webkit-details-marker {
  display: none;
}
summary:hover .what {
  text-decoration: underline;
}
summary:focus-visible {
  outline: 2px solid var(--accent-color);
  outline-offset: 2px;
}
.mark {
  flex: none;
  width: 0.875rem;
  text-align: center;
}
.what {
  flex: none;
  color: var(--text-primary);
}
.result {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.step[open] .result {
  white-space: normal;
  overflow-wrap: anywhere;
}
.failed .mark,
.failed .result {
  color: #c4522b;
}
.running .mark {
  animation: pulse 1.2s ease-in-out infinite;
}
@keyframes pulse {
  50% {
    opacity: 0.3;
  }
}
@media (prefers-reduced-motion: reduce) {
  .running .mark {
    animation: none;
  }
}
p {
  margin: 0.25rem 0 0.25rem 1.25rem;
}
pre {
  max-height: 14rem;
  margin: 0.25rem 0 0.25rem 1.25rem;
  padding: 0.375rem 0.5rem;
  overflow: auto;
  border-radius: var(--radius-sm);
  background: var(--bg-tertiary);
  font-size: 0.75rem;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
