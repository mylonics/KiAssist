<script setup lang="ts">
/** What stands in the way of ordering the board, and the files for the order. */
import { computed, reactive, ref } from 'vue';
import type { OrderCheck } from '../../types/backend';
import { useDesign } from '../../composables/useDesign';

type Item = OrderCheck['items'][number];

const emit = defineEmits<{ ask: [text: string] }>();
const design = useDesign();
const { orderCheck, orderFiles, accepted, busy, outdated } = design;

const options = reactive({ jlcpcb: false, drawing: true, step: true });
const WORDS = { blocker: 'In the way', warning: 'Look at it', ok: 'Fine' } as const;
const open = computed(() => (orderCheck.value?.items ?? []).filter(item => item.status === 'blocker' && !accepted.value[item.id]));
const fine = computed(() => (orderCheck.value?.items ?? []).filter(item => item.status === 'ok'));
const others = computed(() => (orderCheck.value?.items ?? []).filter(item => item.status !== 'ok'));

const accepting = ref('');
const reason = ref('');
function accept(item: Item) {
  if (!reason.value.trim()) return;
  accepted.value = { ...accepted.value, [item.id]: reason.value.trim() };
  accepting.value = '';
}
function withdraw(item: Item) {
  accepted.value = Object.fromEntries(Object.entries(accepted.value).filter(([id]) => id !== item.id));
}
const solve = (item: Item) => emit('ask', [
  `This stands in the way of ordering the board. Solve it as a draft: ${item.message}`,
  item.evidence.length ? `Evidence: ${item.evidence.join('; ')}` : '',
  'If it cannot be solved with a draft, tell me what to do in KiCad.',
].filter(Boolean).join('\n'));

const size = (bytes: number) => (bytes < 10_000 ? `${bytes} B` : bytes < 1e6 ? `${Math.round(bytes / 1000)} kB` : `${(bytes / 1e6).toFixed(1)} MB`);
</script>

<template>
  <section>
    <p class="quiet">Checks the board against its schematic, the design rules and the limits of the board maker, then makes the files for the order.</p>
    <div class="row">
      <button :class="['button', { primary: !orderCheck || outdated.order }]" :disabled="busy" @click="design.checkOrder()">
        {{ orderCheck ? 'Check again' : 'Check the board' }}
      </button>
    </div>
    <template v-if="orderCheck">
      <p v-if="outdated.order" class="notice">The design changed after this check. It is checked again before files are made.</p>
      <p><b>{{ orderCheck.summary }}</b></p>
      <ul class="items">
        <li v-for="item in others" :key="item.id" :class="accepted[item.id] ? 'accepted' : item.status">
          <p><b>{{ accepted[item.id] ? 'Accepted' : WORDS[item.status] }}</b> {{ item.message }}</p>
          <ul v-if="item.evidence.length" class="lines quiet"><li v-for="fact in item.evidence" :key="fact">{{ fact }}</li></ul>
          <template v-if="item.status === 'blocker'">
            <p v-if="accepted[item.id]" class="quiet">
              {{ accepted[item.id] }} <button class="link" @click="withdraw(item)">Take back</button>
            </p>
            <form v-else-if="accepting === item.id" class="row" @submit.prevent="accept(item)" @keydown.esc="accepting = ''">
              <input v-model="reason" class="field wide" autofocus required aria-label="Why is it fine?" placeholder="Why is it fine? This is kept with the files." />
              <button class="button small">Accept</button>
              <button type="button" class="button small" @click="accepting = ''">Cancel</button>
            </form>
            <div v-else class="row">
              <button class="button small" @click="solve(item)">Fix as a draft</button>
              <button class="button small" @click="accepting = item.id; reason = ''">Accept with a reason</button>
            </div>
          </template>
        </li>
      </ul>
      <details v-if="fine.length">
        <summary>Fine ({{ fine.length }})</summary>
        <ul class="lines"><li v-for="item in fine" :key="item.id">{{ item.message }}</li></ul>
      </details>
      <details v-if="orderCheck.not_checked.length" open>
        <summary>Not checked ({{ orderCheck.not_checked.length }})</summary>
        <ul class="lines"><li v-for="line in orderCheck.not_checked" :key="line">{{ line }}</li></ul>
      </details>
      <p class="quiet">Limits: {{ orderCheck.limits.name }}, read on {{ orderCheck.limits.date }}.</p>

      <h3 class="second">Files for the order</h3>
      <div class="row">
        <label><input v-model="options.jlcpcb" type="checkbox" /> Parts list and positions for JLCPCB</label>
        <label><input v-model="options.drawing" type="checkbox" /> Drawing (PDF)</label>
        <label><input v-model="options.step" type="checkbox" /> 3D model (STEP)</label>
      </div>
      <div class="row">
        <button class="button primary" :disabled="busy || open.length > 0" @click="design.makeOrder(options)">Make the files</button>
        <span v-if="open.length" class="quiet">Solve or accept what is in the way first.</span>
      </div>
    </template>

    <div v-if="orderFiles" class="made">
      <p role="status"><b>{{ orderFiles.summary }}</b></p>
      <ul v-if="orderFiles.notes.length || orderFiles.warnings.length" class="lines notice">
        <li v-for="line in [...orderFiles.notes, ...orderFiles.warnings]" :key="line">{{ line }}</li>
      </ul>
      <div class="scroll">
        <table>
          <tbody><tr v-for="file in orderFiles.files" :key="file.name"><td>{{ file.name }}</td><td class="quiet">{{ file.what }}</td><td class="number">{{ size(file.bytes) }}</td></tr></tbody>
        </table>
      </div>
      <details v-if="orderFiles.settings.length">
        <summary>How they were made</summary>
        <ul class="lines"><li v-for="line in orderFiles.settings" :key="line">{{ line }}</li></ul>
      </details>
      <div class="row"><button class="button" @click="design.openFolder(orderFiles.folder)">Show the folder</button></div>
      <p class="quiet">KiAssist sends nothing to a board maker. Look at the files in a Gerber viewer before you upload them.</p>
    </div>
  </section>
</template>

<style scoped src="./design.css"></style>
<style scoped>
.items > li {
  display: flex;
  flex-direction: column;
  gap: 0.375rem;
  padding: 0.5rem 0 0.625rem 0.625rem;
  border-left: 3px solid var(--border-color);
}
.items > li + li {
  margin-top: 0.5rem;
}
.items > .blocker {
  border-color: #b91c1c;
}
.items > .warning {
  border-color: #b45309;
}
.second {
  margin: 1rem 0 0;
}
.made {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  padding-top: 0.75rem;
}
</style>
