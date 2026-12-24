<script setup lang="ts">
/** The plan as a checklist.  Folded, it shows the step that is worked on. */
import { computed } from 'vue';
import type { Plan } from '../types/backend';

const props = defineProps<{ plan: Plan }>();

const SIGNS = { open: '○', doing: '◐', done: '✓', skipped: '–' } as const;
const STATES = { open: 'open', doing: 'in progress', done: 'done', skipped: 'skipped' } as const;
const done = computed(() => props.plan.steps.filter(step => step.state === 'done' || step.state === 'skipped').length);
const current = computed(() => props.plan.steps.find(step => step.state === 'doing')?.text);
</script>

<template>
  <details class="plan">
    <summary>
      <b>{{ plan.title }}</b>
      <span class="progress">{{ done }} of {{ plan.steps.length }}<template v-if="current">: {{ current }}</template></span>
    </summary>
    <ol>
      <li v-for="(step, index) in plan.steps" :key="index" :class="step.state">
        <span class="sign" role="img" :aria-label="STATES[step.state]">{{ SIGNS[step.state] }}</span>
        <span>{{ step.text }}<em v-if="step.note"> {{ step.note }}</em></span>
      </li>
    </ol>
  </details>
</template>

<style scoped>
.plan {
  margin: 0.5rem 0;
  padding: 0.5rem 0.75rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-primary);
  color: var(--text-primary);
  font-size: 0.875rem;
}
summary {
  display: flex;
  gap: 0.5rem;
  cursor: pointer;
}
summary b {
  flex: none;
  max-width: 55%;
}
summary:focus-visible {
  outline: 2px solid var(--accent-color);
  outline-offset: 2px;
}
.progress {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  color: var(--text-secondary);
  text-align: right;
  text-overflow: ellipsis;
  white-space: nowrap;
}
ol {
  display: grid;
  gap: 0.25rem;
  max-height: 16rem;
  margin: 0.5rem 0 0;
  padding: 0;
  overflow: auto;
  list-style: none;
}
li {
  display: flex;
  gap: 0.5rem;
  overflow-wrap: anywhere;
}
.sign {
  flex: none;
  width: 1em;
  color: var(--accent-color);
}
.done,
.skipped,
em {
  color: var(--text-secondary);
}
</style>
