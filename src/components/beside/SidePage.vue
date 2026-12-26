<script setup lang="ts">
/** A question that was asked beside a reply, with its answer: the one that is written, or one of the saved chat. */
import { computed } from 'vue';
import { useBeside } from '../../composables/useBeside';
import { useChat } from '../../composables/useChat';
import { useObserved } from '../../composables/useObserved';
import { lastThought, piecesOf, savedPieces } from '../../shared/runs';
import { clickedPage, readingsOf } from '../../shared/sheets';
import ChatFailure from '../chat/ChatFailure.vue';
import ChatQuestion from '../chat/ChatQuestion.vue';
import ChatReply from '../chat/ChatReply.vue';
import WorkingText from '../chat/WorkingText.vue';

const props = defineProps<{ id: string }>();
const chat = useObserved(useChat());
const { openSheet } = useBeside();

/** It was asked just now, and no message followed. */
const isLast = computed(() => {
  const { side } = chat.value;
  return Boolean(side && (side.stream_id === props.id || side.assistant_message_id === props.id));
});
const answer = computed(() => {
  const { side, history } = chat.value;
  if (side && isLast.value) {
    return {
      ...side, question: side.user_text, pieces: piecesOf(side.parts, side.tool_history),
      working: !side.done && !side.tool_history.some(step => step.running),
    };
  }
  const message = history.find(({ id }) => id === props.id);
  return message && {
    selection: '', images: [], added: [], thinking: '', thought: '', provider: '', activity: null, error: null, resets_at: null, cancelled: false, parts: [], ...message.meta,
    question: message.meta.beside ?? '', pieces: savedPieces(message), working: false, done: true, tool_history: message.meta.tool_history ?? [],
  };
});
/** Those of the chat too, as it knows them. */
const readings = computed(() => readingsOf([
  ...chat.value.history.flatMap(message => message.meta?.tool_history ?? []), ...(answer.value?.tool_history ?? []),
]));
function clicked(event: MouseEvent) {
  const place = clickedPage(event.target);
  if (place) openSheet(place);
  else chat.value.clicked(event);
}
</script>

<template>
  <div class="side">
    <div v-if="answer" class="chat" @click.capture="clicked">
      <ChatQuestion :text="answer.question" :selection="answer.selection" :images="answer.images" :added="answer.added.map(one => (typeof one === 'string' ? one : one.label))" />
      <div class="reply">
        <ChatReply :pieces="answer.pieces" :names="chat.names" :readings="readings" :thoughts="answer.thinking" />
        <p v-if="answer.working" class="quiet doing">
          <WorkingText :label="(answer.activity ?? (answer.pieces.length ? 'Working' : 'Thinking')).replace(/…$/, '')" :since="chat.sideSince" />
          <span v-if="lastThought(answer.thought)" class="thought">{{ lastThought(answer.thought) }}</span>
        </p>
        <ChatFailure v-if="answer.error" :error="answer.error" :provider="answer.provider" :resets-at="answer.resets_at" />
        <p v-if="answer.cancelled" class="quiet">You stopped this answer.</p>
        <p v-if="!answer.done"><button type="button" @click="chat.stopSide()">Stop this answer</button></p>
      </div>
      <p v-if="!answer.error" class="quiet note">
        This answer can read the design, but changes nothing.
        <template v-if="isLast">The reply in the chat goes on without it. Your next message there takes it along.</template>
      </p>
    </div>
  </div>
</template>

<style scoped>
.side {
  flex: 1;
  min-height: 0;
  overflow: hidden auto;
}
.chat {
  padding: 14px;
}
.note {
  font-size: 12px;
}
</style>
