<script setup lang="ts">
/** The chat about the project. */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import type { WaitingMessage } from '../../types/backend';
import { useChat } from '../../composables/useChat';
import { useKiCad } from '../../composables/useKiCad';
import { useObserved } from '../../composables/useObserved';
import { useProviders } from '../../composables/useProviders';
import { useWindow } from '../../composables/useWindow';
import { piecesOf } from '../../shared/runs';
import MenuButton from '../MenuButton.vue';
import WhoAnswers from '../WhoAnswers.vue';
import ApprovalCard from './ApprovalCard.vue';
import AskingCard from './AskingCard.vue';
import ChatComposer from './ChatComposer.vue';
import ChatEntry from './ChatEntry.vue';
import ChatFailure from './ChatFailure.vue';
import ChatQuestion from './ChatQuestion.vue';
import ChatReply from './ChatReply.vue';
import ContextSent from './ContextSent.vue';
import DescribeProject from './DescribeProject.vue';
import EarlierChats from './EarlierChats.vue';
import PlanProgress from './PlanProgress.vue';
import WorkingText from './WorkingText.vue';

const chat = useObserved(useChat());
useKiCad(); // follows what is selected
const { notice, setNotice, needsSetup, providerReady, providersLoaded, providerNotReadyReason, currentProviderInfo, selectedProvider, refreshProviderModels } = useProviders();
const { asked, openSettings } = useWindow();

const earlier = ref(false);
/** The message whose context is shown. */
const sentWith = ref<string | null>(null);
const composer = ref<InstanceType<typeof ChatComposer> | null>(null);

watch(asked, () => {
  earlier.value = false;
  chat.value.reading = false;
});

const title = computed(() => {
  const first = chat.value.history.find(message => message.role === 'user' && !message.ui_only)?.content ?? chat.value.run?.user_text;
  return first?.trim() || 'New chat';
});
const nothingSaid = computed(() => !chat.value.before.length && !chat.value.run);
/** The plan of each message; one that goes on is shown once, where it is now. */
const plans = computed(() => [...chat.value.before.map(message => message.meta?.plan?.title), chat.value.run?.plan?.title]);
const EXAMPLES = ['Explain this schematic', 'Check the design before I order it', 'Find an LDO for 3.3 V and 500 mA that JLCPCB has in stock', 'What is not connected on the board yet?'];

/** What the model of each provider can take in, known from its last reply. */
const room = ref<Record<string, number>>({});
watch(() => chat.value.run, (run) => { if (run?.context_window && run.context_window !== room.value[run.provider]) room.value[run.provider] = run.context_window; });
/** How much of it this chat uses, in percent. */
const full = computed(() => {
  const { run, history } = chat.value;
  const saved = [...history].reverse().find(message => message.meta?.usage)?.meta;
  const usage = run?.usage && Object.keys(run.usage).length ? run.usage : saved?.usage;
  if (!usage) return 0;
  const tokens = usage.total_tokens ?? (usage.input_tokens ?? 0) + (usage.output_tokens ?? 0);
  const size = room.value[run?.provider ?? saved?.provider ?? ''];
  return size ? Math.min(100, Math.round((tokens / size) * 100)) : 0;
});

// ---------------------------------------------------------------- scrolling
const area = ref<HTMLElement | null>(null);
const talk = ref<HTMLElement | null>(null);
const away = ref(false);
let before = 0;
let sizes: ResizeObserver | undefined;

const isAtEnd = ({ scrollTop, scrollHeight, clientHeight }: HTMLElement) => scrollHeight - scrollTop - clientHeight < 60;

function toEnd() {
  chat.value.reading = false;
  away.value = false;
  area.value?.scrollTo({ top: area.value.scrollHeight });
}
function onScroll() {
  const { scrollTop } = area.value!;
  const atEnd = isAtEnd(area.value!);
  // Further from the end without moving up: the chat got longer, the user did not scroll.
  if (atEnd || scrollTop < before) chat.value.reading = !atEnd;
  away.value = chat.value.reading;
  before = scrollTop;
}
onMounted(() => {
  // The chat gets longer with each word, and pictures arrive later.
  sizes = new ResizeObserver(() => {
    if (earlier.value) return;
    if (chat.value.reading) away.value = !isAtEnd(area.value!);
    else toEnd();
  });
  [area.value, talk.value].forEach(element => element && sizes?.observe(element));
});
onBeforeUnmount(() => sizes?.disconnect());
watch(earlier, async (now) => {
  await nextTick();
  if (now) area.value?.scrollTo({ top: 0 });
  else toEnd();
});

// ------------------------------------------------------------------ actions
async function newChat() {
  if (await chat.value.newChat()) earlier.value = false;
  void composer.value?.focus();
}
const copied = ref(false);
async function copyAll() {
  const text = chat.value.history.filter(message => message.content)
    .map(message => `${message.role === 'user' ? 'You' : 'Assistant'}:\n${message.content}`).join('\n\n');
  await navigator.clipboard.writeText(text);
  copied.value = true;
  setTimeout(() => { copied.value = false; }, 2_000);
}
async function edit(message: WaitingMessage) {
  await chat.value.editWaiting(message);
  void composer.value?.focus();
}
function use(example: string) {
  chat.value.setDraft({ text: example, images: [] });
  void composer.value?.focus();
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
      <button type="button" :disabled="chat.busy || nothingSaid" @click="newChat">New chat</button>
    </header>

    <div ref="area" class="area" @scroll.passive="onScroll">
      <EarlierChats v-if="earlier" @open="earlier = false" />
      <div v-show="!earlier" ref="talk" class="chat" @click.capture="chat.clicked">
        <div v-if="nothingSaid && chat.connected" class="nothing">
          <template v-if="needsSetup && providersLoaded">
            <h2>Choose who answers</h2>
            <p class="quiet">Parts, checks and libraries work without an assistant.</p>
            <WhoAnswers />
          </template>
          <template v-else>
            <h2>What should happen with your design?</h2>
            <p class="quiet">The assistant reads the schematic and the board, and drafts changes. You see every change before it goes into your design.</p>
            <ul class="examples"><li v-for="example in EXAMPLES" :key="example"><button type="button" @click="use(example)">{{ example }}</button></li></ul>
          </template>
        </div>

        <ChatEntry
          v-for="(message, index) in chat.before" :key="message.id" :message="message" :names="chat.names" :busy="chat.busy"
          :go-on="index === chat.before.length - 1 && !chat.run ? chat.goOnLabel(message) : ''"
          :plan-goes-on="plans.lastIndexOf(message.meta?.plan?.title) > index" @sent="sentWith = $event"
        />
        <template v-if="chat.run">
          <ChatQuestion :text="chat.run.user_text" :selection="chat.run.selection" :images="chat.run.images" />
          <div class="reply">
            <ChatReply :pieces="piecesOf(chat.run.parts, chat.run.tool_history)" :names="chat.names" :thoughts="chat.run.thinking" :since="chat.activitySince" />
            <p v-if="chat.thinking" class="quiet">
              <WorkingText :label="(chat.run.activity ?? (chat.run.parts.length ? 'Working' : 'Thinking')).replace(/…$/, '')" :since="chat.activitySince" />
            </p>
            <ApprovalCard v-if="chat.run.approval" :request="chat.run.approval" />
            <AskingCard v-if="chat.run.question" :key="chat.run.question.id" :question="chat.run.question" />
            <ChatFailure v-if="chat.run.error" :error="chat.run.error" :provider="chat.run.provider" :resets-at="chat.run.resets_at" />
          </div>
        </template>
        <DescribeProject />
      </div>
    </div>

    <div class="foot">
      <button v-if="away && !earlier" type="button" class="to-end" @click="toEnd">To the end</button>
      <p v-if="!chat.connected" class="notice" role="status">KiAssist is not running. Start it, and this goes on by itself.</p>
      <p v-else-if="chat.problem" class="notice problem" role="alert">{{ chat.problem }} <button type="button" class="link" @click="chat.clearProblem()">Dismiss</button></p>
      <p v-else-if="providersLoaded && !providerReady && !(needsSetup && nothingSaid)" class="notice">
        {{ providerNotReadyReason }}
        <button type="button" class="link" @click="openSettings('assistant', selectedProvider)">Set it up</button>
        <template v-if="currentProviderInfo?.agent"> or <button type="button" class="link" @click="refreshProviderModels(selectedProvider)">check again</button></template>
      </p>
      <p v-if="notice" :class="['notice', { problem: notice.kind === 'error' }]" role="status">{{ notice.text }} <button type="button" class="link" @click="setNotice(null)">Dismiss</button></p>
      <p v-if="full >= 80" class="notice">This chat fills {{ full }} % of what the model can take in. A new chat gives it room.</p>

      <PlanProgress v-if="chat.run?.plan?.agreed" :plan="chat.run.plan" />
      <ul v-if="(chat.busy && chat.run?.corrections.length) || chat.waiting.length" class="waiting">
        <li v-for="correction in chat.busy ? chat.run!.corrections : []" :key="correction.id">
          <div class="row"><span class="quiet">With the next step</span><button type="button" class="link" @click="chat.withdraw(correction.id)">Take back</button></div>
          <p>{{ correction.text || 'Picture' }}</p>
        </li>
        <li v-for="message in chat.waiting" :key="message.id">
          <div class="row">
            <span class="quiet when">{{ chat.sentWhen(message) }}</span>
            <button v-if="!chat.busy" type="button" class="link" :disabled="!providerReady" @click="chat.sendWaiting(message)">Send now</button>
            <button v-if="!message.shown" type="button" class="link" @click="edit(message)">Edit</button>
            <button type="button" class="link" @click="chat.dropWaiting(message)">Remove</button>
          </div>
          <p>{{ message.shown || message.text || 'Picture' }}</p>
          <p v-if="message.problem" class="problem" role="alert">{{ message.problem }}</p>
        </li>
      </ul>
      <ChatComposer ref="composer" @sent="earlier = false; toEnd()" />
    </div>
    <ContextSent v-if="sentWith !== null" :text="sentWith" @close="sentWith = null" />
  </div>
</template>

<style scoped>
.chat-page {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr) auto;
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
.area {
  overflow: hidden auto;
}
.chat,
.foot {
  width: 100%;
  max-width: 760px;
  margin-inline: auto;
}
.chat {
  gap: 16px;
  padding: 18px 20px;
}
.chat :deep(.picture svg),
.chat :deep(.picture.loading) {
  height: 280px;
}
.foot {
  position: relative;
  padding-inline: 10px;
}
.to-end {
  position: absolute;
  inset: -38px 50% auto auto;
  translate: 50%;
  box-shadow: 0 2px 8px rgb(0 0 0 / 0.16);
}
.nothing {
  gap: 10px;
  padding: 9vh 0 0;
}
.examples {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
</style>
