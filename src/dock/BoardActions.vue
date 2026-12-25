<script setup lang="ts">
/** What can be done with the board, at the bottom of the dock. */
import { computed, ref } from 'vue';
import { useBoard } from '../composables/useBoard';
import { useObserved } from '../composables/useObserved';
import { useDock } from './useDock';

const { documents, hindrance } = useDock();
const board = useObserved(useBoard());

const removeToo = ref(false);
const isOpen = (kind: string) => documents.value.some(document => document.kind === kind);
const needsSchematic = computed(() => isOpen('board') && !isOpen('schematic'));
const gone = computed(() => board.value.difference?.gone.length ?? 0);
/** How many parts an update would change. */
const possible = computed(() => board.value.count - (board.value.difference?.without_footprint.length ?? 0));
const shown = computed(() => {
  const { busy, problem, draft, others } = board.value;
  return busy || problem || draft || others || possible.value;
});
</script>

<template>
  <div v-if="shown" class="do">
    <div v-if="board.busy" class="row">
      <span class="grow" role="status">{{ board.stage || 'Working' }}…</span>
      <button type="button" @click="board.stop()">Stop</button>
    </div>
    <template v-else>
      <p v-if="board.problem" class="problem" role="alert">{{ board.problem }}</p>
      <p v-if="hindrance" class="quiet">{{ hindrance }}</p>
      <p v-else-if="needsSchematic" class="quiet">Open the schematic in KiCad as well. KiCad updates an open board only from an open schematic.</p>
      <div v-if="board.draft" class="actions">
        <button type="button" class="primary" :disabled="Boolean(hindrance) || needsSchematic" @click="board.place()">Place in KiCad</button>
        <button type="button" @click="board.discard()">Discard</button>
      </div>
      <div v-else-if="board.others" class="actions">
        <button type="button" class="primary" :disabled="!board.chosen || Boolean(hindrance)" @click="board.draftOther()">Try it on the board</button>
        <button type="button" @click="board.closeOthers()">Cancel</button>
      </div>
      <template v-else-if="possible">
        <label v-if="gone" class="option"><input v-model="removeToo" type="checkbox"> Remove what is not in the schematic</label>
        <div class="actions">
          <button
            type="button" class="primary" :disabled="Boolean(hindrance) || (!removeToo && possible === gone)"
            @click="board.draftUpdate(removeToo)"
          >Draft the board update</button>
        </div>
      </template>
    </template>
  </div>
</template>
