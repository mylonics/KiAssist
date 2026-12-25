<script setup lang="ts">
/** Changes the assistant wants to make, waiting for the user's answer. */
import { computed, ref, watch } from 'vue';
import type { ApprovalDecision, ApprovalRequest } from '../../types/backend';
import { useAround } from '../../composables/useAround';
import { useBeside, useComments } from '../../composables/useBeside';
import { useChat } from '../../composables/useChat';
import DiscardForm from './DiscardForm.vue';
import DraftPreview from './DraftPreview.vue';

const props = defineProps<{ request: ApprovalRequest }>();

const VISIBLE = 6;
const chat = useChat();
const { review } = useAround();
const { page, draftId } = useBeside();
const waiting = ref(false);
const showAll = ref(false);
/** The user says no, and may say why. */
const discarding = ref(false);
watch(() => props.request.id, () => {
  waiting.value = false;
  showAll.value = false;
  discarding.value = false;
});

const changes = computed(() => props.request.changes);
const shown = computed(() => (showAll.value ? changes.value : changes.value.slice(0, VISIBLE)));
const removes = computed(() => changes.value.some(change => change.access === 'delete'));
const hasDraft = computed(() => changes.value.some(change => change.draft));
const draftOnly = computed(() => changes.value.every(change => change.draft));
/** It stands beside the chat, with its picture and the answers. */
const isBeside = computed(() => hasDraft.value && page.value === 'change' && !draftId.value);
/** Comments that were written on the picture and not sent. */
const unsent = computed(() => useComments(props.request.id).value.filter(comment => comment.text.trim()).length);
const fileName = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() ?? path;

async function answer(decision: ApprovalDecision, reason = '') {
  waiting.value = true;
  if (!await chat.answer(decision, reason)) waiting.value = false;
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
      <ul v-if="change.draft && isBeside" class="changes"><li v-for="(sentence, at) in change.draft.changes" :key="at">{{ sentence }}</li></ul>
      <DraftPreview v-else-if="change.draft" :draft="change.draft" />
      <p v-else>
        <span v-if="change.access === 'delete'" class="tag">removes</span>{{ change.summary }}
        <span v-if="change.paths.length" class="quiet" :title="change.paths.join('\n')"> in {{ change.paths.map(fileName).join(', ') }}</span>
      </p>
    </template>
    <p v-if="unsent && !isBeside" class="notice">You wrote {{ unsent === 1 ? 'a comment' : `${unsent} comments` }} on the picture, not sent yet. <button type="button" class="link" @click="review()">Show {{ unsent === 1 ? 'it' : 'them' }}</button></p>
    <button v-if="changes.length > shown.length" type="button" class="link" @click="showAll = true">Show {{ changes.length - VISIBLE }} more</button>

    <p v-if="isBeside" class="quiet">You see it beside the chat, and answer there. <button type="button" class="link" @click="page = null">Show it here</button></p>
    <DiscardForm v-else-if="discarding" :waiting="waiting" @discard="answer('deny', $event)" @cancel="discarding = false" />
    <div v-else class="row">
      <button type="button" class="primary" :disabled="waiting" @click="answer('allow')">{{ draftOnly ? 'Place in KiCad' : 'Allow' }}</button>
      <button v-if="hasDraft" type="button" :disabled="waiting" @click="review()">Enlarge</button>
      <button type="button" :disabled="waiting" @click="discarding = true">Discard</button>
      <button
        v-if="request.can_allow_edits" type="button" class="link push" :disabled="waiting" title="Removing something always asks."
        @click="answer('allow_edits')"
      >Allow this and further edits in this chat</button>
    </div>
  </section>
</template>
