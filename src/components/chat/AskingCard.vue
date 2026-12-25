<script setup lang="ts">
/** What the assistant asks: questions with options, a plan to agree to, and whether to go on. */
import { computed, ref } from 'vue';
import type { AskedQuestion, RunAnswer, RunQuestion } from '../../types/backend';
import { useChat } from '../../composables/useChat';

const props = defineProps<{ question: RunQuestion }>();

const chat = useChat();
const waiting = ref(false);
const wish = ref('');
const asked = props.question.kind === 'question' ? props.question.questions : [];
/** For each question the chosen options, and what the user wrote. */
const chosen = ref<string[][]>(asked.map(() => []));
const written = ref<string[]>(asked.map(() => ''));
const answers = computed(() => asked.map((_, index) => [...chosen.value[index], written.value[index].trim()].filter(Boolean).join(', ')));

async function answer(value: RunAnswer) {
  waiting.value = true;
  if (!await chat.answerQuestion(value)) waiting.value = false;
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
  <section v-if="question.kind === 'budget'" class="card approval" aria-label="Go on?">
    <h3>Go on?</h3>
    <p>The assistant took {{ question.steps }} steps and is not finished.</p>
    <div class="row">
      <button type="button" class="primary" :disabled="waiting" @click="decide(true)">Go on</button>
      <button type="button" :disabled="waiting" @click="decide(false)">Stop and sum up</button>
    </div>
  </section>

  <section v-else-if="question.kind === 'plan'" class="card approval" aria-label="Plan">
    <h3>{{ question.plan.title }}</h3>
    <p class="quiet">Nothing is done yet. Is this the way to go?</p>
    <ol class="plan-list"><li v-for="(step, index) in question.plan.steps" :key="index">{{ step.text }}</li></ol>
    <div v-if="question.plan.assumptions.length">
      <p><b>Taken for granted</b></p>
      <ul class="bullets"><li v-for="(entry, index) in question.plan.assumptions" :key="index">{{ entry }}</li></ul>
    </div>
    <textarea v-model="wish" class="field" rows="2" aria-label="What should be different?" placeholder="What should be different?" />
    <div class="row">
      <button type="button" :class="{ primary: !wish.trim() }" :disabled="waiting" @click="decide(true)">{{ wish.trim() ? 'Start, with this in mind' : 'Start' }}</button>
      <button type="button" :class="{ primary: wish.trim() }" :disabled="waiting" @click="decide(false)">{{ wish.trim() ? 'Change the plan' : 'Not this' }}</button>
    </div>
  </section>

  <section v-else class="card approval" aria-label="Question">
    <fieldset v-for="(one, index) in asked" :key="index">
      <legend>{{ one.question }}</legend>
      <p v-if="one.why" class="quiet">{{ one.why }}</p>
      <label v-for="option in one.options" :key="option.label" class="option">
        <input
          :type="one.several ? 'checkbox' : 'radio'" :name="`${question.id}-${index}`"
          :checked="chosen[index].includes(option.label)" @change="choose(one, index, option.label)"
        >
        <span>{{ option.label }} <span class="quiet">{{ option.description }}</span></span>
      </label>
      <input
        class="field" type="text" :value="written[index]" :aria-label="`Another answer to: ${one.question}`"
        :placeholder="one.options.length ? 'Something else' : one.default || 'Your answer'"
        @input="write(one, index, ($event.target as HTMLInputElement).value)"
      >
    </fieldset>
    <div class="row">
      <button type="button" class="primary" :disabled="waiting || !answers.some(Boolean)" @click="answer({ answers })">Answer</button>
      <button type="button" :disabled="waiting" @click="answer({ answers: null })">You decide</button>
    </div>
  </section>
</template>
