<script setup lang="ts">
/** For developers: what goes to the model, what the windows ask the backend, and what is known of the project. */
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, watch } from 'vue';
import { backend, callListeners, type Call } from '../shared/backend';
import type { ApiResult, LLMLogEntry } from '../types/backend';
import { useWindow } from '../composables/useWindow';

type Tab = 'model' | 'calls' | 'project';

const TABS: { id: Tab; name: string }[] = [{ id: 'model', name: 'Model' }, { id: 'calls', name: 'Calls' }, { id: 'project', name: 'Project' }];
const KEPT = 200;
/** Calls that go out every few seconds and say nothing new. */
const QUIET = new Set(['get_llm_log', 'get_projects_list', 'echo_message', 'get_kicad_setup']);

const { logEntry, setForDevelopers } = useWindow();
const tab = ref<Tab>('model');
const filter = ref('');
const area = ref<HTMLElement | null>(null);

const has = (texts: unknown[]) => {
  const words = filter.value.trim().toLowerCase();
  return !words || texts.some(text => String(text).toLowerCase().includes(words));
};
const time = (stamp: number) => new Date(stamp).toLocaleTimeString();
const duration = (milliseconds: number) => (milliseconds < 1000 ? `${Math.round(milliseconds)} ms` : `${(milliseconds / 1000).toFixed(1)} s`);
const json = (value: unknown) => {
  const text = typeof value === 'string' ? value : JSON.stringify(value, null, 2) ?? '';
  return text.length > 20_000 ? `${text.slice(0, 20_000)}\n… ${text.length.toLocaleString()} characters` : text;
};

// ------------------------------------------------------------------- model
const entries = ref<LLMLogEntry[]>([]);
const open = reactive(new Set<string>());
const shownEntries = computed(() => entries.value.filter(one => has([one.provider, one.model, one.response_text, ...one.messages.map(message => message.content)])));

async function readLog() {
  // One that still runs is read again until it is done.
  const pending = entries.value.findIndex(one => !one.done);
  const since = entries.value[(pending < 0 ? entries.value.length : pending) - 1]?.id ?? null;
  const result = await backend.get_llm_log(since).catch(() => null);
  if (!result?.entries?.length) return;
  const news = new Map(result.entries.map(one => [one.id, one]));
  const atEnd = !area.value || area.value.scrollHeight - area.value.scrollTop - area.value.clientHeight < 80;
  entries.value = [...entries.value.map(one => news.get(one.id) ?? one), ...result.entries.filter(one => !entries.value.some(old => old.id === one.id))].slice(-KEPT);
  await nextTick();
  if (atEnd && tab.value === 'model') area.value?.scrollTo({ top: area.value.scrollHeight });
}

watch(logEntry, async (wanted) => {
  if (!wanted) return;
  tab.value = 'model';
  filter.value = '';
  await readLog();
  open.add(wanted.id);
  await nextTick();
  area.value?.querySelector(`[data-entry="${CSS.escape(wanted.id)}"]`)?.scrollIntoView({ block: 'start' });
}, { immediate: true });

// ------------------------------------------------------------------- calls
const calls = shallowRef<Call[]>([]);
const shownCalls = computed(() => calls.value.filter(one => has([one.method, json(one.args), json(one.result ?? one.error)])));
const note = (one: Call) => { if (!QUIET.has(one.method)) calls.value = [...calls.value, one].slice(-KEPT); };

function clear() {
  if (tab.value === 'calls') calls.value = [];
  else {
    entries.value = [];
    void backend.clear_llm_log().catch(() => null);
  }
}

// ----------------------------------------------------------------- project
const texts = reactive({ raw: '', summary: '', sent: '' });
const busy = ref('');
const problem = ref('');
async function read(what: keyof typeof texts, ask: () => Promise<ApiResult & { context?: string; system_prompt?: string }>) {
  busy.value = what;
  problem.value = '';
  const result = await ask().catch((reason: Error) => ({ success: false, error: reason.message, context: '', system_prompt: '' }));
  busy.value = '';
  if (result.success) texts[what] = result.context ?? result.system_prompt ?? '';
  else problem.value = result.error ?? 'It did not work.';
}

let timer: ReturnType<typeof setInterval> | undefined;
onMounted(async () => {
  callListeners.add(note);
  timer = setInterval(() => { if (tab.value === 'model' && !document.hidden) void readLog(); }, 2_000);
  void readLog();
  const kept = await backend.get_cached_project_context().catch(() => null);
  if (kept?.raw) texts.raw = kept.raw;
  if (kept?.synthesized) texts.summary = kept.synthesized;
});
onBeforeUnmount(() => {
  clearInterval(timer);
  callListeners.delete(note);
});
</script>

<template>
  <aside class="log" aria-label="For developers">
    <header class="row">
      <div class="tabs row" role="group" aria-label="Log">
        <button v-for="one in TABS" :key="one.id" type="button" :aria-pressed="tab === one.id" @click="tab = one.id">{{ one.name }}</button>
      </div>
      <button v-if="tab !== 'project'" type="button" class="link push" @click="clear">Clear</button>
      <button type="button" :class="['link', { push: tab === 'project' }]" title="It can be shown again in the settings" @click="setForDevelopers(false)">Hide</button>
    </header>
    <input v-if="tab !== 'project'" v-model="filter" class="field" type="search" placeholder="Filter" aria-label="Filter the log">

    <div ref="area" class="lines">
      <template v-if="tab === 'model'">
        <p v-if="!shownEntries.length" class="quiet">Nothing was sent to a model yet.</p>
        <details
          v-for="one in shownEntries" :key="one.id" :data-entry="one.id" :open="open.has(one.id)"
          @toggle="($event.target as HTMLDetailsElement).open ? open.add(one.id) : open.delete(one.id)"
        >
          <summary>
            <i :class="['dot', { err: one.error, busy: !one.done }]" aria-hidden="true" /> {{ one.model }}
            <span class="quiet">{{ one.provider }}, {{ one.done ? duration(one.duration_ms) : 'running' }}, {{ time(one.timestamp * 1000) }}</span>
          </summary>
          <template v-if="open.has(one.id)">
            <p v-if="one.usage.input_tokens" class="quiet">{{ one.usage.input_tokens.toLocaleString() }} tokens in, {{ (one.usage.output_tokens ?? 0).toLocaleString() }} out</p>
            <p v-if="one.error" class="problem">{{ one.error }}</p>
            <details><summary>System prompt, {{ one.system_prompt.length.toLocaleString() }} characters</summary><pre>{{ one.system_prompt }}</pre></details>
            <details>
              <summary>Messages, {{ one.messages.length }}</summary>
              <template v-for="(message, index) in one.messages" :key="index">
                <h4>{{ message.role }}</h4>
                <pre v-if="message.content">{{ message.content }}</pre>
                <pre v-for="call in message.tool_calls" :key="call.id">{{ call.name }} {{ json(call.arguments) }}</pre>
                <pre v-for="result in message.tool_results" :key="result.tool_call_id" :class="{ problem: result.is_error }">{{ result.content }}</pre>
              </template>
            </details>
            <details v-if="one.tool_names.length"><summary>Tools, {{ one.tool_count }}</summary><p class="quiet">{{ one.tool_names.join(', ') }}</p></details>
            <h4>Answer</h4>
            <pre v-if="one.response_text">{{ one.response_text }}</pre>
            <pre v-for="call in one.response_tool_calls" :key="call.id">{{ call.name }} {{ json(call.arguments) }}</pre>
          </template>
        </details>
      </template>

      <template v-else-if="tab === 'calls'">
        <p v-if="!shownCalls.length" class="quiet">Calls of this window appear here from now on.</p>
        <details v-for="(one, index) in shownCalls" :key="index">
          <summary><i :class="['dot', { err: one.error }]" aria-hidden="true" /> {{ one.method }} <span class="quiet">{{ duration(one.milliseconds) }}, {{ time(one.started) }}</span></summary>
          <h4>Asked</h4><pre>{{ json(one.args) }}</pre>
          <h4>Answer</h4><pre>{{ json(one.result ?? one.error) }}</pre>
        </details>
      </template>

      <template v-else>
        <p v-if="problem" class="problem" role="alert">{{ problem }}</p>
        <section v-for="[id, name, ask] in ([
          ['raw', 'Read from the design', () => backend.get_raw_project_context()],
          ['summary', 'Summary by the quick model', () => backend.get_synthesized_project_context()],
          ['sent', 'Last system prompt', () => backend.get_last_llm_context()],
        ] as const)" :key="id"
        >
          <div class="row"><h4>{{ name }}</h4><button type="button" class="link push" :disabled="Boolean(busy)" @click="read(id, ask)">{{ busy === id ? 'Reading…' : 'Read' }}</button></div>
          <pre v-if="texts[id]">{{ texts[id] }}</pre>
        </section>
      </template>
    </div>
  </aside>
</template>

<style scoped>
.log {
  display: grid;
  grid-template-rows: auto auto minmax(0, 1fr);
  gap: 8px;
  min-width: 0;
  min-height: 0;
  padding: 10px 12px;
  border-inline-start: 1px solid var(--line);
}
.tabs button {
  padding: 3px 8px;
  border-color: transparent;
}
.tabs button[aria-pressed='true'] {
  border-color: var(--line);
  background: var(--raised);
  font-weight: 600;
}
.lines {
  display: grid;
  align-content: start;
  grid-template-columns: minmax(0, 1fr);
  grid-row: 3;
  gap: 4px;
  overflow-y: auto;
}
summary {
  padding: 3px 0;
  overflow-wrap: anywhere;
}
details details {
  margin-inline-start: 12px;
}
h4 {
  margin-top: 6px;
}
pre {
  max-height: 320px;
}
</style>
