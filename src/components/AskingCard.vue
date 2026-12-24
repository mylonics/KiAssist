<script setup lang="ts">
/** What the assistant asks: questions with options, a plan to agree to, and whether to go on. */
import { computed, ref } from 'vue';
import type { AskedQuestion, RunAnswer, RunQuestion } from '../types/backend';

const props = defineProps<{ question: RunQuestion; /** Sends the answer; false when that failed. */ send: (answer: RunAnswer) => Promise<boolean> }>();

const waiting = ref(false);
const wish = ref('');
const asked = props.question.kind === 'question' ? props.question.questions : [];
/** For each question the chosen options, and what the user wrote. */
const chosen = ref<string[][]>(asked.map(() => []));
const written = ref<string[]>(asked.map(() => ''));
const answers = computed(() => asked.map((_, index) => [...chosen.value[index], written.value[index].trim()].filter(Boolean).join(', ')));

async function answer(value: RunAnswer) {
  waiting.value = true;
  if (!await props.send(value)) waiting.value = false;
}
const decide = (allow: boolean) => answer({ decision: allow ? 'allow' : 'deny', reason: wish.value.trim() });

function choose(one: AskedQuestion, index: number, label: string) {
  const now = chosen.value[index];
  if (!one.several) {
    written.value[index] = '';
    chosen.value[index] = now.includes(label) ? [] : [label];
  } else chosen.value[index] = now.includes(label) ? now.filter(entry => entry !== label) : [...now, label];
}
function write(one: AskedQuestion, index: number, text: string) {
  written.value[index] = text;
  if (!one.several && text) chosen.value[index] = [];
}
</script>

<template>
  <section v-if="question.kind === 'budget'" class="card" aria-label="Go on?">
    <h3>Go on?</h3>
    <p>The assistant took {{ question.steps }} steps and is not finished.</p>
    <div class="actions">
      <button class="primary" :disabled="waiting" @click="decide(true)">Go on</button>
      <button :disabled="waiting" @click="decide(false)">Stop and sum up</button>
    </div>
  </section>

  <section v-else-if="question.kind === 'plan'" class="card" aria-label="Plan">
    <h3>{{ question.plan.title }}</h3>
    <p class="hint">Nothing is done yet. Is this the way to go?</p>
    <ol class="list">
      <li v-for="(step, index) in question.plan.steps" :key="index">{{ step.text }}</li>
    </ol>
    <template v-if="question.plan.assumptions.length">
      <h4>Taken for granted</h4>
      <ul class="list">
        <li v-for="(entry, index) in question.plan.assumptions" :key="index">{{ entry }}</li>
      </ul>
    </template>
    <textarea v-model="wish" class="field" rows="2" aria-label="What should be different?" placeholder="What should be different?" />
    <div class="actions">
      <button :class="{ primary: !wish.trim() }" :disabled="waiting" @click="decide(true)">
        {{ wish.trim() ? 'Start, with this in mind' : 'Start' }}
      </button>
      <button :class="{ primary: wish.trim() }" :disabled="waiting" @click="decide(false)">
        {{ wish.trim() ? 'Change the plan' : 'Not this' }}
      </button>
    </div>
  </section>

  <section v-else class="card" aria-label="Question">
    <fieldset v-for="(one, index) in asked" :key="index">
      <legend>{{ one.question }}</legend>
      <p v-if="one.why" class="hint">{{ one.why }}</p>
      <label v-for="option in one.options" :key="option.label" class="option">
        <input
          :type="one.several ? 'checkbox' : 'radio'" :name="`${question.id}-${index}`"
          :checked="chosen[index].includes(option.label)" @change="choose(one, index, option.label)"
        >
        <span>{{ option.label }} <span class="about">{{ option.description }}</span></span>
      </label>
      <input
        class="field" type="text" :value="written[index]" :aria-label="`Another answer to: ${one.question}`"
        :placeholder="one.options.length ? 'Something else' : one.default || 'Your answer'"
        @input="write(one, index, ($event.target as HTMLInputElement).value)"
      >
    </fieldset>
    <div class="actions">
      <button class="primary" :disabled="waiting || !answers.some(Boolean)" @click="answer({ answers })">Answer</button>
      <button :disabled="waiting" @click="answer({ answers: null })">You decide</button>
    </div>
  </section>
</template>

<style scoped src="./cards.css"></style>
<style scoped>
p {
  margin: 0.25rem 0;
  font-size: 0.875rem;
}
h4 {
  margin: 0.5rem 0 0;
  font-size: 0.875rem;
}
.hint {
  font-size: 0.8125rem;
}
.list {
  display: grid;
  gap: 0.125rem;
  margin: 0.375rem 0 0.5rem;
  padding-left: 1.5rem;
  list-style: revert;
  font-size: 0.875rem;
}
fieldset {
  margin: 0 0 0.75rem;
  padding: 0;
  border: 0;
}
legend {
  padding: 0;
  font-size: 0.875rem;
  font-weight: 600;
}
.option {
  display: flex;
  gap: 0.5rem;
  align-items: baseline;
  padding: 0.1875rem 0;
  font-size: 0.875rem;
  cursor: pointer;
}
.option input {
  flex: none;
  accent-color: var(--accent-color);
}
.about {
  color: var(--text-secondary);
}
fieldset .field {
  margin-top: 0.25rem;
}
</style>
