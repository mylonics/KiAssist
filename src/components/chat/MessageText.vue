<script setup lang="ts">
/** Text of a message.  Parts and nets of the design, and pages of datasheets, are buttons that show them. */
import { computed } from 'vue';
import { renderMarkdown } from '../../shared/markdown';
import type { KnownNames } from '../../shared/names';
import { linkPages, type Reading } from '../../shared/sheets';

const props = defineProps<{
  text: string; names?: KnownNames;
  /** The datasheets that were read for this text, and those of the whole chat. */
  readings?: Reading[]; earlier?: Reading[];
}>();
const html = computed(() => renderMarkdown(props.text, false, props.names, found => linkPages(found, props.readings ?? [], props.earlier ?? [])));
</script>

<template>
  <div class="text" v-html="html" />
</template>
