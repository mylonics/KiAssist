<script setup lang="ts">
/** The user wants to open another project while the assistant works on the open one. */
import { nextTick, ref, watch } from 'vue';
import { useProject } from '../composables/useProject';

const { project, held, openHeld, stay } = useProject();
const dialog = ref<HTMLDialogElement | null>(null);
watch(held, async (now) => {
  await nextTick();
  if (now) dialog.value?.showModal();
});
</script>

<template>
  <dialog v-if="held" ref="dialog" class="switch" aria-labelledby="switch-title" @close="stay">
    <div class="inner">
      <h2 id="switch-title">The assistant still works on {{ project?.name ?? 'the open project' }}</h2>
      <p>It can only work on the project that is open. If you stop it, what it wrote so far stays in the chat.</p>
      <div class="row end">
        <button type="button" autofocus @click="stay">Stay here</button>
        <button type="button" class="primary" @click="openHeld">Stop it and open {{ held.name }}</button>
      </div>
    </div>
  </dialog>
</template>

<style scoped>
.switch {
  width: min(460px, calc(100vw - 48px));
}
</style>
