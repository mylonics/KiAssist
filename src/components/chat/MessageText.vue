<script setup lang="ts">
/** Text of a message.  Parts and nets of the design are buttons that show them in KiCad. */
import { computed } from 'vue';
import { renderMarkdown } from '../../shared/markdown';
import type { KnownNames } from '../../shared/names';

const props = defineProps<{ text: string; names?: KnownNames }>();
const html = computed(() => renderMarkdown(props.text, false, props.names));
</script>

<template>
  <div class="text" v-html="html" />
</template>
