<script setup lang="ts">
/** Say no, and what should be different. */
import { onMounted, ref } from 'vue';

defineProps<{ waiting: boolean }>();
const emit = defineEmits<{ discard: [reason: string]; cancel: [] }>();

const reason = ref('');
const field = ref<HTMLInputElement | null>(null);
onMounted(() => field.value?.focus());
</script>

<template>
  <form class="reason" @submit.prevent="emit('discard', reason.trim())" @keydown.esc.stop="emit('cancel')">
    <input
      ref="field" v-model="reason" class="field" type="text" aria-label="What should be different?"
      placeholder="What should be different? (optional)"
    >
    <button :disabled="waiting">{{ reason.trim() ? 'Send' : 'Discard' }}</button>
    <button type="button" :disabled="waiting" @click="emit('cancel')">Cancel</button>
  </form>
</template>
