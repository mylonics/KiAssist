<script setup lang="ts">
/** The changes that wait for an answer, large, one by one. */
import { computed, nextTick, ref } from 'vue';
import { useComments } from '../../composables/useBeside';
import { useChat } from '../../composables/useChat';
import { useObserved } from '../../composables/useObserved';
import { checkResult, nameOf } from '../../shared/drafts';
import type { ApprovalDecision, ApprovalRequest, PictureComment } from '../../types/backend';
import DiscardForm from '../chat/DiscardForm.vue';
import DraftDetails from '../chat/DraftDetails.vue';
import ReviewCanvas from './ReviewCanvas.vue';

const props = defineProps<{ request: ApprovalRequest; /** It stands beside the chat, and not in a window of its own. */ beside?: boolean }>();
const emit = defineEmits<{ /** The user answered.  If *more* is true, the assistant is to correct it. */ answer: [more: boolean] }>();

const chat = useObserved(useChat());
const drafts = computed(() => props.request.changes.filter(change => change.draft));
const shown = ref(0);
const at = computed(() => Math.min(shown.value, drafts.value.length - 1));
const change = computed(() => drafts.value[at.value]);
const draft = computed(() => change.value.draft!);
const file = computed(() => nameOf(draft.value.file));

// -------------------------------------------------------- parts of the draft
const skipped = computed(() => new Set(change.value.skipped ?? []));
const sentences = computed(() => change.value.all_changes ?? draft.value.changes);
const canSkip = computed(() => draft.value.can_skip || skipped.value.size > 0);
/** The change that is taken out or put back in. */
const working = ref<number | null>(null);
async function toggle(index: number) {
  const next = new Set(skipped.value);
  if (!next.delete(index)) next.add(index);
  working.value = index;
  await chat.value.skip(String(change.value.arguments.draft_id), [...next]);
  working.value = null;
}

// ----------------------------------------------------------------- comments
const comments = useComments(props.request.id);
const written = computed(() => comments.value.filter(comment => comment.text.trim()));
const list = ref<HTMLElement | null>(null);
async function add(comment: PictureComment) {
  comments.value.push(comment);
  await nextTick();
  list.value?.querySelector<HTMLElement>('li:last-child textarea')?.focus();
}

// ------------------------------------------------------------------- answer
const sent = ref(false);
const discarding = ref(false);
async function answer(decision: ApprovalDecision, reason = '') {
  sent.value = true;
  emit('answer', decision === 'deny' && Boolean(written.value.length || reason));
  await chat.value.answer(decision, reason, written.value);
  sent.value = false;
}
</script>

<template>
  <ReviewCanvas :key="at" :draft-id="draft.draft_id" :comments="comments" @comment="add" />
  <aside class="proposal">
    <h2>Proposed changes</h2>
    <p class="quiet">For {{ file }}. Nothing is in the design yet.</p>
    <span v-if="drafts.length > 1" class="group">
      <button v-for="(_, index) in drafts" :key="index" type="button" :aria-pressed="index === at" @click="shown = index">Draft {{ index + 1 }}</button>
    </span>
    <template v-if="comments.length">
      <h2>Your comments</h2>
      <ol ref="list" class="comments">
        <li v-for="(comment, index) in comments" :key="`${comment.x} ${comment.y}`">
          <span class="number">{{ index + 1 }}</span>
          <textarea v-model="comment.text" class="field" rows="2" :aria-label="`Comment ${index + 1}`" placeholder="What should be different here?" />
          <button type="button" :aria-label="`Remove comment ${index + 1}`" @click="comments.splice(index, 1)">×</button>
        </li>
      </ol>
    </template>
    <ol class="change-list">
      <li v-for="(sentence, index) in sentences" :key="index" :class="{ skipped: skipped.has(index) }">
        <p>{{ sentence }}</p>
        <button
          v-if="canSkip" type="button" :disabled="working !== null || (!skipped.has(index) && skipped.size === sentences.length - 1)"
          @click="toggle(index)"
        >{{ working === index ? 'Drafting again…' : skipped.has(index) ? 'Put it back in' : 'Leave out' }}</button>
      </li>
    </ol>
    <h2>Checks on the draft</h2>
    <DraftDetails :draft="draft" />
    <p v-if="beside" class="actions">
      <button v-if="request.can_allow_edits && !written.length" type="button" class="link" :disabled="sent" title="Removing something always asks." @click="answer('allow_edits')">Allow this and further edits in this chat</button>
      <button type="button" class="link" @click="chat.review()">Show it in its own window</button>
    </p>
    <p v-if="chat.problem" class="problem" role="alert">{{ chat.problem }}</p>
  </aside>
  <footer class="answer">
    <span>
      <b>{{ draft.changes.length === 1 ? 'One change' : `${draft.changes.length} changes` }} for {{ file }}</b>
      <span class="quiet">One Undo takes all of it back. {{ checkResult(draft) }}.</span>
    </span>
    <DiscardForm v-if="discarding" :waiting="sent" @discard="answer('deny', $event)" @cancel="discarding = false" />
    <template v-else-if="written.length">
      <button type="button" :disabled="sent" @click="answer('allow')">Place it as it is</button>
      <button type="button" class="primary" :disabled="sent" @click="answer('deny')">Send {{ written.length === 1 ? 'the comment' : `${written.length} comments` }}</button>
    </template>
    <template v-else>
      <button type="button" :disabled="sent" @click="discarding = true">Discard</button>
      <button type="button" class="primary" :disabled="sent" @click="answer('allow')">Place in KiCad</button>
    </template>
  </footer>
</template>
