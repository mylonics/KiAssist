<script setup lang="ts">
/** The chat about the project, as a page of KiAssist's window. */
import { computed, ref, watch } from 'vue';
import { useChat } from '../../composables/useChat';
import { useObserved } from '../../composables/useObserved';
import { useWindow } from '../../composables/useWindow';
import BesideChat from '../beside/BesideChat.vue';
import MenuButton from '../MenuButton.vue';
import ChatPane from './ChatPane.vue';
import ContextSent from './ContextSent.vue';
import DescribeProject from './DescribeProject.vue';

const chat = useObserved(useChat());
const { asked } = useWindow();

const earlier = ref(false);
/** The message whose context is shown. */
const sentWith = ref<string | null>(null);
const pane = ref<InstanceType<typeof ChatPane> | null>(null);
watch(asked, () => { earlier.value = false; });

const title = computed(() => {
  const first = chat.value.history.find(message => message.role === 'user' && !message.ui_only)?.content ?? chat.value.run?.user_text;
  return first?.trim() || 'New chat';
});
const EXAMPLES = ['Explain this schematic', 'Check the design before I order it', 'Find an LDO for 3.3 V and 500 mA that JLCPCB has in stock', 'What is not connected on the board yet?'];

const copied = ref(false);
async function copyAll() {
  const text = chat.value.history.filter(message => message.content)
    .map(message => `${message.role === 'user' ? 'You' : 'Assistant'}:\n${message.content}`).join('\n\n');
  await navigator.clipboard.writeText(text);
  copied.value = true;
  setTimeout(() => { copied.value = false; }, 2_000);
}
function use(example: string) {
  chat.value.setDraft({ text: example, images: [] });
  void pane.value?.focus();
}
</script>

<template>
  <div class="chat-page">
    <header class="row">
      <h2>{{ earlier ? 'Earlier chats' : title }}</h2>
      <span v-if="copied" class="quiet" role="status">Copied</span>
      <MenuButton v-if="!earlier && chat.history.length" label="More">
        <button type="button" @click="copyAll">Copy the whole chat</button>
      </MenuButton>
      <button type="button" :aria-pressed="earlier" @click="earlier = !earlier">{{ earlier ? 'Back to the chat' : 'Earlier chats' }}</button>
      <button type="button" :disabled="chat.busy || pane?.nothingSaid" @click="pane?.newChat()">New chat</button>
    </header>
    <BesideChat><ChatPane ref="pane" v-model:earlier="earlier" @sent="sentWith = $event">
      <template #empty>
        <h2>What should happen with your design?</h2>
        <p class="quiet">The assistant reads the schematic and the board, and drafts changes. You see every change before it goes into your design.</p>
        <ul class="examples"><li v-for="example in EXAMPLES" :key="example"><button type="button" @click="use(example)">{{ example }}</button></li></ul>
      </template>
      <template #end><DescribeProject /></template>
    </ChatPane></BesideChat>
    <ContextSent v-if="sentWith !== null" :text="sentWith" @close="sentWith = null" />
  </div>
</template>

<style scoped>
.chat-page {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
  grid-template-columns: minmax(0, 1fr);
  min-height: 0;
}
header {
  padding: 10px 20px;
  border-bottom: 1px solid var(--line);
}
header h2 {
  flex: 1;
  font-size: 16px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
header > * {
  flex: none;
}
.examples {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
</style>
