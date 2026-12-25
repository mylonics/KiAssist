<script setup lang="ts">
/** Text, steps and their outcomes in the order they came. */
import { partsPage } from '../../composables/usePartsPage';
import { useWindow } from '../../composables/useWindow';
import type { KnownNames } from '../../shared/names';
import type { Piece } from '../../shared/runs';
import ChatQuestion from './ChatQuestion.vue';
import MessageText from './MessageText.vue';
import PlacedDraft from './PlacedDraft.vue';
import ToolStep from './ToolStep.vue';

defineProps<{ pieces: Piece[]; names: KnownNames; /** When the current step began. */ since?: number }>();

const { page } = useWindow();
function look(name: string) {
  page.value = 'parts';
  void partsPage.openDrawn(name);
}
</script>

<template>
  <template v-for="(piece, index) in pieces" :key="index">
    <MessageText v-if="piece.type === 'text'" :text="piece.text" :names="names" />
    <ChatQuestion v-else-if="piece.type === 'user'" :text="piece.text" />
    <p v-else-if="piece.type === 'note'" class="quiet">{{ piece.text }}</p>
    <div v-else-if="piece.type === 'steps'" class="steps"><ToolStep v-for="(step, at) in piece.steps" :key="at" :step="step" :since="since ?? 0" /></div>
    <PlacedDraft v-else-if="piece.type === 'draft'" :draft-id="piece.id" />
    <div v-else-if="piece.type === 'drawn'" class="card placed">
      <div class="row">
        <span>The symbol of <b>{{ piece.name }}</b> is drawn. It is not saved yet.</span>
        <button type="button" class="push" @click="look(piece.name)">Look at it</button>
      </div>
    </div>
  </template>
</template>
