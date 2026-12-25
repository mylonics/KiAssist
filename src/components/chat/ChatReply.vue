<script setup lang="ts">
/** Text, steps and their outcomes in the order they came. */
import { computed, ref } from 'vue';
import { useAround } from '../../composables/useAround';
import type { KnownNames } from '../../shared/names';
import type { Piece, Work } from '../../shared/runs';
import { readingsOf, type Reading } from '../../shared/sheets';
import ChatQuestion from './ChatQuestion.vue';
import MessageText from './MessageText.vue';
import PlacedDraft from './PlacedDraft.vue';
import SimulationCard from './SimulationCard.vue';
import ToolStep from './ToolStep.vue';

const props = defineProps<{
  pieces: Piece[]; names: KnownNames; thoughts?: string;
  /** The datasheets that were read in the whole chat. */
  readings?: Reading[];
  /** When the current step began. */
  since?: number;
  /** What is put away behind one line, unless it is `unfolded`. */
  work?: Work | null;
  unfolded?: boolean;
}>();

const open = ref(props.unfolded);
const folded = computed(() => Boolean(props.work) && !open.value);
/** Each with its place, so that what is open stays open. */
const shown = computed(() => props.pieces.map((piece, key) => ({ piece, key }))
  .filter(({ piece }) => !folded.value || !props.work?.hidden.has(piece)));

/** Those of this reply. */
const own = computed(() => readingsOf(props.pieces.flatMap(piece => (piece.type === 'steps' ? piece.steps : []))));

const { showDrawn } = useAround();
</script>

<template>
  <button v-if="work" type="button" class="work" :aria-expanded="!folded" @click="open = !open">
    <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6 4l4 4-4 4" /></svg>{{ work.label }}
  </button>
  <details v-if="thoughts?.trim() && !folded" class="more thoughts"><summary>Thoughts</summary><MessageText :text="thoughts" /></details>
  <template v-for="{ piece, key } in shown" :key="key">
    <MessageText v-if="piece.type === 'text'" :text="piece.text" :names="names" :readings="own" :earlier="readings" />
    <ChatQuestion v-else-if="piece.type === 'user'" :text="piece.text" :added="piece.added" />
    <p v-else-if="piece.type === 'note'" class="quiet">{{ piece.text }}</p>
    <div v-else-if="piece.type === 'steps'" class="steps"><ToolStep v-for="(step, at) in piece.steps" :key="at" :step="step" :since="since ?? 0" /></div>
    <PlacedDraft v-else-if="piece.type === 'draft'" :draft-id="piece.id" />
    <SimulationCard v-else-if="piece.type === 'curves'" :id="piece.id" :title="piece.title" />
    <div v-else-if="piece.type === 'drawn'" class="card placed">
      <div class="row">
        <span class="what">The symbol of <b>{{ piece.name }}</b> is drawn. It is not saved yet.</span>
        <button type="button" @click="showDrawn(piece.name)">Look at it</button>
      </div>
    </div>
  </template>
</template>
