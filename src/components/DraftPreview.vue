<script setup lang="ts">
/** What a draft would change in a schematic or board: picture, nets and checks. */
import { computed, ref, watch } from 'vue';
import type { DraftIssue, DraftPicture, DraftSummary } from '../types/backend';
import { getApi } from '../composables/useApi';

const props = defineProps<{ draft: DraftSummary }>();

const pictures = ref<DraftPicture[]>([]);
const pictureError = ref('');
const current = ref(0);
const wholePage = ref(false);
watch(() => props.draft.draft_id, async (id) => {
  pictures.value = [];
  pictureError.value = '';
  current.value = 0;
  wholePage.value = false;
  const result = props.draft.pictures
    ? { success: true, error: '', draft: props.draft }
    : await getApi()?.get_draft(id).catch((error: unknown) => ({ success: false, error: String(error), draft: undefined }));
  if (id !== props.draft.draft_id) return;
  pictures.value = result?.draft?.pictures ?? [];
  if (!pictures.value.length) pictureError.value = result?.error || 'No picture available.';
}, { immediate: true });

const picture = computed<DraftPicture | undefined>(() => pictures.value[current.value]);
const viewBox = computed(() => {
  const shown = picture.value;
  if (!shown) return '';
  return (wholePage.value ? [0, 0, shown.width, shown.height] : shown.view).join(' ');
});
const kinds = computed(() => (['added', 'changed', 'removed'] as const).filter(
  kind => picture.value?.marks.some(mark => mark.kind === kind),
));

const isIssue = (entry: DraftIssue | string): entry is DraftIssue => typeof entry !== 'string';
const checkResult = computed(() => {
  const { check, new_issues, issue_count, fixed_issues } = props.draft;
  const before = issue_count - new_issues.filter(isIssue).length;
  const result = new_issues.length ? `${check}: new findings` : `${check}: nothing new`;
  const known = !new_issues.length && before > 0 ? `, ${before} known` : '';
  return result + known + (fixed_issues.length ? `, ${fixed_issues.length} fixed` : '');
});
</script>

<template>
  <div class="draft">
    <figure v-if="picture">
      <div v-if="pictures.length > 1" class="tabs" role="tablist" aria-label="Sheets">
        <button
          v-for="(entry, index) in pictures" :key="index" role="tab" :aria-selected="index === current"
          @click="current = index"
        >{{ entry.title }}</button>
      </div>
      <svg :viewBox="viewBox" role="img" :aria-label="`${picture.title} with the changes marked`">
        <image :href="picture.image" x="0" y="0" :width="picture.width" :height="picture.height" />
        <rect
          v-for="(mark, index) in picture.marks" :key="index" :class="mark.kind"
          :x="mark.x" :y="mark.y" :width="mark.width" :height="mark.height" rx="0.5" vector-effect="non-scaling-stroke"
        />
      </svg>
      <figcaption>
        <span v-for="kind in kinds" :key="kind" class="key"><i :class="kind"></i>{{ kind }}</span>
        <button class="link" @click="wholePage = !wholePage">{{ wholePage ? 'Zoom to the change' : 'Whole page' }}</button>
      </figcaption>
    </figure>
    <p v-else-if="pictureError" class="quiet">{{ pictureError }}</p>
    <!-- As high as the picture, so that nothing moves when it arrives. -->
    <div v-else class="loading">Drawing the change…</div>

    <ul>
      <li v-for="(sentence, index) in draft.changes" :key="index">{{ sentence }}</li>
    </ul>
    <p v-if="draft.left_out.length" class="quiet">Left out: {{ draft.left_out.join('; ') }}</p>
    <p v-for="warning in draft.warnings" :key="warning" class="warning">{{ warning }}</p>
    <details v-if="draft.nets.length">
      <summary>Nets that change{{ draft.only_nets?.length ? `: only ${draft.only_nets.join(', ')}` : '' }}</summary>
      <ul><li v-for="net in draft.nets" :key="net">{{ net }}</li></ul>
    </details>
    <details v-if="draft.new_issues.length" open>
      <summary>{{ checkResult }}</summary>
      <ul>
        <li v-for="(issue, index) in draft.new_issues" :key="index">
          <template v-if="isIssue(issue)">
            <b>{{ issue.severity }}</b> {{ issue.message }}<template v-if="issue.items.length">: {{ issue.items.join(', ') }}</template>
          </template>
          <template v-else>{{ issue }}</template>
        </li>
      </ul>
    </details>
    <p v-else class="quiet">{{ checkResult }}</p>
  </div>
</template>

<style scoped>
.draft {
  font-size: 0.875rem;
}
figure {
  margin: 0 0 0.5rem;
}
svg,
.loading {
  display: block;
  width: 100%;
  height: 16rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  background: #fff;
}
.loading {
  display: grid;
  place-items: center;
  margin-bottom: 2rem;
  color: #555;
}
rect {
  fill: none;
  stroke-width: 2px;
}
rect.added {
  stroke: #15803d;
}
rect.changed {
  stroke: #b45309;
  stroke-dasharray: 6 3;
}
rect.removed {
  stroke: #b91c1c;
  stroke-dasharray: 2 3;
}
figcaption {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  align-items: center;
  margin-top: 0.25rem;
  font-size: 0.8125rem;
  color: var(--text-secondary);
}
.key i {
  display: inline-block;
  width: 0.75rem;
  height: 0.75rem;
  margin-right: 0.25rem;
  border: 2px solid;
  border-radius: 2px;
  vertical-align: -0.125rem;
}
.key i.added {
  border-color: #15803d;
}
.key i.changed {
  border-color: #b45309;
  border-style: dashed;
}
.key i.removed {
  border-color: #b91c1c;
  border-style: dotted;
}
.tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 0.25rem;
  margin-bottom: 0.25rem;
}
.tabs button {
  padding: 0.125rem 0.5rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  background: none;
  color: var(--text-secondary);
  font-size: 0.8125rem;
  cursor: pointer;
}
.tabs button[aria-selected='true'] {
  border-color: var(--accent-color);
  color: var(--text-primary);
}
ul {
  margin: 0;
  padding: 0;
  list-style: none;
}
li {
  padding: 0.125rem 0;
  overflow-wrap: anywhere;
}
details {
  margin-top: 0.375rem;
}
summary {
  cursor: pointer;
}
p {
  margin: 0.375rem 0 0;
  overflow-wrap: anywhere;
}
.warning {
  padding-left: 0.5rem;
  border-left: 3px solid #b45309;
}
.quiet {
  color: var(--text-secondary);
}
.link {
  margin-left: auto;
  padding: 0;
  border: 0;
  background: none;
  color: var(--accent-color);
  font-size: 0.8125rem;
  cursor: pointer;
}
button:focus-visible {
  outline: 2px solid var(--accent-color);
  outline-offset: 2px;
}
</style>
