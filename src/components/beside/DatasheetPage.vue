<script setup lang="ts">
/** A page of a datasheet, with what the assistant read there marked. */
import { computed, nextTick, ref, watch } from 'vue';
import type { SheetPage } from '../../types/backend';
import { backend } from '../../shared/backend';
import type { SheetPlace } from '../../shared/sheets';
import MarkedPicture from '../chat/MarkedPicture.vue';

const props = defineProps<{ place: SheetPlace }>();
const emit = defineEmits<{ turn: [page: number] }>();

const shown = ref<SheetPage | null>(null);
const problem = ref('');
const loading = ref(false);
const area = ref<HTMLElement | null>(null);
/** 1 is as wide as the window. */
const zoom = ref(1);

let last = 0;
watch(() => [props.place.id, props.place.page, props.place.question] as const, async ([id, page, question]) => {
  const mine = ++last;
  loading.value = true;
  problem.value = '';
  const result = await backend.get_datasheet_page(id, page, question).catch(() => null);
  if (mine !== last) return;
  loading.value = false;
  if (!result?.picture) {
    problem.value = result?.error || 'This page could not be read.';
    return;
  }
  shown.value = result as SheetPage;
  await nextTick();
  toMark();
}, { immediate: true });

/** Show the first thing that is marked, or the top of the page. */
function toMark() {
  const view = area.value;
  if (!view || !shown.value) return;
  const { picture: { marks, width } } = shown.value;
  const [first] = [...marks].sort((a, b) => a.y - b.y);
  const scale = view.scrollWidth / width;
  view.scrollTo(first ? { top: first.y * scale - 60, left: (first.x + first.width / 2) * scale - view.clientWidth / 2 } : { top: 0, left: 0 });
}
async function magnify(factor: number) {
  const view = area.value!;
  const middle = [(view.scrollLeft + view.clientWidth / 2) / view.scrollWidth, (view.scrollTop + view.clientHeight / 2) / view.scrollHeight];
  zoom.value = Math.min(4, Math.max(0.5, zoom.value * factor));
  await nextTick();
  view.scrollTo({ left: middle[0] * view.scrollWidth - view.clientWidth / 2, top: middle[1] * view.scrollHeight - view.clientHeight / 2 });
}

const pages = computed(() => (shown.value?.id === props.place.id ? shown.value.pages : 0));
function turn(page: number) {
  if (page !== props.place.page && page >= 1 && page <= (pages.value || page)) emit('turn', page);
}
function typed(event: Event) {
  const input = event.target as HTMLInputElement;
  const page = Math.round(Number(input.value));
  if (page >= 1) turn(Math.min(page, pages.value || page));
  input.value = String(props.place.page);
}
</script>

<template>
  <div class="sheet">
    <div class="sheet-tools">
      <b>{{ place.title }}</b>
      <span class="row">
        <button type="button" aria-label="Page before" :disabled="place.page <= 1" @click="turn(place.page - 1)">‹</button>
        <label>Page <input :value="place.page" type="number" min="1" :max="pages || undefined" @change="typed"></label>
        <span v-if="pages">of {{ pages }}</span>
        <button type="button" aria-label="Next page" :disabled="Boolean(pages) && place.page >= pages" @click="turn(place.page + 1)">›</button>
      </span>
      <span class="group">
        <button type="button" aria-label="Larger" :disabled="zoom >= 4" @click="magnify(1.4)">+</button>
        <button type="button" aria-label="Smaller" :disabled="zoom <= 0.5" @click="magnify(1 / 1.4)">−</button>
      </span>
    </div>
    <p v-if="problem" class="problem" role="alert">{{ problem }}</p>
    <div v-if="shown && !problem" ref="area" :class="['paper', { loading }]" tabindex="0" :aria-busy="loading">
      <MarkedPicture :picture="shown.picture" whole :label="`Page ${shown.page} of ${shown.title}`" :style="{ width: `${zoom * 100}%` }" />
    </div>
    <p v-else-if="!problem" class="quiet">The page is drawn…</p>
    <p v-if="shown && !problem && (shown.picture.marks.length || shown.address)" class="row sheet-end">
      <span v-if="shown.picture.marks.length" class="quiet">Marked: what the assistant read.</span>
      <a v-if="shown.address" :href="`${shown.address}#page=${place.page}`" target="_blank" rel="noopener">Open the PDF</a>
    </p>
  </div>
</template>

<style scoped>
.sheet {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
}
.sheet > p {
  padding: 8px 12px;
}
.sheet-tools {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  align-items: center;
  padding: 8px 12px;
}
.sheet-tools b {
  flex: 1 1 140px;
  overflow-wrap: anywhere;
}
input {
  width: 58px;
}
.paper {
  flex: 1;
  min-height: 0;
  overflow: auto;
  border-block: 1px solid var(--line);
  background: var(--raised);
}
.paper.loading svg {
  opacity: 0.5;
}
.paper svg {
  display: block;
  margin-inline: auto;
  background: #fff;
}
.sheet-end a {
  margin-inline-start: auto;
}
</style>
