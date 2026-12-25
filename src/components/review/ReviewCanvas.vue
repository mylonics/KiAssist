<script setup lang="ts">
/** The drawing of a draft, large: before and after, and a place for comments. */
import { computed, ref, watch } from 'vue';
import { backend } from '../../shared/backend';
import type { DraftPicture, PictureComment } from '../../types/backend';
import PictureViewer from './PictureViewer.vue';

const props = defineProps<{ draftId: string; /** Missing when nobody asks for some. */ comments?: PictureComment[] }>();
const emit = defineEmits<{ comment: [comment: PictureComment] }>();

const side = ref<'before' | 'after'>('after');
const marks = ref(true);
const commenting = ref(false);
const sheet = ref(0);

/** Of the current draft; missing while they load. */
const pictures = ref<{ before?: DraftPicture[]; after?: DraftPicture[] }>({});
async function load(which: 'before' | 'after') {
  const { draftId } = props;
  if (pictures.value[which]) return;
  const found = which === 'after'
    ? (await backend.get_draft(draftId).catch(() => null))?.draft?.pictures
    : (await backend.get_draft_before(draftId).catch(() => null))?.pictures;
  if (draftId === props.draftId) pictures.value = { ...pictures.value, [which]: found ?? [] };
}
watch(() => props.draftId, () => {
  pictures.value = {};
  void load(side.value);
}, { immediate: true });
watch(side, load);

const shown = computed(() => pictures.value[side.value]);
const picture = computed(() => shown.value?.[Math.min(sheet.value, shown.value.length - 1)]);

function pick(x: number, y: number) {
  emit('comment', { title: picture.value!.title, x, y, text: '' });
  commenting.value = false;
}
</script>

<template>
  <div v-if="!picture" class="viewer loading">{{ shown ? 'There is no picture of this change.' : 'Drawing…' }}</div>
  <PictureViewer v-else :picture="picture" :marks="marks" :picking="commenting" :comments="comments ?? []" @pick="pick">
    <span class="group" role="group" aria-label="What to show">
      <button type="button" :aria-pressed="side === 'before'" @click="side = 'before'">Before</button>
      <button type="button" :aria-pressed="side === 'after'" @click="side = 'after'">After</button>
    </span>
    <span class="group">
      <button type="button" :aria-pressed="marks" @click="marks = !marks">Marks</button>
      <button v-if="comments" type="button" :aria-pressed="commenting" @click="commenting = !commenting">{{ commenting ? 'Click a place' : 'Comment' }}</button>
    </span>
    <span v-if="shown!.length > 1" class="group" role="group" aria-label="Sheets">
      <button v-for="(entry, index) in shown!" :key="index" type="button" :aria-pressed="index === sheet" @click="sheet = index">{{ entry.title }}</button>
    </span>
  </PictureViewer>
</template>
