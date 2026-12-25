<script setup lang="ts">
/** The plan as a checklist.  Folded, it shows the step that is worked on. */
import { computed } from 'vue';
import type { Plan } from '../../types/backend';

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
      <span class="quiet">{{ done }} of {{ plan.steps.length }}{{ current ? `: ${current}` : '' }}</span>
    </summary>
    <ol class="plan-steps">
      <li v-for="(step, index) in plan.steps" :key="index" :class="step.state">
        <span role="img" :aria-label="STATES[step.state]">{{ SIGNS[step.state] }}</span>
        <span>{{ step.text }}<em v-if="step.note"> {{ step.note }}</em></span>
      </li>
    </ol>
  </details>
</template>
