<script setup lang="ts">
/** Where messages are written: text with parts, nets and skills to pick from, files, what is selected in KiCad, and who answers. */
import { computed, nextTick, onMounted, ref, watch } from 'vue';
import { useAround } from '../../composables/useAround';
import { useBeside } from '../../composables/useBeside';
import { useChat } from '../../composables/useChat';
import { useKiCad } from '../../composables/useKiCad';
import { useObserved } from '../../composables/useObserved';
import { useProviders } from '../../composables/useProviders';
import { isEmpty } from '../../shared/chatWork';
import { MAX_ADDED, addFile, filesOf } from '../../shared/files';
import { addImages } from '../../shared/images';
import { suggestionsFor, typedAt, type Suggestion } from '../../shared/suggest';
import type { Skill } from '../../types/backend';
import { backend } from '../../shared/backend';
import MenuButton from '../MenuButton.vue';
import ModelChoice from '../ModelChoice.vue';
import SuggestionList from './SuggestionList.vue';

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
onMounted(() => {
  void focus();
  void fit();
});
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

// ---------------------------------------------------------- picking names
/** Where the cursor is, or -1 while nothing can be picked. */
const cursor = ref(-1);
const typed = computed(() => (cursor.value < 0 ? null : typedAt(draft.value.text.slice(0, cursor.value))));
const skills = ref<Skill[]>([]);
const suggestions = computed(() => (typed.value ? suggestionsFor(typed.value, chat.value.names, skills.value) : []));
const picked = ref(0);
watch(() => `${typed.value?.sign}${typed.value?.words}`, () => { picked.value = 0; });
/** The user closed the list, and wants to write what is written. */
const closedAt = ref(-1);
const listed = computed(() => suggestions.value.length > 0 && typed.value?.from !== closedAt.value);
watch(() => typed.value?.sign, async (sign) => {
  if (sign === '@') chat.value.refreshNames();
  if (sign === '/') skills.value = (await backend.get_skills().catch(() => null))?.skills ?? [];
  if (!sign) closedAt.value = -1;
});
function look() {
  const { selectionStart: start, selectionEnd: end } = box.value!;
  cursor.value = start === end ? start : -1;
}
function pick({ text }: Suggestion) {
  const { text: all } = draft.value;
  const before = all.slice(0, typed.value!.from) + text;
  // Right away, so that the cursor can stand behind it.
  box.value!.value = before + all.slice(cursor.value).replace(/^ /, '');
  box.value!.setSelectionRange(before.length, before.length);
  change({ text: box.value!.value });
  look();
}
/** Keys that move through the list, choose from it or close it. */
function onKey(event: KeyboardEvent) {
  if (!listed.value || event.isComposing) return;
  const { length } = suggestions.value;
  const chosen = suggestions.value[picked.value];
  // It is written in full already, so Enter sends the message.
  if (event.key === 'Enter' && chosen.text.trim() === typed.value!.sign + typed.value!.words) return;
  if (event.key === 'ArrowDown') picked.value = (picked.value + 1) % length;
  else if (event.key === 'ArrowUp') picked.value = (picked.value + length - 1) % length;
  else if (event.key === 'Escape') closedAt.value = typed.value!.from;
  else if ((event.key === 'Enter' && !event.shiftKey) || event.key === 'Tab') pick(chosen);
  else return;
  event.preventDefault();
  event.stopImmediatePropagation();
}

const change = (what: Partial<typeof draft.value>) => chat.value.setDraft({ ...draft.value, ...what });
const cancel = () => chat.value.setDraft({ text: '', images: [] });
function write(event: Event) {
  change({ text: (event.target as HTMLTextAreaElement).value });
  look();
}

const { possible: hasRoomBeside, openSide } = useBeside();
/** Another side question is being answered. */
const asking = computed(() => Boolean(chat.value.side && !chat.value.side.done));
async function askBeside() {
  const id = await chat.value.askBeside();
  if (id) openSide(id);
}

const sending = ref(false);
async function send(how: 'send' | 'redirect' = 'send') {
  if (empty.value || !providerReady.value || sending.value || adding.value) return;
  emit('sent');
  problem.value = '';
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
/** Names of files that are read right now. */
const adding = ref('');
async function add(files: File[]) {
  problem.value = '';
  const isPicture = (one: File) => /^image\/(?!svg)/.test(one.type);
  try {
    const pictures = files.filter(isPicture);
    if (pictures.length) change({ images: await addImages(draft.value.images, pictures) });
    const others = files.filter(one => !isPicture(one));
    if (others.length + (draft.value.added?.length ?? 0) > MAX_ADDED) throw new Error(`At most ${MAX_ADDED} files fit into a message.`);
    adding.value = others.map(({ name }) => name).join(', ');
    for (const other of others) chat.value.add(await addFile(other));
  } catch (reason) {
    problem.value = reason instanceof Error ? reason.message : String(reason);
  }
  adding.value = '';
}
function pasteOrDrop(event: ClipboardEvent | DragEvent) {
  dropping.value = false;
  const files = filesOf('clipboardData' in event ? event.clipboardData : event.dataTransfer);
  if (!files.length) return;
  event.preventDefault();
  void add(files);
}
function choose(event: Event) {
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
    <SuggestionList v-if="listed" id="suggestions" :suggestions="suggestions" :at="picked" @pick="pick" />
    <div v-if="selection || sheet || draft.added?.length || adding" class="chips">
      <span v-if="selection" class="chip">
        {{ selection.label }} selected in KiCad
        <button type="button" aria-label="Do not send the selection" title="Do not send it" @click="chat.dropSelection()">×</button>
      </span>
      <span v-if="sheet" class="chip plain">{{ sheet }} sheet</span>
      <span v-for="(one, index) in draft.added" :key="index" class="chip" :title="one.findings?.map(finding => finding.message).join('\n')">
        {{ one.label }}
        <button type="button" :aria-label="`Remove ${one.label}`" title="Remove it" @click="change({ added: draft.added!.filter((_, other) => other !== index) })">×</button>
      </span>
      <span v-if="adding" class="chip plain" role="status">{{ adding }} is read…</span>
    </div>
    <div v-if="draft.images.length" class="thumbs">
      <span v-for="(image, index) in draft.images" :key="index">
        <img :src="image" :alt="`Picture ${index + 1}`">
        <button type="button" :aria-label="`Remove picture ${index + 1}`" @click="change({ images: draft.images.filter((_, other) => other !== index) })">×</button>
      </span>
    </div>
    <textarea
      ref="box" rows="1" :value="draft.text" :disabled="!chat.connected" aria-label="Message"
      :placeholder="chat.busy ? 'Add something. The assistant gets it with its next step' : 'Ask, or describe a change. @ for parts and nets, / for skills'"
      aria-autocomplete="list" :aria-controls="listed ? 'suggestions' : undefined" :aria-activedescendant="listed ? `suggestions-${picked}` : undefined"
      @input="write" @click="look" @keyup="look" @blur="cursor = -1"
      @keydown="onKey" @keydown.enter="onEnter" @keydown.esc="draft.replaces && cancel()"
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
      <input ref="file" type="file" multiple hidden @change="choose">
      <span class="row send">
        <button type="button" class="file-of" aria-label="Add a file" title="Pictures, PDFs, parts lists, firmware files. You can also drop or paste them" @click="file?.click()">
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M13 7.5 8.2 12.3a3 3 0 0 1-4.3-4.3L9 2.9a2 2 0 0 1 2.9 2.9L6.9 10.8a1 1 0 0 1-1.4-1.4L10 4.9" /></svg><span>Add a file</span>
        </button>
        <button v-if="chat.busy" type="button" @click="chat.stop()">Stop</button>
        <button v-if="!chat.busy || !empty" class="primary" :disabled="empty || !providerReady || !chat.connected || sending || Boolean(adding)">
          {{ draft.replaces ? 'Send again' : chat.busy ? 'Add now' : 'Send' }}
        </button>
        <MenuButton v-if="chat.busy && !empty && !draft.replaces" up label="Or">
          <button v-if="hasRoomBeside" type="button" :disabled="asking || Boolean(adding)" @click="askBeside">
            Ask this beside the reply<small class="quiet">{{ asking ? 'After the answer to your other question' : 'Answered now, while the reply goes on. Changes nothing' }}</small>
          </button>
          <button type="button" @click="chat.sendLater()">Send after this reply</button>
          <button v-if="!draft.images.length" type="button" title="Ctrl+Enter" @click="send('redirect')">Stop the reply and go on with this</button>
        </MenuButton>
      </span>
    </div>
  </form>
</template>

<style scoped>
.tools small {
  display: block;
  font-size: 12px;
}
.file-of svg {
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
  .file-of {
    padding: 3px 5px;
    border: 0;
  }
  .file-of svg {
    display: block;
  }
  .file-of span {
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
