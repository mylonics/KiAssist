<script setup lang="ts">
/** What a draft would change in a schematic or board: picture, nets and checks. */
import { computed, ref, watch } from 'vue';
import type { DraftPicture, DraftSummary } from '../../types/backend';
import { backend } from '../../shared/backend';
import { checkResult, isIssue } from '../../shared/drafts';
import MarkedPicture from './MarkedPicture.vue';

const props = defineProps<{ draft: DraftSummary }>();

const pictures = ref<DraftPicture[] | null>(null);
const current = ref(0);
const whole = ref(false);
watch(() => props.draft.draft_id, async (id) => {
  pictures.value = props.draft.pictures ?? null;
  current.value = 0;
  whole.value = false;
  if (pictures.value) return;
  const result = await backend.get_draft(id).catch(() => null);
  if (id === props.draft.draft_id) pictures.value = result?.draft?.pictures ?? [];
}, { immediate: true });

const picture = computed<DraftPicture | undefined>(() => pictures.value?.[current.value]);
</script>

<template>
  <figure v-if="picture">
    <div class="picture"><MarkedPicture :picture="picture" :whole="whole" :label="`${picture.title} with the changes marked`" /></div>
    <figcaption class="row">
      <template v-if="pictures!.length > 1">
        <button v-for="(entry, index) in pictures!" :key="index" type="button" class="link" :aria-pressed="index === current" @click="current = index">{{ entry.title }}</button>
      </template>
      <button type="button" class="link push" @click="whole = !whole">{{ whole ? 'Zoom to the change' : 'Whole page' }}</button>
    </figcaption>
  </figure>
  <!-- As high as the picture, so that nothing moves when it arrives. -->
  <div v-else-if="pictures === null" class="picture loading">Drawing the change…</div>

  <ul class="changes"><li v-for="(change, index) in draft.changes" :key="index">{{ change }}</li></ul>
  <p v-if="draft.left_out.length" class="quiet">Left out: {{ draft.left_out.join('; ') }}</p>
  <p v-for="warning in draft.warnings" :key="warning" class="warning">{{ warning }}</p>
  <details v-if="draft.about?.length" class="more" open>
    <summary>Good to know</summary>
    <ul><li v-for="line in draft.about" :key="line">{{ line }}</li></ul>
  </details>
  <details v-if="draft.hard_to_read?.length" class="more">
    <summary>Hard to read</summary>
    <ul><li v-for="line in draft.hard_to_read" :key="line">{{ line }}</li></ul>
  </details>
  <details v-if="draft.new_issues.length" class="more" open>
    <summary>What {{ draft.check }} finds</summary>
    <ul>
      <li v-for="(issue, index) in draft.new_issues" :key="index">
        <template v-if="isIssue(issue)"><b>{{ issue.severity }}</b> {{ issue.message }}{{ issue.items.length ? `: ${issue.items.join(', ')}` : '' }}</template>
        <template v-else>{{ issue }}</template>
      </li>
    </ul>
  </details>
  <p v-else class="quiet">{{ checkResult(draft) }}</p>
  <details v-if="draft.nets.length" class="more">
    <summary>Nets that change{{ draft.only_nets?.length ? `: only ${draft.only_nets.join(', ')}` : '' }}</summary>
    <ul><li v-for="net in draft.nets" :key="net">{{ net }}</li></ul>
  </details>
</template>

<style scoped>
.link[aria-pressed='true'] {
  color: inherit;
  font-weight: 600;
}
</style>
