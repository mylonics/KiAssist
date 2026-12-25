<script setup lang="ts">
/** A message of the saved chat. */
import { computed, ref } from 'vue';
import type { SessionMessage } from '../../types/backend';
import { useAround } from '../../composables/useAround';
import { useChat } from '../../composables/useChat';
import { useProviders } from '../../composables/useProviders';
import type { KnownNames } from '../../shared/names';
import { savedPieces, workOf } from '../../shared/runs';
import type { Reading } from '../../shared/sheets';
import AskedBeside from './AskedBeside.vue';
import ChatFailure from './ChatFailure.vue';
import ChatQuestion from './ChatQuestion.vue';
import ChatReply from './ChatReply.vue';
import PlanProgress from './PlanProgress.vue';

const props = defineProps<{
  message: SessionMessage; names: KnownNames; busy: boolean;
  /** The datasheets that were read in the chat. */
  readings: Reading[];
  /** A later message shows the plan. */
  planGoesOn: boolean;
  /** The button to go on after a limit, if there is something to go on with. */
  goOn?: string;
}>();
const emit = defineEmits<{ sent: [text: string] }>();

const chat = useChat();
const { modelName } = useProviders();
const { forDevelopers, showLog } = useAround();

const meta = computed(() => props.message.meta ?? {});
const pieces = computed(() => savedPieces(props.message));
const work = computed(() => workOf(pieces.value, meta.value.worked_ms));
const error = computed(() => meta.value.error ?? meta.value.error_card?.body);
const about = computed(() => {
  const { provider, model } = meta.value;
  const at = props.message.timestamp ? new Date(props.message.timestamp).toLocaleTimeString(undefined, { timeStyle: 'short' }) : '';
  return [at, provider && model ? modelName(provider, model) : ''].filter(Boolean).join(', ');
});

const copied = ref(false);
async function copy() {
  await navigator.clipboard.writeText(props.message.content);
  copied.value = true;
  setTimeout(() => { copied.value = false; }, 2_000);
}
</script>

<template>
  <ChatQuestion v-if="message.role === 'user'" class="entry" :text="message.content" :selection="meta.selection" :images="message.images" :added="meta.added?.map(({ label }) => label)">
    <span v-if="!message.ui_only" class="tools">
      <button type="button" class="link" @click="copy">{{ copied ? 'Copied' : 'Copy' }}</button>
      <button type="button" class="link" :disabled="busy" @click="chat.edit(message)">Edit</button>
      <button v-if="forDevelopers" type="button" class="link" @click="emit('sent', message.content)">What is sent</button>
    </span>
  </ChatQuestion>
  <AskedBeside v-else-if="meta.beside !== undefined" :message="message" />
  <div v-else class="reply entry">
    <ChatReply :pieces="pieces" :names="names" :readings="readings" :thoughts="meta.thinking" :work="work" :unfolded="chat.unfolded === message.id" />
    <PlanProgress v-if="meta.plan && !planGoesOn" :plan="meta.plan" />
    <ChatFailure v-if="error" :error="error" :provider="meta.provider" :resets-at="meta.resets_at">
      <button v-if="goOn" type="button" class="primary" :disabled="busy" @click="chat.goOn(message)">{{ goOn }}</button>
      <button type="button" :class="{ primary: !meta.resets_at }" :disabled="busy" @click="chat.again(message)">Try again</button>
    </ChatFailure>
    <p v-if="meta.cancelled" class="quiet">You stopped this reply.</p>
    <p v-if="!message.ui_only" class="quiet tools">
      <button v-if="message.content" type="button" class="link" @click="copy">{{ copied ? 'Copied' : 'Copy' }}</button>
      <button v-if="!error" type="button" class="link" :disabled="busy" @click="chat.again(message)">Ask again</button>
      <button v-if="showLog && forDevelopers && meta.log_id" type="button" class="link" @click="showLog(meta.log_id)">Log</button>
      <span>{{ about }}</span>
    </p>
  </div>
</template>

<style scoped>
.tools {
  display: inline-flex;
  gap: 10px;
  align-items: baseline;
  font-size: 12px;
}
/* Shown where the pointer or the focus is, and under the last message. */
.entry:not(:hover, :focus-within, :last-child) .tools {
  opacity: 0;
}
</style>
