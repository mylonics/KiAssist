<script setup lang="ts">
/** What happens with the part: where it goes, placing it, and what is left to do then. */
import { computed, nextTick, ref } from 'vue';
import { useBoard } from '../../composables/useBoard';
import { useDesign } from '../../composables/useDesign';
import { useKiCad } from '../../composables/useKiCad';
import { useObserved } from '../../composables/useObserved';
import { partsPage } from '../../composables/usePartsPage';
import { useProject } from '../../composables/useProject';
import { useProviders } from '../../composables/useProviders';
import { useWindow } from '../../composables/useWindow';
import { backend } from '../../shared/backend';
import { connectRequest, count, KEEP, listed } from '../../shared/partWork';

const NEW = '+new';

const page = useObserved(partsPage);
const { references, schematicOpen } = useKiCad();
const { project } = useProject();
const { currentProviderInfo } = useProviders();
const { ask, page: shownPage } = useWindow();
const { tab } = useDesign();

const part = computed(() => page.value.part);
const outcome = computed(() => page.value.outcome);
const near = computed(() => references.value[0] ?? '');
const canAsk = computed(() => Boolean(currentProviderInfo.value?.ready));

/** Show how the board gets the part, on the page about it. */
function draftBoard() {
  tab.value = 'board';
  shownPage.value = 'design';
  void useBoard().draftUpdate();
}

// ------------------------------------------------------------ where it goes
const target = computed(() => page.value.target || page.value.targets?.usual || 'project');
const targets = computed(() => {
  const { targets: known, part: now } = page.value;
  const found = [
    ...(project.value ? [{ id: 'project', name: 'this project' }] : []),
    ...(known?.libraries ?? []).map(one => ({ id: one.id, name: one.id })),
    ...(now?.can_keep ? [{ id: KEEP, name: 'KiCad’s libraries, as it is' }] : []),
  ];
  if (!found.some(one => one.id === target.value)) found.push({ id: target.value, name: target.value === 'project' ? 'a project' : page.value.library || target.value });
  return found;
});
const libId = computed(() => {
  const now = part.value;
  if (!now) return '';
  if (target.value === KEEP) return now.symbol_from;
  return page.value.library ? `${page.value.library}:${now.name}` : '';
});

const naming = ref(false);
const newName = ref('');
const nameProblem = ref('');
const nameBox = ref<HTMLInputElement | null>(null);
async function chooseTarget(event: Event) {
  const select = event.target as HTMLSelectElement;
  if (select.value !== NEW) {
    partsPage.setTarget(select.value);
    return;
  }
  select.value = target.value;
  naming.value = true;
  nameProblem.value = '';
  await nextTick();
  nameBox.value?.focus();
}
async function makeLibrary() {
  nameProblem.value = await partsPage.newLibrary(newName.value);
  if (nameProblem.value) return;
  naming.value = false;
  newName.value = '';
}

// ----------------------------------------------------------------- placing
const reason = computed(() => {
  if (part.value && !part.value.has_symbol) return 'There is no symbol to place.';
  if (!project.value) return 'Open a project to place it.';
  return page.value.targetProblem;
});
const placeLabel = computed(() => {
  if (part.value?.mismatch) return 'Place it anyway';
  const place = near.value ? `lace next to ${near.value}` : 'lace in schematic';
  const { comparison, existing, savedAs } = page.value;
  if (!comparison || savedAs || existing === 'use') return `P${place}`;
  return existing === 'update' ? `Update and p${place}` : existing === 'replace' ? `Replace and p${place}` : `Save and p${place}`;
});
/** Parts of the same kind that are selected, or that a part is looked for, can take its number. */
const sameKind = computed(() => {
  const { wanted, part: now } = page.value;
  const selected = wanted ?? page.value.selected;
  if (!selected || !now || !(now.mpn || now.lcsc)) return null;
  // Libraries name a kind differently, such as LED and D, and then the user knows what they looked for.
  const fits = Boolean(wanted) || selected.references.every(reference => reference.replace(/\d.*$/, '') === now.prefix);
  return fits && selected.mpn.toUpperCase() !== now.mpn.toUpperCase() ? selected : null;
});
/** The part was looked for because of them, so taking its number is what the user came for. */
const meant = computed(() => Boolean(sameKind.value) && (Boolean(page.value.wanted) || page.value.searched === sameKind.value?.search));
const useTitle = computed(() => `Writes ${part.value?.mpn || part.value?.lcsc} into the symbol. Its footprint stays`);
function backToList() {
  partsPage.forgetWanted();
  tab.value = 'parts';
  shownPage.value = 'design';
}
const left = computed(() => (outcome.value?.kind === 'placed' ? outcome.value.left : null));
const leftText = computed(() => {
  const now = left.value;
  if (!now) return '';
  const open = now.openPins.length;
  return [
    now.missingUnits.length ? `${count(now.missingUnits.length, 'unit')} ${now.missingUnits.length > 1 ? 'are' : 'is'} not placed.` : '',
    open ? `${open === now.pins ? `Its ${count(open, 'pin')}` : `${open} of its ${now.pins} pins`} ${open > 1 ? 'are' : 'is'} not connected.` : '',
    now.hasBoard ? 'It is not on the board yet.' : '',
  ].filter(Boolean).join(' ');
});
const show = (names: string[]) => void backend.show_in_kicad(names, [], [], false).catch(() => null);
</script>

<template>
  <div v-if="page.busy || page.problem || outcome || part && !page.comparing" :class="['foot', { now: outcome }]">
    <p v-if="page.problem && !page.busy" class="problem wide" role="alert">{{ page.problem }}</p>
    <p v-for="warning in outcome ? page.warnings : []" :key="warning" class="warning wide">{{ warning }}</p>

    <template v-if="page.busy">
      <span class="to" role="status">{{ page.stage || 'Working' }}{{ /[….]$/.test(page.stage) ? '' : '…' }}</span>
      <button type="button" @click="partsPage.stop()">Stop</button>
    </template>

    <template v-else-if="outcome?.kind === 'placed'">
      <span class="to" role="status">
        <b>{{ outcome.reference }} is in the schematic{{ outcome.near ? `, next to ${outcome.near}` : '' }}.</b>
        <span class="quiet">{{ outcome.inFile ? ' It is saved in the file, because the schematic is not open in KiCad.' : '' }} {{ leftText || (left ? '' : 'Looking at what is left to do…') }}</span>
      </span>
      <button v-if="left?.missingUnits.length" type="button" @click="partsPage.placeMissingUnits()">Place {{ left.missingUnits.length > 1 ? 'the others' : 'the other one' }}</button>
      <button v-if="canAsk && left?.openPins.length" type="button" @click="ask(connectRequest(outcome.reference), `Draft the connections of ${outcome.reference}`)">Draft its connections</button>
      <button v-if="left?.hasBoard" type="button" @click="draftBoard">Draft the board update</button>
      <button v-if="!outcome.inFile" type="button" @click="show([outcome.reference])">Show</button>
      <button v-if="outcome.draftId" type="button" @click="partsPage.undo(outcome.draftId)">Undo</button>
      <button type="button" class="link" @click="partsPage.back()">{{ part ? 'Again' : 'Close' }}</button>
    </template>

    <template v-else-if="outcome?.kind === 'used'">
      <span class="to" role="status"><b>{{ listed(outcome.references) }} {{ outcome.references.length > 1 ? 'have' : 'has' }} the part number {{ outcome.number }} now.</b></span>
      <button v-if="outcome.draftId" type="button" @click="partsPage.undo(outcome.draftId)">Undo</button>
      <button v-if="page.wanted" type="button" class="primary" @click="backToList">Back to the parts list</button>
      <button v-else type="button" class="link" @click="partsPage.back()">Back to the part</button>
    </template>

    <template v-else-if="part">
      <form v-if="naming" class="to row" @submit.prevent="makeLibrary" @keydown.esc="naming = false">
        <input ref="nameBox" v-model="newName" class="field name" aria-label="Name of the new library" placeholder="Name, such as MyParts">
        <button :disabled="!newName.trim()">Use it</button>
        <button type="button" @click="naming = false">Cancel</button>
        <span v-if="nameProblem" class="problem" role="alert">{{ nameProblem }}</span>
        <span v-else class="quiet">The first part that is saved makes the library.</span>
      </form>
      <span v-else class="to">
        <template v-if="outcome?.kind === 'saved'"><b role="status">Saved as {{ outcome.libId }}.</b></template>
        <template v-else>
          <label><span class="quiet">{{ target === KEEP ? 'Stays in' : 'Goes into' }}</span>{{ ' ' }}<select :value="target" @change="chooseTarget">
            <option v-for="one in targets" :key="one.id" :value="one.id">{{ one.name }}</option>
            <option :value="NEW">a new library…</option>
          </select></label>
          <template v-if="libId">{{ ' ' }}<span class="quiet">as</span> <span class="mono">{{ libId }}</span></template>
        </template>
        <br v-if="reason || (!schematicOpen && part.has_symbol)">
        <span v-if="reason" class="quiet">{{ reason }}</span>
        <span v-else-if="!schematicOpen && part.has_symbol" class="quiet">The schematic is not open in KiCad, so the part goes into its file.</span>
      </span>
      <!-- The main button is always the last one. -->
      <button v-if="sameKind && !meant" type="button" :title="useTitle" @click="partsPage.useFor(sameKind.references)">Use for {{ listed(sameKind.references) }}</button>
      <button
        v-if="target !== KEEP && outcome?.kind !== 'saved'" type="button"
        :disabled="Boolean(page.targetProblem) || Boolean(page.comparison) && page.existing === 'use'" @click="partsPage.save()"
      >Only save</button>
      <button type="button" :class="{ primary: !meant }" :disabled="Boolean(reason)" @click="partsPage.place(near)">{{ placeLabel }}</button>
      <button
        v-if="sameKind && meant" type="button" class="primary" :title="useTitle"
        @click="partsPage.useFor(sameKind.references)"
      >Use for {{ listed(sameKind.references) }}</button>
    </template>
  </div>
</template>

<style scoped>
.foot {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  padding: 10px 16px;
  border-top: 1px solid var(--line);
}
.foot.now {
  background: var(--tint);
}
.to {
  flex: 1;
  min-width: 220px;
  overflow-wrap: anywhere;
}
.wide {
  flex: 1 1 100%;
}
select {
  max-width: 240px;
  padding: 2px 6px;
  font-weight: 600;
}
.name {
  flex: none;
  width: 200px;
}
</style>
