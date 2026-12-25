<script setup lang="ts">
/** Changes the assistant wants to make, waiting for the user's answer. */
import { computed, nextTick, ref, watch } from 'vue';
import type { ApprovalDecision, ApprovalRequest } from '../../types/backend';
import { useChat } from '../../composables/useChat';
import DraftPreview from './DraftPreview.vue';

const props = defineProps<{ request: ApprovalRequest }>();

const VISIBLE = 6;
const chat = useChat();
const waiting = ref(false);
const showAll = ref(false);
/** The user says no, and may say why. */
const discarding = ref(false);
const reason = ref('');
const reasonField = ref<HTMLInputElement | null>(null);
watch(() => props.request.id, () => {
  waiting.value = false;
  showAll.value = false;
  discarding.value = false;
  reason.value = '';
});

const changes = computed(() => props.request.changes);
const shown = computed(() => (showAll.value ? changes.value : changes.value.slice(0, VISIBLE)));
const removes = computed(() => changes.value.some(change => change.access === 'delete'));
const hasDraft = computed(() => changes.value.some(change => change.draft));
const draftOnly = computed(() => changes.value.every(change => change.draft));
const fileName = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() ?? path;

async function discard() {
  discarding.value = true;
  await nextTick();
  reasonField.value?.focus();
}
async function answer(decision: ApprovalDecision) {
  waiting.value = true;
  if (!await chat.answer(decision, reason.value.trim())) waiting.value = false;
}
</script>

<template>
  <section :class="['card', 'approval', { removes }]" aria-label="Proposed change">
    <h3>{{ draftOnly ? 'Proposed change' : 'Allow this?' }}</h3>
    <p class="quiet">
      <template v-if="draftOnly">Not in your design yet{{ removes ? '. It removes something' : '' }}. One Undo takes it back.</template>
      <template v-else>Nothing has changed yet</template>
    </p>
    <template v-for="(change, index) in shown" :key="index">
      <DraftPreview v-if="change.draft" :draft="change.draft" />
      <p v-else>
        <span v-if="change.access === 'delete'" class="tag">removes</span>{{ change.summary }}
        <span v-if="change.paths.length" class="quiet" :title="change.paths.join('\n')"> in {{ change.paths.map(fileName).join(', ') }}</span>
      </p>
    </template>
    <button v-if="changes.length > shown.length" type="button" class="link" @click="showAll = true">Show {{ changes.length - VISIBLE }} more</button>

    <form v-if="discarding" class="reason" @submit.prevent="answer('deny')" @keydown.esc.stop="discarding = false">
      <input
        ref="reasonField" v-model="reason" class="field" type="text" aria-label="What should be different?"
        placeholder="What should be different? (optional)"
      >
      <button :disabled="waiting">{{ reason.trim() ? 'Send' : 'Discard' }}</button>
      <button type="button" :disabled="waiting" @click="discarding = false">Cancel</button>
    </form>
    <div v-else class="row">
      <button type="button" class="primary" :disabled="waiting" @click="answer('allow')">{{ draftOnly ? 'Place in KiCad' : 'Allow' }}</button>
      <button v-if="hasDraft" type="button" :disabled="waiting" @click="chat.review()">Enlarge</button>
      <button type="button" :disabled="waiting" @click="discard">Discard</button>
      <button
        v-if="request.can_allow_edits" type="button" class="link push" :disabled="waiting" title="Removing something always asks."
        @click="answer('allow_edits')"
      >Allow this and further edits in this chat</button>
    </div>
  </section>
</template>
