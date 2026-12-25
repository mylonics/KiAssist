<script setup lang="ts">
/** What the board has to get from the schematic. */
import { onMounted, ref } from 'vue';
import type { BoardPart } from '../../types/backend';
import { useBoard } from '../../composables/useBoard';
import { useDesign } from '../../composables/useDesign';
import { useObserved } from '../../composables/useObserved';
import DraftPreview from '../chat/DraftPreview.vue';

const board = useObserved(useBoard());
const design = useDesign();
onMounted(() => { if (!board.value.draft) void board.value.read(); });

const removeToo = ref(false);
const about = (part: BoardPart) => [part.value, part.footprint].filter(Boolean).join(', ');
</script>

<template>
  <section class="stack">
    <p v-if="board.problem" class="problem" role="alert">{{ board.problem }}</p>
    <div v-if="board.busy" class="working">
      <span role="status">{{ board.stage || 'Working on the board' }}…</span><button type="button" @click="board.stop()">Stop</button>
    </div>
    <p v-if="!board.hasBoard">This project has no board yet. Open its .kicad_pcb file in KiCad once, then look again.</p>
    <p v-else-if="!board.difference && board.reading" class="quiet">Comparing the board with the schematic…</p>

    <template v-if="board.placed">
      <p role="status"><i class="dot" aria-hidden="true" /> <b>The board is up to date with the schematic.</b> {{ board.placed.changes.join('. ') }}.</p>
      <p class="quiet">{{ board.placed.inKiCad ? 'It is not saved yet. Edit > Undo in the PCB Editor takes it back.' : 'It is saved in the board’s file.' }}{{ board.placed.hasNewParts ? ' New parts are at the corner of the page and have to be placed and connected.' : '' }}</p>
    </template>

    <div v-if="board.draft" class="card approval">
      <h3>Proposed change</h3>
      <p class="quiet">Not on your board yet</p>
      <DraftPreview :draft="board.draft" />
      <div class="row">
        <button type="button" class="primary" :disabled="board.busy" @click="board.place()">Place in KiCad</button>
        <button type="button" :disabled="board.busy" @click="board.discard()">Discard</button>
      </div>
    </div>

    <template v-else-if="board.difference">
      <p v-if="!board.count && !board.placed"><b>The board has the parts and nets of the schematic.</b></p>
      <template v-if="board.difference.new.length">
        <h3>In the schematic, but not on the board</h3>
        <ul class="list">
          <li v-for="part in board.difference.new" :key="part.reference">
            <span class="what"><b>{{ part.reference }}</b> <span class="quiet">{{ about(part) }}</span></span>
            <button type="button" @click="design.show([part.reference], [], [], false)">Show in KiCad</button>
          </li>
        </ul>
      </template>
      <template v-if="board.difference.without_footprint.length">
        <h3>Without a footprint</h3>
        <ul class="list">
          <li v-for="part in board.difference.without_footprint" :key="part.reference">
            <span class="what"><b>{{ part.reference }}</b> <span class="quiet">{{ part.value }}. It needs a footprint in the schematic before the board can have it</span></span>
            <button type="button" @click="design.show([part.reference], [], [], false)">Show in KiCad</button>
          </li>
        </ul>
      </template>
      <template v-if="board.difference.changed.length">
        <h3>Not like in the schematic</h3>
        <ul class="list">
          <li v-for="part in board.difference.changed" :key="part.reference">
            <span class="what"><b>{{ part.reference }}</b> <span class="quiet">{{ part.what.join(', ') }}</span></span>
            <button type="button" @click="design.show([part.reference], [], [], true)">Show in KiCad</button>
          </li>
        </ul>
      </template>
      <template v-if="board.difference.gone.length">
        <h3>On the board, but not in the schematic</h3>
        <ul class="list">
          <li v-for="part in board.difference.gone" :key="part.reference">
            <span class="what"><b>{{ part.reference }}</b> <span class="quiet">{{ about(part) }}</span></span>
            <button type="button" @click="design.show([part.reference], [], [], true)">Show in KiCad</button>
          </li>
        </ul>
        <label class="option"><input v-model="removeToo" type="checkbox"> Remove them with the update</label>
      </template>
      <div class="row">
        <button
          v-if="board.count" type="button" class="primary" :disabled="board.busy || board.count === board.difference.without_footprint.length"
          @click="board.draftUpdate(removeToo)"
        >Draft the board update</button>
        <button type="button" :disabled="board.busy || board.reading" @click="board.read()">Look again</button>
        <span v-if="board.count" class="quiet">You see the board with the change before it is placed.</span>
      </div>
    </template>
    <div v-else-if="!board.reading" class="row"><button type="button" @click="board.read()">Look again</button></div>
  </section>
</template>
