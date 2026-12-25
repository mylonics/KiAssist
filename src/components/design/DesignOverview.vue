<script setup lang="ts">
/** What stands between the user and the order of the board. */
import { computed, onMounted, ref } from 'vue';
import { useBoard } from '../../composables/useBoard';
import { useDesign, type DesignTab } from '../../composables/useDesign';
import { useObserved } from '../../composables/useObserved';
import { useProviders } from '../../composables/useProviders';
import { useWindow } from '../../composables/useWindow';
import { errorsOf, isUnrouted, mistakesOf } from '../../shared/findings';
import { count, someOf } from '../../shared/partWork';
import DesignFinding from './DesignFinding.vue';

const SHOWN = 5;

const design = useDesign();
const { tab, review, requirements, bom, orderCheck, accepted, versions, noVersions, busy, rails } = design;
const board = useObserved(useBoard());
const { providerReady } = useProviders();
const { ask } = useWindow();

onMounted(async () => {
  void board.value.read();
  if (!bom.value && !busy.value) await design.loadBom(false);
  if (!versions.value && !busy.value) await design.loadVersions();
});

const errors = computed(() => errorsOf(review.value?.findings ?? []));
/** What the last check says about the tracks. */
const unrouted = computed(() => {
  const number = review.value?.findings.filter(isUnrouted).length ?? 0;
  return number ? `${count(number, 'connection')} ${number === 1 ? 'is' : 'are'} not routed yet` : '';
});
const day = (date: string) => new Date(date).toLocaleDateString(undefined, { dateStyle: 'medium' });

interface Row { id: DesignTab; name: string; state: string; tone?: 'good' | 'bad' | 'warn' | 'quiet'; about: string }

const check = computed<Omit<Row, 'id' | 'name'>>(() => {
  const about = 'ERC, DRC, supplies and your requirements';
  const now = review.value;
  if (now?.running) return { state: 'Checking…', about: now.stage };
  if (!now?.finished) return { state: 'Not checked', tone: 'quiet', about };
  const hints = mistakesOf(now.findings).length - errors.value.length;
  return {
    state: errors.value.length ? count(errors.value.length, 'error') : 'No errors', tone: errors.value.length ? 'bad' : 'good',
    about: `${about}. ${hints ? count(hints, 'hint') : 'No hints'}`,
  };
});
const boardRow = computed<Omit<Row, 'id' | 'name'>>(() => {
  const { difference, hasBoard, count: open, reading } = board.value;
  if (!hasBoard) return { state: 'No board', tone: 'quiet', about: 'The project has a schematic only' };
  if (!difference) return { state: reading ? 'Comparing…' : 'Not known', tone: 'quiet', about: board.value.problem || 'What it has to get from the schematic' };
  if (!open && unrouted.value) return { state: 'To route', tone: 'quiet', about: `It has the parts and nets of the schematic. ${unrouted.value}` };
  if (!open) return { state: 'Up to date', tone: 'good', about: 'It has the parts and nets of the schematic' };
  const missing = [...difference.new, ...difference.without_footprint].map(part => part.reference);
  const others = open - missing.length;
  return { state: `${open} to update`, tone: 'warn', about: [
    missing.length ? `${someOf(missing)} ${missing.length > 1 ? 'are' : 'is'} in the schematic but not on the board` : '',
    others ? `${count(others, 'part')} not like in the schematic` : '',
    unrouted.value,
  ].filter(Boolean).join('. ') };
});
const partsRow = computed<Omit<Row, 'id' | 'name'>>(() => {
  if (!bom.value) return { state: busy.value ? 'Reading…' : 'Not read', tone: 'quiet', about: 'What has to be bought, with stock and prices' };
  const { missing, missing_besides_numbers: more, lines, part_count } = bom.value;
  if (!lines.length) return { state: 'No parts', tone: 'quiet', about: 'There is nothing to buy' };
  const open = lines.filter(line => !line.mpn && !line.lcsc).flatMap(line => line.references);
  if (missing.length) return { state: `${missing.length} missing`, tone: 'warn', about: [
    open.length ? `${someOf(open)} ${open.length > 1 ? 'have' : 'has'} no part number` : '',
    more.length > 1 ? `${more[0]} And ${more.length - 1} more` : more[0],
  ].filter(Boolean).join('. ') };
  return { state: 'Complete', tone: 'good', about: `${count(part_count, 'part')} on each board, all with a part number` };
});
const order = computed<Omit<Row, 'id' | 'name'>>(() => {
  const open = orderCheck.value?.items.filter(item => item.status === 'blocker' && !accepted.value[item.id]) ?? [];
  if (orderCheck.value && !open.length) return { state: 'Ready', tone: 'good', about: 'The files for the board maker can be made' };
  if (open.length) return { state: 'Waits', tone: 'quiet', about: `${count(open.length, 'thing')} ${open.length > 1 ? 'stand' : 'stands'} in the way: ${open[0].message}` };
  if (errors.value.length || unrouted.value) return { state: 'Waits', tone: 'quiet', about: [
    errors.value.length ? `${count(errors.value.length, 'error')} of the check ${errors.value.length > 1 ? 'stand' : 'stands'} in the way` : '', unrouted.value,
  ].filter(Boolean).join('. ') };
  return { state: 'Not checked', tone: 'quiet', about: 'Compares the board with what its maker can make, then makes the files' };
});
const versionsRow = computed<Omit<Row, 'id' | 'name'>>(() => {
  const [last] = versions.value ?? [];
  if (!last) return { state: versions.value ? 'None' : 'Not read', tone: 'quiet', about: noVersions.value || 'What changed since an earlier version' };
  return { state: count(versions.value!.length, 'commit'), tone: 'quiet', about: `The last one is “${last.subject}”, ${day(last.date)}` };
});
const rows = computed<Row[]>(() => [
  { id: 'check', name: 'Check', ...check.value },
  { id: 'board', name: 'Board', ...boardRow.value },
  { id: 'parts', name: 'Parts list', ...partsRow.value },
  { id: 'order', name: 'Order', ...order.value },
  { id: 'versions', name: 'Versions', ...versionsRow.value },
  { id: 'supplies', name: 'Supplies and pins', state: rails.value ? `${rails.value.length} ${rails.value.length === 1 ? 'supply' : 'supplies'}` : '', tone: 'quiet', about: 'What makes each supply and what hangs on it, and the pins of a part' },
]);

const adding = ref(false);
const wish = ref('');
/** The assistant turns the words into something that can be checked. */
function add() {
  ask(`Keep this as a requirement of this design, so that every draft and check is held against it: ${wish.value.trim()}`, `Keep as a requirement: ${wish.value.trim()}`);
  adding.value = false;
  wish.value = '';
}
</script>

<template>
  <section class="stack">
    <ul class="list">
      <li v-for="row in rows" :key="row.id">
        <span :class="['state', row.tone]">{{ row.state }}</span>
        <span class="what"><b>{{ row.name }}</b><br><span class="quiet">{{ row.about }}</span></span>
        <button type="button" :aria-label="`Open ${row.name}`" @click="tab = row.id">Open</button>
      </li>
    </ul>

    <template v-if="errors.length">
      <h3>Errors</h3>
      <ul class="list"><DesignFinding v-for="finding in errors.slice(0, SHOWN)" :key="finding.id" :finding="finding" /></ul>
      <p v-if="errors.length > SHOWN"><button type="button" class="link" @click="tab = 'check'">{{ errors.length - SHOWN }} more</button></p>
    </template>

    <div class="row">
      <h3>Your requirements</h3>
      <button v-if="!adding" type="button" class="link" :disabled="!providerReady" :title="providerReady ? '' : 'The assistant writes it down, and none is set up'" @click="adding = true">Add one</button>
    </div>
    <form v-if="adding" class="row" @submit.prevent="add" @keydown.esc="adding = false">
      <input v-model="wish" class="field" autofocus aria-label="Requirement" placeholder="Only 0603 or larger, at least 100 µF on +5V">
      <button class="primary" :disabled="!wish.trim()">Add</button>
      <button type="button" @click="adding = false">Cancel</button>
    </form>
    <ul v-if="requirements.length" class="list">
      <li v-for="requirement in requirements" :key="requirement.id">
        <span class="what">{{ requirement.text }}</span>
        <button type="button" class="link" @click="design.removeRequirement(requirement.id)">Remove</button>
      </li>
    </ul>
    <p v-else class="quiet">None yet. Every draft and every check is held against them.</p>
  </section>
</template>

<style scoped>
form .field {
  flex: 1;
}
</style>
