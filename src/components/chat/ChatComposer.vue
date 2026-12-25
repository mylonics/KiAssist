<script setup lang="ts">
/** Where messages are written: text, pictures, what is selected in KiCad, and who answers. */
import { computed, nextTick, onMounted, ref, watch } from 'vue';
import { useAround } from '../../composables/useAround';
import { useChat } from '../../composables/useChat';
import { useKiCad } from '../../composables/useKiCad';
import { useObserved } from '../../composables/useObserved';
import { useProviders } from '../../composables/useProviders';
import { isEmpty } from '../../shared/chatWork';
import { addImages, imageFiles } from '../../shared/images';
import MenuButton from '../MenuButton.vue';
import ModelChoice from '../ModelChoice.vue';

const emit = defineEmits<{ sent: [] }>();

const chat = useObserved(useChat());
const { documents } = useKiCad();
const { providerReady } = useProviders();
const { chatShown, forDevelopers } = useAround();

const HIGHEST = 200;
const draft = computed(() => chat.value.draft);
const empty = computed(() => isEmpty(draft.value));
const selection = computed(() => (chat.value.selectionDropped ? null : chat.value.selection));
const sheet = computed(() => {
  const open = documents.value.find(document => document.kind === 'schematic')?.sheet;
  return open && open !== '/' ? open.split('/').filter(Boolean).pop() : '';
});

const box = ref<HTMLTextAreaElement | null>(null);
const file = ref<HTMLInputElement | null>(null);
const focus = () => nextTick(() => box.value?.focus());
defineExpose({ focus });
onMounted(focus);
/** Give the box the height of its text.  It has none to measure while another page is shown. */
async function fit() {
  await nextTick();
  if (!box.value || !chatShown.value) return;
  box.value.style.height = 'auto';
  box.value.style.height = `${Math.min(box.value.scrollHeight, HIGHEST)}px`;
}
watch(chatShown, (now) => {
  if (!now) return;
  void focus();
  void fit();
});
watch(() => draft.value.replaces, (replaces) => { if (replaces) void focus(); });
watch(() => draft.value.text, fit);

const change = (what: Partial<typeof draft.value>) => chat.value.setDraft({ ...draft.value, ...what });
const cancel = () => chat.value.setDraft({ text: '', images: [] });

const sending = ref(false);
async function send(how: 'send' | 'redirect' = 'send') {
  if (empty.value || !providerReady.value || sending.value) return;
  emit('sent');
  sending.value = true;
  await chat.value[how]();
  sending.value = false;
  void focus();
}
function onEnter(event: KeyboardEvent) {
  if (event.shiftKey || event.isComposing) return;
  event.preventDefault();
  void send(event.ctrlKey && chat.value.busy ? 'redirect' : 'send');
}

const dropping = ref(false);
const problem = ref('');
async function add(files: File[]) {
  problem.value = '';
  try {
    change({ images: await addImages(draft.value.images, files) });
  } catch (reason) {
    problem.value = reason instanceof Error ? reason.message : String(reason);
  }
}
function pasteOrDrop(event: ClipboardEvent | DragEvent) {
  dropping.value = false;
  const files = imageFiles('clipboardData' in event ? event.clipboardData : event.dataTransfer);
  if (!files.length) return;
  event.preventDefault();
  void add(files);
}
function pick(event: Event) {
  const input = event.target as HTMLInputElement;
  void add([...(input.files ?? [])]);
  input.value = '';
}
</script>

<template>
  <form
    :class="['composer', { dropping }]" @submit.prevent="send()" @paste="pasteOrDrop" @drop="pasteOrDrop"
    @dragover.prevent="dropping = true" @dragleave="dropping = false"
  >
    <p v-if="draft.replaces" class="quiet">
      You change an earlier message. What came after it leaves the chat; your design stays as it is.
      <button type="button" class="link" @click="cancel">Cancel</button>
    </p>
    <div v-if="selection || sheet" class="chips">
      <span v-if="selection" class="chip">
        {{ selection.label }} selected in KiCad
        <button type="button" aria-label="Do not send the selection" title="Do not send it" @click="chat.dropSelection()">×</button>
      </span>
      <span v-if="sheet" class="chip plain">{{ sheet }} sheet</span>
    </div>
    <div v-if="draft.images.length" class="thumbs">
      <span v-for="(image, index) in draft.images" :key="index">
        <img :src="image" :alt="`Picture ${index + 1}`">
        <button type="button" :aria-label="`Remove picture ${index + 1}`" @click="change({ images: draft.images.filter((_, other) => other !== index) })">×</button>
      </span>
    </div>
    <textarea
      ref="box" rows="1" :value="draft.text" :disabled="!chat.connected" aria-label="Message"
      :placeholder="chat.busy ? 'Add something. The assistant gets it with its next step' : 'Ask, or describe a change'"
      @input="change({ text: ($event.target as HTMLTextAreaElement).value })" @keydown.enter="onEnter" @keydown.esc="draft.replaces && cancel()"
    />
    <p v-if="problem" class="problem" role="alert">{{ problem }}</p>
    <div class="row tools">
      <label class="mode" title="Removing something always asks.">
        <select aria-label="Edits" :value="chat.editsAllowed ? 'allow' : 'ask'" @change="chat.allowEdits(($event.target as HTMLSelectElement).value === 'allow')">
          <option value="ask">Ask before edits</option>
          <option value="allow">Edits without asking</option>
        </select>
      </label>
      <span class="mode model"><ModelChoice /></span>
      <label v-if="forDevelopers" class="option" title="Sends the message alone: without instructions, earlier messages and tools">
        <input type="checkbox" :checked="chat.raw" @change="chat.raw = ($event.target as HTMLInputElement).checked"> Raw
      </label>
      <input ref="file" type="file" accept="image/*" multiple hidden @change="pick">
      <span class="row send">
        <button type="button" class="picture-of" aria-label="Add a picture" title="Add a picture. You can also paste one" @click="file?.click()">
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 3h12v10H2zM2 11l4-4 3 3 2-2 3 3M10.5 6h.01" /></svg><span>Add a picture</span>
        </button>
        <button v-if="chat.busy" type="button" @click="chat.stop()">Stop</button>
        <button v-if="!chat.busy || !empty" class="primary" :disabled="empty || !providerReady || !chat.connected || sending">
          {{ draft.replaces ? 'Send again' : chat.busy ? 'Add now' : 'Send' }}
        </button>
        <MenuButton v-if="chat.busy && !empty && !draft.replaces" up label="Or">
          <button type="button" @click="chat.sendLater()">Send after this reply</button>
          <button v-if="!draft.images.length" type="button" title="Ctrl+Enter" @click="send('redirect')">Stop the reply and go on with this</button>
        </MenuButton>
      </span>
    </div>
  </form>
</template>

<style scoped>
.picture-of svg {
  display: none;
  width: 16px;
  height: 16px;
  fill: none;
  stroke: currentcolor;
  stroke-width: 1.3;
  stroke-linecap: round;
  stroke-linejoin: round;
}
/* In the dock a picture says it, and the name of the model takes what is left. */
@container pane (max-width: 559px) {
  .picture-of {
    padding: 3px 5px;
    border: 0;
  }
  .picture-of svg {
    display: block;
  }
  .picture-of span {
    display: none;
  }
  .model {
    flex: 1 1 60px;
    min-width: 0;
  }
  .model :deep(select) {
    width: 100%;
    color: var(--muted);
    text-overflow: ellipsis;
  }
}
</style>
