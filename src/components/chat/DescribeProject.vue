<script setup lang="ts">
/** A few questions about the project, so that answers fit it. */
import { ref, watch } from 'vue';
import { useProject } from '../../composables/useProject';
import MessageText from './MessageText.vue';
import WorkingText from './WorkingText.vue';

const { about, describing, question, waiting, tell, endDescribing } = useProject();

const WORK: Record<string, string> = { extracting: 'Reading the design', refining: 'Thinking of questions', generating: 'Writing the description' };
const text = ref('');
const since = ref(Date.now());
watch(describing, () => { since.value = Date.now(); });
watch(() => question.value?.number, () => { text.value = ''; });
</script>

<template>
  <section v-if="describing !== 'idle' || about.error" class="card approval" aria-label="About this project">
    <h3>What this project is for</h3>
    <p v-if="about.error" class="problem" role="alert">{{ about.error }}</p>

    <template v-if="describing === 'done'">
      <p>KiAssist knows it now and keeps it in mind with every answer. The requirements are kept in <code>requirements.md</code> in the project.</p>
      <details v-if="about.requirements" class="more"><summary>Requirements</summary><MessageText :text="about.requirements" /></details>
      <details v-if="about.synthesized_context" class="more"><summary>Description</summary><MessageText :text="about.synthesized_context" /></details>
      <div class="row"><button type="button" class="primary" @click="endDescribing()">Done</button></div>
    </template>

    <form v-else-if="question" class="ask" @submit.prevent="tell(text.trim())">
      <p class="quiet">Question {{ question.number }} of {{ question.of }}</p>
      <fieldset>
        <legend>{{ question.question }}</legend>
        <label v-for="suggestion in question.suggestions" :key="suggestion" class="option">
          <input type="radio" name="suggestion" :checked="text === suggestion" @change="text = suggestion"><span>{{ suggestion }}</span>
        </label>
        <textarea v-model="text" class="field" rows="2" aria-label="Your answer" :placeholder="question.suggestions.length ? 'Something else' : 'Your answer'" />
      </fieldset>
      <div class="row">
        <button class="primary" :disabled="!text.trim()">Answer</button>
        <button type="button" @click="tell('')">Leave it out</button>
        <button type="button" class="link push" @click="endDescribing()">Stop</button>
      </div>
    </form>

    <div v-else class="row">
      <span v-if="waiting" class="quiet"><WorkingText :label="WORK[describing]" :since="since" /></span>
      <button type="button" class="push" @click="endDescribing()">{{ waiting ? 'Stop' : 'Close' }}</button>
    </div>
  </section>
</template>

<style scoped>
.ask {
  display: grid;
  gap: 8px;
}
</style>
