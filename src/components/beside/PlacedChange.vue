<script setup lang="ts">
/** A change that is in the design, large. */
import { onBeforeUnmount, ref } from 'vue';
import type { DraftSummary } from '../../types/backend';
import { backend, onEvent } from '../../shared/backend';
import { headline } from '../../shared/drafts';
import DraftDetails from '../chat/DraftDetails.vue';
import ReviewCanvas from '../review/ReviewCanvas.vue';

const props = defineProps<{ draftId: string }>();

const draft = ref<DraftSummary | null>(null);
const problem = ref('');
async function load() {
  const result = await backend.get_draft(props.draftId).catch(() => null);
  if (result?.draft) draft.value = result.draft;
  else problem.value = result?.error || 'This change could not be read.';
}
void load();
onBeforeUnmount(onEvent((event) => { if (event.type === 'draft') void load(); }));
</script>

<template>
  <div class="change">
    <ReviewCanvas :draft-id="draftId" />
    <aside class="proposal">
      <p v-if="problem" class="problem" role="alert">{{ problem }}</p>
      <template v-else-if="draft">
        <h2>{{ headline(draft) }}</h2>
        <ol class="change-list"><li v-for="(change, index) in draft.changes" :key="index"><p>{{ change }}</p></li></ol>
        <DraftDetails :draft="draft" />
      </template>
    </aside>
  </div>
</template>
