<script setup lang="ts">
/** For developers: what would go to the model with a message. */
import { onMounted, ref, shallowRef } from 'vue';
import type { BackendApi } from '../../types/backend';
import { backend } from '../../shared/backend';

const props = defineProps<{ text: string }>();
const emit = defineEmits<{ close: [] }>();

const dialog = ref<HTMLDialogElement | null>(null);
const sent = shallowRef<Awaited<ReturnType<BackendApi['dry_run_message']>> | null>(null);
const problem = ref('');
onMounted(async () => {
  dialog.value?.showModal();
  try {
    sent.value = await backend.dry_run_message(props.text);
  } catch (reason) {
    problem.value = String(reason);
  }
});
</script>

<template>
  <dialog ref="dialog" aria-label="What is sent" @close="emit('close')" @click.self="dialog?.close()">
    <div class="inner">
      <header class="row"><h2>What is sent with this message</h2><button type="button" class="push" @click="dialog?.close()">Close</button></header>
      <p v-if="problem" class="problem" role="alert">{{ problem }}</p>
      <p v-else-if="!sent" class="quiet">Reading…</p>
      <template v-else>
        <p class="quiet">{{ sent.provider }}, {{ sent.model }}</p>
        <details><summary>System prompt, {{ (sent.system_prompt ?? '').length.toLocaleString() }} characters</summary><pre>{{ sent.system_prompt }}</pre></details>
        <details open>
          <summary>Messages, {{ sent.messages?.length ?? 0 }}</summary>
          <template v-for="(message, index) in sent.messages" :key="index"><h4>{{ message.role }}</h4><pre>{{ message.content }}</pre></template>
        </details>
        <details><summary>Tools, {{ sent.tool_names?.length ?? 0 }}</summary><p class="quiet">{{ sent.tool_names?.join(', ') }}</p></details>
      </template>
    </div>
  </dialog>
</template>
