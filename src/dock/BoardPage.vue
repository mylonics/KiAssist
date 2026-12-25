<script setup lang="ts">
/** What the board has to get from the schematic, and other footprints for the parts that are selected on it. */
import { computed } from 'vue';
import DraftPreview from '../components/chat/DraftPreview.vue';
import { useBoard } from '../composables/useBoard';
import { useObserved } from '../composables/useObserved';
import { count, listed } from '../shared/partWork';
import type { BoardDifference, BoardPart } from '../types/backend';
import OtherFootprint from './OtherFootprint.vue';
import { parts, useDescribed } from './parts';
import { useDock } from './useDock';

const { chat, hindrance } = useDock();
const board = useObserved(useBoard());
const references = useDescribed();
const selected = useObserved(parts);

/** What has to be done, in one sentence. */
function headline({ new: missing, without_footprint, changed, gone }: BoardDifference): string {
  const names = (found: BoardPart[]) => `${listed(found.map(part => part.reference))} ${found.length > 1 ? 'are' : 'is'}`;
  if (missing.length) return `${names(missing)} in the schematic but not on the board.`;
  if (changed.length) return `${names(changed)} not like in the schematic.`;
  if (gone.length) return `${names(gone)} on the board but not in the schematic.`;
  if (without_footprint.length) return `${listed(without_footprint.map(part => part.reference))} cannot be on the board without a footprint.`;
  return 'The board has the parts and nets of the schematic.';
}
const rows = computed(() => {
  const { difference } = board.value;
  if (!difference) return [];
  const row = (part: BoardPart, state: string, onBoard: boolean, about = part.footprint) => ({ ...part, state, onBoard, about });
  return [
    ...difference.new.map(part => row(part, 'missing', false)),
    ...difference.without_footprint.map(part => row(part, 'no footprint', false, 'Choose one in the schematic first')),
    ...difference.changed.map(part => row(part, 'different', true, part.what.join(', '))),
    ...difference.gone.map(part => row(part, 'not in the schematic', true)),
  ];
});
</script>

<template>
  <div class="parts">
    <p v-if="!board.hasBoard">This project has no board yet. Open its .kicad_pcb file in KiCad once.</p>
    <section v-else-if="board.draft" class="card approval" aria-label="Proposed change">
      <h3>Proposed change</h3>
      <p class="quiet">Not on your board yet</p>
      <DraftPreview :draft="board.draft" />
    </section>
    <OtherFootprint v-else-if="board.others" :key="board.others.references.join()" :others="board.others" />
    <template v-else>
      <div v-if="board.placed" class="here">
        <p><b>The board is updated.</b> {{ board.placed.changes.join('. ') }}.</p>
        <p class="quiet">
          {{ board.placed.inKiCad ? 'It is not saved yet. Edit > Undo in the PCB Editor takes it back.' : 'It is saved in the board’s file.' }}
          {{ board.placed.hasNewParts ? 'New parts are at the corner of the page and have to be placed and connected.' : '' }}
        </p>
      </div>
      <p v-if="!board.difference" class="quiet">{{ board.reading ? 'Comparing the board with the schematic…' : 'The board was not compared with the schematic yet.' }}</p>
      <template v-else>
        <p><b>{{ headline(board.difference) }}</b></p>
        <ul class="offers">
          <li v-for="part in rows" :key="part.reference">
            <button type="button" title="Show it in KiCad" @click="chat.showInKiCad([part.reference], [], [], part.onBoard)">
              <span class="split"><span><b>{{ part.reference }}</b> {{ part.value }}</span><span class="quiet">{{ part.state }}</span></span>
              <span class="quiet">{{ part.about }}</span>
            </button>
          </li>
        </ul>
        <p v-if="board.difference.same" class="quiet">{{ count(board.difference.same, 'part') }} {{ board.difference.same > 1 ? 'are' : 'is' }} the same in both.</p>
      </template>
      <p v-if="!board.reading"><button type="button" class="link" :disabled="board.busy" @click="board.read()">Look again</button></p>

      <template v-if="chat.project">
        <p v-if="!references.length" class="quiet">Select a part on the board to give it another footprint.</p>
        <section v-else>
          <h3>Selected: {{ listed(references) }}</h3>
          <div class="split">
            <span>{{ selected.selected?.package }}</span>
            <button type="button" :disabled="board.busy || Boolean(hindrance)" @click="board.findOthers(references)">Other footprint</button>
          </div>
          <p class="quiet">The change goes into the schematic as well, so the next update keeps it.</p>
        </section>
      </template>
    </template>
  </div>
</template>
