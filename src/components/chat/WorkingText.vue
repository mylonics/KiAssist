<script setup lang="ts">
/** What is being done, and for how long once it takes a while. */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';

const props = defineProps<{ label: string; since: number }>();

const now = ref(Date.now());
let timer: ReturnType<typeof setInterval> | undefined;
onMounted(() => { timer = setInterval(() => { now.value = Date.now(); }, 1_000); });
onBeforeUnmount(() => clearInterval(timer));
const seconds = computed(() => Math.max(0, Math.floor((now.value - props.since) / 1_000)));
</script>

<template>
  <span role="status">{{ label }}…{{ seconds >= 3 ? ` ${seconds} s` : '' }}</span>
</template>
