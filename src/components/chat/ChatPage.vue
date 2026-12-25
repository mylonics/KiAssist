<script setup lang="ts">
/** The chat about the project, as a page of KiAssist's window. */
import { ref, watch } from 'vue';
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
watch(asked, () => {
  earlier.value = false;
  void pane.value?.focus();
});
const EXAMPLES = ['Explain this schematic', 'Check the design before I order it', 'Find an LDO for 3.3 V and 500 mA that JLCPCB has in stock', 'What is not connected on the board yet?'];

const copied = ref(false);
async function copyAll() {
  const text = chat.value.history.filter(message => message.content)
    .map(({ role, content, meta }) => (
      meta?.beside ? `You, beside the reply:\n${meta.beside}\n\nAssistant:\n${content}` : `${role === 'user' ? 'You' : 'Assistant'}:\n${content}`
    )).join('\n\n');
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
      <h2 :title="earlier ? undefined : chat.title">{{ earlier ? 'Earlier chats' : chat.title || 'New chat' }}</h2>
      <span v-if="copied" class="quiet" role="status">Copied</span>
      <MenuButton v-if="!earlier && chat.history.length" label="More">
        <button type="button" @click="copyAll">Copy the whole chat</button>
      </MenuButton>
      <!-- In a larger window they stand on the left. -->
      <button type="button" :class="{ narrow: !earlier }" :aria-pressed="earlier" @click="earlier = !earlier">{{ earlier ? 'Back to the chat' : 'Earlier chats' }}</button>
      <button type="button" class="narrow" @click="pane?.newChat()">New chat</button>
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
@media (min-width: 901px) {
  .narrow {
    display: none;
  }
}
.examples {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
</style>
