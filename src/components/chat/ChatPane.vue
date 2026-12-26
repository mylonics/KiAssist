<script setup lang="ts">
/** The chat, as every window shows it: what was said, the running reply, what waits, and the message box. */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import type { WaitingMessage } from '../../types/backend';
import { useBeside } from '../../composables/useBeside';
import { useChat } from '../../composables/useChat';
import { useKiCad } from '../../composables/useKiCad';
import { useObserved } from '../../composables/useObserved';
import { useProviders } from '../../composables/useProviders';
import { lastThought, piecesOf } from '../../shared/runs';
import { clickedPage, readingsOf } from '../../shared/sheets';
import Notices from '../Notices.vue';
import WhoAnswers from '../WhoAnswers.vue';
import ApprovalCard from './ApprovalCard.vue';
import AskedBeside from './AskedBeside.vue';
import AskingCard from './AskingCard.vue';
import ChatComposer from './ChatComposer.vue';
import ChatEntry from './ChatEntry.vue';
import ChatFailure from './ChatFailure.vue';
import ChatList from './ChatList.vue';
import ChatQuestion from './ChatQuestion.vue';
import ChatReply from './ChatReply.vue';
import PlanProgress from './PlanProgress.vue';
import WorkingText from './WorkingText.vue';

/** The earlier chats are shown in its place. */
const earlier = defineModel<boolean>('earlier', { required: true });
const emit = defineEmits<{ /** The user wants to see what goes to the model with *text*. */ sent: [text: string] }>();

const chat = useObserved(useChat());
useKiCad(); // follows what is selected
const { notice, setNotice, needsSetup, providerReady, providersLoaded } = useProviders();

/** The last reply; what was asked beside it can come after it. */
const lastReply = computed(() => (chat.value.run ? '' : [...chat.value.before].reverse().find(message => !message.meta?.beside)?.id));
/** A side question is being answered, and its page is not shown. */
const asideHidden = computed(() => Boolean(chat.value.side && !chat.value.side.done && besidePage.value !== 'side'));
/** What the reply in another chat is about. */
const otherChat = computed(() => {
  const { elsewhere } = chat.value;
  const name = elsewhere ? chat.value.nameOf(elsewhere.session_id) || elsewhere.user_text : '';
  return name.length > 60 ? `${name.slice(0, 59)}…` : name;
});

const composer = ref<InstanceType<typeof ChatComposer> | null>(null);

const nothingSaid = computed(() => !chat.value.before.length && !chat.value.run);
/** Before anything else, the user has to choose who answers. */
const choosing = computed(() => nothingSaid.value && needsSetup.value && providersLoaded.value);
/** The plan of each message; one that goes on is shown once, where it is now. */
const plans = computed(() => [...chat.value.before.map(message => message.meta?.plan?.title), chat.value.run?.plan?.title]);

/** The datasheets that were read in this chat, which a reply can name later too. */
const readings = computed(() => readingsOf([...chat.value.before.flatMap(message => message.meta?.tool_history ?? []), ...(chat.value.run?.tool_history ?? [])]));
const { openSheet, openSide, page: besidePage } = useBeside();
function clicked(event: MouseEvent) {
  const place = clickedPage(event.target);
  if (place) openSheet(place);
  else chat.value.clicked(event);
}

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
/** A message that waits, in words. */
const named = (text: string, added: string[] = []) => [text, ...added].filter(Boolean).join('\n') || 'Picture';
const focus = () => composer.value?.focus();
async function newChat() {
  if (nothingSaid.value || await chat.value.newChat()) earlier.value = false;
  void focus();
}
async function edit(message: WaitingMessage) {
  await chat.value.editWaiting(message);
  void focus();
}
defineExpose({ focus, newChat });
</script>

<template>
  <div class="pane">
    <div ref="area" class="area" @scroll.passive="onScroll">
      <div v-if="earlier" class="earlier"><ChatList @open="earlier = false" /></div>
      <div v-show="!earlier" ref="talk" class="chat" @click.capture="clicked">
        <div v-if="nothingSaid && chat.connected" class="nothing">
          <template v-if="choosing">
            <h2>Choose who answers</h2>
            <p class="quiet">Parts, checks and libraries work without an assistant.</p>
            <WhoAnswers />
          </template>
          <slot v-else name="empty" />
        </div>

        <ChatEntry
          v-for="(message, index) in chat.before" :key="message.id" :message="message" :names="chat.names" :readings="readings" :busy="chat.busy"
          :go-on="message.id === lastReply ? chat.goOnLabel(message) : ''"
          :plan-goes-on="plans.lastIndexOf(message.meta?.plan?.title) > index" @sent="emit('sent', $event)"
        />
        <template v-if="chat.run">
          <ChatQuestion :text="chat.run.user_text" :selection="chat.run.selection" :images="chat.run.images" :added="chat.run.added" />
          <AskedBeside v-for="message in chat.beside" :key="message.id" :message="message" />
          <div class="reply">
            <ChatReply :pieces="piecesOf(chat.run.parts, chat.run.tool_history)" :names="chat.names" :readings="readings" :thoughts="chat.run.thinking" />
            <p v-if="chat.thinking" class="quiet doing">
              <WorkingText :label="(chat.run.activity ?? (chat.run.parts.length ? 'Working' : 'Thinking')).replace(/…$/, '')" :since="chat.activitySince" />
              <span v-if="lastThought(chat.run.thought)" class="thought">{{ lastThought(chat.run.thought) }}</span>
            </p>
            <ApprovalCard v-if="chat.run.approval" :request="chat.run.approval" />
            <AskingCard v-if="chat.run.question" :key="chat.run.question.id" :question="chat.run.question" />
            <ChatFailure v-if="chat.run.error" :error="chat.run.error" :provider="chat.run.provider" :resets-at="chat.run.resets_at" />
          </div>
        </template>
        <slot name="end" />
      </div>
    </div>

    <div class="foot">
      <button v-if="away && !earlier" type="button" class="to-end" @click="toEnd">To the end</button>
      <Notices :model="!choosing" />
      <p v-if="notice" :class="['notice', { problem: notice.kind === 'error' }]" role="status">{{ notice.text }} <button type="button" class="link" @click="setNotice(null)">Dismiss</button></p>
      <p v-if="full >= 80" class="notice">This chat fills {{ full }} % of what the model can take in. A new chat gives it room.</p>

      <p v-if="chat.elsewhere" class="notice" role="status">
        The assistant {{ chat.elsewhere.approval || chat.elsewhere.question ? 'waits for you' : 'works' }} in “{{ otherChat }}”. What you send here gets its turn after that.
        <button type="button" class="link" @click="chat.openChat(chat.elsewhere.session_id)">Go there</button>
      </p>

      <PlanProgress v-if="chat.run?.plan?.agreed" :plan="chat.run.plan" />
      <ul v-if="(chat.busy && chat.run?.corrections.length) || chat.waiting.length || asideHidden" class="waiting">
        <li v-if="chat.side && asideHidden">
          <div class="row"><span class="quiet">Answered beside the reply…</span><button type="button" class="link" @click="openSide(chat.side.stream_id)">Show</button></div>
          <p>{{ named(chat.side.user_text, chat.side.added) }}</p>
        </li>
        <li v-for="correction in chat.busy ? chat.run!.corrections : []" :key="correction.id">
          <div class="row"><span class="quiet">With the next step</span><button type="button" class="link" @click="chat.withdraw(correction.id)">Take back</button></div>
          <p>{{ named(correction.text, correction.added) }}</p>
        </li>
        <li v-for="message in chat.waiting" :key="message.id">
          <div class="row">
            <span class="quiet when">{{ chat.sentWhen(message) }}</span>
            <button v-if="!chat.occupied" type="button" class="link" :disabled="!providerReady" @click="chat.sendWaiting(message)">Send now</button>
            <button v-if="!message.shown" type="button" class="link" @click="edit(message)">Edit</button>
            <button type="button" class="link" @click="chat.dropWaiting(message)">Remove</button>
          </div>
          <p>{{ named(message.shown || message.text, message.added?.map(({ label }) => label)) }}</p>
          <p v-if="message.problem" class="problem" role="alert">{{ message.problem }}</p>
        </li>
      </ul>
      <ChatComposer ref="composer" @sent="earlier = false; toEnd()" />
    </div>
  </div>
</template>

<style scoped>
.pane {
  display: grid;
  grid-template-rows: minmax(0, 1fr) auto;
  grid-template-columns: minmax(0, 1fr);
  min-height: 0;
  container: pane / inline-size;
}
.area {
  overflow: hidden auto;
}
.earlier {
  max-width: 720px;
  margin-inline: auto;
  padding: 10px;
}
.foot {
  position: relative;
}
.to-end {
  position: absolute;
  inset: -38px 50% auto auto;
  translate: 50%;
  box-shadow: 0 2px 8px rgb(0 0 0 / 0.16);
}
@container pane (min-width: 560px) {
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
    padding-inline: 10px;
  }
  .nothing {
    gap: 10px;
    padding: 9vh 0 0;
  }
}
</style>
