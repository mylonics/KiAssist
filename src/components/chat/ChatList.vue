<script setup lang="ts">
/** The chats about this project: what each is doing, a search, and what can be done with them. */
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue';
import type { SessionInfo } from '../../types/backend';
import { useAround } from '../../composables/useAround';
import { useChat } from '../../composables/useChat';
import { useObserved } from '../../composables/useObserved';
import { backend, place } from '../../shared/backend';
import { count } from '../../shared/partWork';

const emit = defineEmits<{ /** A chat was chosen, and is shown now. */ open: [] }>();

/** With fewer chats, looking at them is quicker than a search. */
const MANY = 6;

const chat = useObserved(useChat());
const { chatShown } = useAround();
const day = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
const now = ref(Date.now());
let timer: ReturnType<typeof setInterval> | undefined;
onMounted(() => {
  void chat.value.loadSessions();
  timer = setInterval(() => { now.value = Date.now(); }, 30_000);
});
onBeforeUnmount(() => {
  clearInterval(timer);
  void chat.value.search('');
});

const words = ref('');
let typing: ReturnType<typeof setTimeout> | undefined;
function look() {
  clearTimeout(typing);
  typing = setTimeout(() => void chat.value.search(words.value), words.value.trim() ? 200 : 0);
}
function clear(event: KeyboardEvent) {
  if (!words.value) return;
  event.stopPropagation();
  words.value = '';
  look();
}

const chats = computed(() => (chat.value.found ?? chat.value.sessions).map(session => ({
  session, id: session.session_id, title: session.title?.trim() || 'Chat without a question', state: chat.value.stateOf(session, now.value),
})));
const about = ({ last_at: last, question_count: questions }: SessionInfo) => `${day.format(new Date(last))}, ${count(questions, 'question')}`;

async function open(id: string) {
  if (id === chat.value.sessionId || await chat.value.openChat(id)) emit('open');
}

// ------------------------------------------------------ what can be done with one
/** The chat whose actions are shown, and which of them asks for more. */
const chosen = ref<{ id: string; doing: '' | 'rename' | 'delete' } | null>(null);
const note = ref('');
const list = ref<HTMLElement | null>(null);
const doing = (id: string) => (chosen.value?.id === id ? chosen.value.doing : null);
async function choose(id: string, what: '' | 'rename' | 'delete' | null) {
  chosen.value = what === null ? null : { id, doing: what };
  note.value = '';
  await nextTick();
  const row = list.value?.querySelector(`[data-chat="${id}"]`);
  if (what === 'rename') row?.querySelector('input')?.select();
  else row?.querySelector<HTMLElement>(what === 'delete' ? '.options button' : '.more')?.focus();
}
async function rename(id: string, event: Event) {
  if (doing(id) !== 'rename') return; // the box also loses the focus when it goes
  const title = (event.target as HTMLInputElement).value;
  await choose(id, null);
  await chat.value.renameChat(id, title);
}
async function remove(id: string) {
  const at = chats.value.findIndex(one => one.id === id);
  if (!await chat.value.deleteChat(id)) return;
  chosen.value = null;
  await chat.value.loadSessions();
  await nextTick();
  const rows = list.value?.querySelectorAll<HTMLElement>('.open') ?? [];
  rows[Math.min(at, rows.length - 1)]?.focus();
}
async function save(id: string) {
  const result = await backend.save_session_export(id).catch((reason: Error) => ({ success: false, error: reason.message, path: '', cancelled: false }));
  await choose(id, null);
  note.value = result.success ? `Saved as ${result.path}` : result.cancelled ? '' : result.error || 'It could not be saved.';
}
</script>

<template>
  <div class="chat-list">
    <input
      v-if="chat.sessions.length >= MANY || words" v-model="words" type="search" class="field" placeholder="Search the chats" aria-label="Search the chats"
      @input="look" @keydown.esc="clear"
    >
    <p v-if="note" class="quiet about" role="status">{{ note }}</p>
    <p v-if="!chats.length" class="quiet about" role="status">{{ words ? 'No chat has these words.' : 'There are no chats about this project yet.' }}</p>
    <ul v-else ref="list">
      <li v-for="{ session, id, title, state } in chats" :key="id" :data-chat="id" :class="{ shown: chatShown && id === chat.sessionId, chosen: chosen?.id === id }">
        <input
          v-if="doing(id) === 'rename'" class="field" :value="title" maxlength="80" aria-label="Name of the chat"
          @keydown.enter.prevent="rename(id, $event)" @keydown.esc.stop="choose(id, null)" @blur="rename(id, $event)"
        >
        <template v-else>
          <button type="button" class="open" :aria-current="chatShown && id === chat.sessionId ? 'true' : undefined" :title="`${title}\n${about(session)}`" @click="open(id)">
            <span class="title">{{ title }}</span>
            <span :class="['doing', state.kind]"><i v-if="state.kind && state.kind !== 'waits'" :class="['dot', state.kind]" aria-hidden="true" /> {{ state.text }}</span>
            <span v-if="session.found" class="found">{{ session.found }}</span>
          </button>
          <button
            type="button" class="more" :aria-expanded="chosen?.id === id" :aria-label="`Change “${title}”`" title="Rename, save or delete"
            @click="choose(id, chosen?.id === id ? null : '')"
          ><svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="3.5" cy="8" r="1.2" /><circle cx="8" cy="8" r="1.2" /><circle cx="12.5" cy="8" r="1.2" /></svg></button>
        </template>
        <div v-if="chosen?.id === id && chosen.doing !== 'rename'" class="options" @keydown.esc.stop="choose(id, null)">
          <template v-if="chosen.doing === 'delete'">
            <span>Delete this chat? Your design stays as it is.</span>
            <button type="button" class="link delete" @click="remove(id)">Delete</button>
            <button type="button" class="link" @click="choose(id, null)">Keep</button>
          </template>
          <template v-else>
            <button type="button" class="link" @click="choose(id, 'rename')">Rename</button>
            <!-- The dialog for the file belongs to KiAssist's own window. -->
            <button v-if="!place" type="button" class="link" title="Saves the chat as a text file" @click="save(id)">Save as text</button>
            <button
              type="button" class="link" :disabled="state.kind === 'waits' || state.kind === 'busy'"
              :title="state.kind === 'waits' || state.kind === 'busy' ? 'The assistant is working in it' : undefined" @click="choose(id, 'delete')"
            >Delete</button>
          </template>
        </div>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.chat-list {
  display: grid;
  align-content: start;
  grid-template-columns: minmax(0, 1fr);
  gap: 6px;
}
.field {
  padding-block: 4px;
}
.about {
  padding-inline: 8px;
  overflow-wrap: anywhere;
}
li {
  position: relative;
  border-radius: 6px;
}
li + li {
  margin-top: 1px;
}
.shown {
  background: var(--tint);
}
.chosen:not(.shown) {
  background: color-mix(in srgb, var(--ink) 6%, transparent);
}
.open {
  display: grid;
  width: 100%;
  padding: 5px 8px;
  border: 0;
  background: none;
  text-align: start;
}
.open:hover:not(:disabled, [aria-current]) {
  background: color-mix(in srgb, var(--ink) 6%, transparent);
}
.shown .open:hover {
  background: none;
}
.open:focus-visible,
.more:focus-visible {
  outline-offset: -2px;
}
.title,
.doing {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.shown .title {
  color: var(--accent);
  font-weight: 600;
}
.doing,
.found {
  color: var(--muted);
  font-size: 12px;
  line-height: 1.35;
}
.doing.waits {
  color: var(--accent);
  font-weight: 600;
}
.doing.failed {
  color: var(--bad);
}
.dot {
  margin-inline-end: 3px;
  vertical-align: 1px;
}
.dot.new {
  background: var(--accent);
}
.found {
  display: -webkit-box;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  overflow-wrap: anywhere;
}
.more {
  position: absolute;
  inset: 3px 3px auto auto;
  padding: 3px;
  border: 0;
  background: none;
  color: var(--muted);
}
.more:hover:not(:disabled) {
  background: color-mix(in srgb, var(--ink) 10%, transparent);
  color: var(--ink);
}
.more svg {
  display: block;
  width: 16px;
  height: 16px;
  fill: currentcolor;
}
/* Shown where the pointer or the focus is; a finger has neither. */
@media (hover: hover) {
  li:not(:hover, :focus-within, .chosen) .more {
    opacity: 0;
  }
}
@media (hover: none) {
  .open {
    padding-inline-end: 30px;
  }
}
li:is(:hover, :focus-within, .chosen) .open {
  padding-inline-end: 30px;
}
.options {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 12px;
  padding: 0 8px 6px;
  font-size: 12px;
}
.options span {
  flex: 1 1 100%;
}
.options .delete {
  color: var(--bad);
}
</style>
