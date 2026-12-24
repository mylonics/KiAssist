<script setup lang="ts">
/** Changes the assistant wants to make, waiting for the user's answer. */
import { computed, nextTick, ref, watch } from 'vue';
import type { ApprovalDecision, ApprovalRequest } from '../types/backend';
import { backend } from '../shared/backend';
import DraftPreview from './DraftPreview.vue';

const props = defineProps<{ request: ApprovalRequest }>();
const emit = defineEmits<{ (e: 'answer', decision: ApprovalDecision, reason: string): void }>();

const hasDraft = computed(() => props.request.changes.some(change => change.draft));
const enlarge = () => backend.open_review();

const VISIBLE = 6;
const answered = ref(false);
const showAll = ref(false);
/** The user says no, and may say why. */
const declining = ref(false);
const reason = ref('');
const reasonField = ref<HTMLInputElement | null>(null);
watch(() => props.request.id, () => {
  answered.value = false;
  showAll.value = false;
  declining.value = false;
  reason.value = '';
});
function decline() {
  declining.value = true;
  void nextTick(() => reasonField.value?.focus());
}

const deletes = computed(() => props.request.changes.filter(c => c.access === 'delete').length);
const title = computed(() => {
  if (props.request.changes.every(c => c.access === 'read')) return 'Allow this?';
  const count = props.request.changes.length;
  if (count === 1) return deletes.value ? 'Allow this removal?' : 'Allow this change?';
  return deletes.value ? `Allow these ${count} changes? ${deletes.value} remove or replace something.` : `Allow these ${count} changes?`;
});
const shown = computed(() => (showAll.value ? props.request.changes : props.request.changes.slice(0, VISIBLE)));
const files = computed(() => [...new Set(props.request.changes.flatMap(c => c.paths))]);
const fileName = (path: string) => path.split(/[\\/]/).filter(Boolean).pop() ?? path;

function answer(decision: ApprovalDecision) {
  if (answered.value) return;
  answered.value = true;
  emit('answer', decision, reason.value.trim());
}
</script>

<template>
  <section class="card" :class="{ removes: deletes > 0 }" role="group" :aria-label="title">
    <h3>{{ title }}</h3>
    <ul>
      <li v-for="(change, index) in shown" :key="index">
        <span v-if="change.access === 'delete'" class="tag">removes</span>
        <DraftPreview v-if="change.draft" :draft="change.draft" />
        <span v-else>{{ change.summary }}</span>
      </li>
    </ul>
    <button v-if="request.changes.length > VISIBLE && !showAll" class="link" @click="showAll = true">
      Show {{ request.changes.length - VISIBLE }} more
    </button>
    <p v-if="files.length" class="files">
      In <span v-for="(path, index) in files" :key="path" :title="path">{{ index ? ', ' : '' }}{{ fileName(path) }}</span>
    </p>
    <form v-if="declining" class="actions" @submit.prevent="answer('deny')" @keydown.esc.stop="declining = false">
      <input
        ref="reasonField" v-model="reason" class="field" type="text" aria-label="What should be different?"
        placeholder="What should be different? (optional)"
      >
      <button type="submit" :disabled="answered">Don’t allow</button>
      <button type="button" :disabled="answered" @click="declining = false">Cancel</button>
    </form>
    <div v-else class="actions">
      <button class="primary" :disabled="answered" @click="answer('allow')">Allow</button>
      <button v-if="request.can_allow_edits" :disabled="answered" @click="answer('allow_edits')">
        Allow edits in this chat
      </button>
      <button v-if="hasDraft" :disabled="answered" @click="enlarge">Enlarge</button>
      <button :disabled="answered" @click="decline">Don’t allow</button>
    </div>
    <p v-if="request.can_allow_edits" class="hint">Removing something always asks.</p>
  </section>
</template>

<style scoped src="./cards.css"></style>
