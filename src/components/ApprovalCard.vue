<script setup lang="ts">
/** Changes the assistant wants to make, waiting for the user's answer. */
import { computed, ref, watch } from 'vue';
import type { ApprovalDecision, ApprovalRequest } from '../types/backend';
import { backend } from '../shared/backend';
import DraftPreview from './DraftPreview.vue';

const props = defineProps<{ request: ApprovalRequest }>();
const emit = defineEmits<{ (e: 'answer', decision: ApprovalDecision): void }>();

const hasDraft = computed(() => props.request.changes.some(change => change.draft));
const enlarge = () => backend.open_review();

const VISIBLE = 6;
const answered = ref(false);
const showAll = ref(false);
watch(() => props.request.id, () => {
  answered.value = false;
  showAll.value = false;
});

const deletes = computed(() => props.request.changes.filter(c => c.access === 'delete').length);
const title = computed(() => {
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
  emit('answer', decision);
}
</script>

<template>
  <section class="approval" :class="{ removes: deletes > 0 }" role="group" :aria-label="title">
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
    <div class="actions">
      <button class="primary" :disabled="answered" @click="answer('allow')">Allow</button>
      <button v-if="request.can_allow_edits" :disabled="answered" @click="answer('allow_edits')">
        Allow edits in this chat
      </button>
      <button v-if="hasDraft" :disabled="answered" @click="enlarge">Enlarge</button>
      <button :disabled="answered" @click="answer('deny')">Don't allow</button>
    </div>
    <p v-if="request.can_allow_edits" class="hint">Removing something always asks.</p>
  </section>
</template>

<style scoped>
.approval {
  margin: 0.5rem 0;
  padding: 0.75rem;
  border: 1px solid var(--accent-color);
  border-radius: var(--radius-md);
  background: var(--bg-primary);
  color: var(--text-primary);
}
.approval.removes {
  border-color: #c4522b;
}
h3 {
  margin: 0 0 0.5rem;
  font-size: 0.875rem;
}
ul {
  margin: 0;
  padding: 0;
  list-style: none;
  font-size: 0.875rem;
}
li {
  padding: 0.125rem 0;
  overflow-wrap: anywhere;
}
.tag {
  margin-right: 0.375rem;
  padding: 0 0.375rem;
  border-radius: var(--radius-sm);
  background: #b3441f;
  color: #fff;
  font-size: 0.75rem;
}
.files,
.hint {
  margin: 0.5rem 0 0;
  font-size: 0.8125rem;
  color: var(--text-secondary);
  overflow-wrap: anywhere;
}
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  margin-top: 0.75rem;
}
.actions button {
  padding: 0.375rem 0.75rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-secondary);
  color: var(--text-primary);
  font-size: 0.8125rem;
  cursor: pointer;
}
.actions button:disabled {
  opacity: 0.6;
  cursor: default;
}
.actions .primary {
  border-color: var(--accent-color);
  background: var(--accent-color);
  color: #fff;
}
button:focus-visible {
  outline: 2px solid var(--accent-color);
  outline-offset: 2px;
}
.link {
  padding: 0;
  border: 0;
  background: none;
  color: var(--accent-color);
  font-size: 0.8125rem;
  cursor: pointer;
}
</style>
