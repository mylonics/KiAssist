<script setup lang="ts">
/** The chats about this project. */
import { onMounted, ref } from 'vue';
import { useChat } from '../../composables/useChat';
import { useObserved } from '../../composables/useObserved';
import { backend, place } from '../../shared/backend';
import { count } from '../../shared/partWork';

const emit = defineEmits<{ open: [] }>();

const chat = useObserved(useChat());
const day = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const note = ref('');
onMounted(() => chat.value.loadSessions());

async function open(id: string) {
  if (id === chat.value.sessionId || await chat.value.openChat(id)) emit('open');
}
async function save(id: string) {
  const result = await backend.save_session_export(id).catch((reason: Error) => ({ success: false, error: reason.message, path: '', cancelled: false }));
  note.value = result.success ? `Saved as ${result.path}` : result.cancelled ? '' : result.error || 'It could not be saved.';
}
</script>

<template>
  <div class="earlier">
    <p v-if="!chat.sessions.length" class="quiet">There are no earlier chats about this project.</p>
    <p v-if="note" class="quiet" role="status">{{ note }}</p>
    <ul class="chats list">
      <li v-for="session in chat.sessions" :key="session.session_id">
        <button type="button" class="chat-of" :disabled="chat.busy" :aria-current="session.session_id === chat.sessionId" @click="open(session.session_id)">
          <span>{{ session.title || 'Chat without a question' }}</span>
          <span class="quiet">{{ day.format(new Date(session.last_at || session.started_at)) }}, {{ count(session.question_count, 'question') }}</span>
        </button>
        <!-- The dialog for the file belongs to KiAssist's own window. -->
        <button v-if="!place" type="button" class="link" title="Saves the chat as a text file" @click="save(session.session_id)">Save as text</button>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.earlier {
  display: grid;
  gap: 10px;
  max-width: 720px;
  margin-inline: auto;
  padding: 12px 10px;
}
@container pane (min-width: 560px) {
  .earlier {
    padding: 16px 20px;
  }
}
.list {
  overflow: hidden;
}
.list > li {
  padding: 0;
}
.list > li > .chat-of {
  flex: 1;
  border: 0;
}
.list > li > .link {
  width: auto;
  margin-inline-end: 12px;
  padding: 0;
  border: 0;
}
.chat-of:focus-visible {
  outline-offset: -2px;
}
.chat-of[aria-current='true'] {
  font-weight: 600;
}
.chat-of .quiet {
  font-weight: 400;
}
</style>
