<script setup lang="ts">
/** The window for a change that waits for an answer: what led to it, its drawing, and the answer. */
import { computed, ref, watch } from 'vue';
import PlacedDraft from '../components/chat/PlacedDraft.vue';
import ToolStep from '../components/chat/ToolStep.vue';
import ReviewQuestion from '../components/review/ReviewQuestion.vue';
import { useChat } from '../composables/useChat';
import { useObserved } from '../composables/useObserved';
import { backend } from '../shared/backend';
import { count } from '../shared/partWork';

const chat = useObserved(useChat());
const run = computed(() => chat.value.run);
const steps = computed(() => (
  run.value?.tool_history ?? [...chat.value.history].reverse().find(message => message.role === 'assistant')?.meta?.tool_history ?? []
));
const placed = computed(() => [...new Set(
  steps.value.filter(step => step.name === 'kicad_place' && !step.is_error && !step.running).map(step => String(step.arguments.draft_id)),
)]);
const request = computed(() => {
  const approval = run.value?.approval;
  return approval?.changes.some(change => change.draft) ? approval : null;
});
/** The answer that was given here: with comments the window stays open for the corrected draft. */
const correct = ref<boolean | null>(null);
watch(request, (now) => {
  if (!now && correct.value === false) void backend.close_review().catch(() => null);
  correct.value = null;
});
/** In a small window the run is folded, so that the drawing has the room. */
const open = ref(false);
</script>

<template>
  <div :class="['review', { done: !request }]">
    <nav aria-label="This run" :class="{ open }">
      <h2>
        <span>This run</span>
        <button type="button" class="link" :aria-expanded="open" @click="open = !open">{{ open ? 'Hide' : `Show, ${count(steps.length, 'step')}` }}</button>
      </h2>
      <p v-if="run" class="asked">{{ run.user_text }}</p>
      <div class="steps"><ToolStep v-for="(step, index) in steps" :key="index" :step="step" :since="chat.activitySince" /></div>
      <PlacedDraft v-for="id in placed" :key="id" :draft-id="id" />
    </nav>
    <ReviewQuestion v-if="request" :key="request.id" :request="request" @answer="correct = $event" />
    <div v-else class="viewer loading">{{ chat.connected ? 'No change is waiting for your answer.' : 'KiAssist is not running.' }}</div>
  </div>
</template>
