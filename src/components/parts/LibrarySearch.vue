<script setup lang="ts">
/** Look for a symbol or a footprint in KiCad's libraries and the user's. */
import { onMounted, ref, watch } from 'vue';
import { backend } from '../../shared/backend';

const props = defineProps<{ kind: 'symbol' | 'footprint'; words: string; disabled?: boolean }>();
const emit = defineEmits<{ choose: [link: string] }>();

const words = ref(props.words);
const found = ref<{ link: string; description: string }[] | null>(null);
const problem = ref('');
const box = ref<HTMLInputElement | null>(null);

let asked = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
async function look() {
  const round = ++asked;
  const result = await backend.find_drawings(props.kind, words.value.trim()).catch((reason: Error) => ({ success: false, error: reason.message, found: [] }));
  if (round !== asked) return;
  problem.value = result.success ? '' : result.error ?? 'It did not work.';
  found.value = result.found ?? [];
}
watch(words, () => {
  clearTimeout(timer);
  timer = setTimeout(look, 250);
});
onMounted(() => {
  box.value?.select();
  void look();
});
</script>

<template>
  <input
    ref="box" v-model="words" class="field" type="search" autocomplete="off" spellcheck="false"
    :aria-label="`Look for a ${kind} in KiCad’s libraries and yours`" :placeholder="kind === 'symbol' ? 'Name, such as LM358' : 'Name, such as SOIC-8 or R_0603'"
  >
  <p v-if="problem" class="problem" role="alert">{{ problem }}</p>
  <ul v-if="found?.length">
    <li v-for="one in found" :key="one.link">
      <button type="button" :disabled="disabled" @click="emit('choose', one.link)"><b>{{ one.link }}</b> <span class="quiet">{{ one.description }}</span></button>
    </li>
  </ul>
  <p v-else-if="found && words.trim()" class="quiet">KiCad’s libraries and yours have nothing for this.</p>
</template>

<style scoped>
ul {
  max-height: 220px;
  overflow-y: auto;
  border: 1px solid var(--line);
  border-radius: 6px;
}
li + li {
  border-top: 1px solid var(--line);
}
li button {
  width: 100%;
  border: 0;
  border-radius: 0;
  text-align: start;
  overflow-wrap: anywhere;
}
li button:focus-visible {
  outline-offset: -2px;
}
</style>
