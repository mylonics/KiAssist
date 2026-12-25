<script setup lang="ts">
/** Settings: who answers, and the ways to have an assistant. */
import { onMounted, ref, watch } from 'vue';
import type { ProviderInfo } from '../../types/backend';
import { useProviders } from '../../composables/useProviders';
import { useWindow } from '../../composables/useWindow';
import { backend } from '../../shared/backend';
import LocalModels from './LocalModels.vue';
import ProviderSetup from './ProviderSetup.vue';

const {
  providers, providersLoaded, notice, selectedProvider, selectedModel, availableModels, selectedSecondaryProvider,
  selectedSecondaryModel, availableSecondaryModels, switchingProvider, providerReady, providerNotReadyReason,
  loadProviders, setProvider, setSecondary,
} = useProviders();
const { provider } = useWindow();

/** The way whose setup is open. */
const open = ref(provider.value);
watch(provider, (id) => { if (id) open.value = id; });

const ABOUT: Record<string, string> = {
  gemma4: 'Gemma, on this computer. Nothing leaves it. It answers more simply than the others, and needs a large download',
  local: 'A server of your own, such as Ollama or LM Studio',
};
const about = (info: ProviderInfo) => ABOUT[info.id] ?? (info.agent
  ? `Your subscription, through ${info.agent.program} on this computer` : 'An API key. You pay for what you use');
const state = (info: ProviderInfo) => (
  info.ready ? 'Ready' : info.agent?.checking ? 'Looking…' : info.has_key && info.key_min_length ? 'Key not accepted' : 'Not set up'
);

const value = (event: Event) => (event.target as HTMLSelectElement).value;

// ------------------------------------------ how long a reply works before it asks
const steps = ref<number | null>(null);
const stepsProblem = ref('');
async function loadSteps() {
  const result = await backend.get_step_limit().catch(() => null);
  if (result?.success) steps.value = result.steps;
}
async function saveSteps(event: Event) {
  const text = value(event).trim();
  const result = await backend.set_step_limit(text ? Number(text) : null).catch(error => ({ success: false, error: String(error) }));
  stepsProblem.value = result.success ? '' : result.error ?? 'This was not saved.';
  if (result.success) await loadSteps();
}

/** If the system tells the user when the assistant needs them. */
const callsBack = ref(false);
async function saveCallBack(event: Event) {
  callsBack.value = (event.target as HTMLInputElement).checked;
  await backend.set_call_back(callsBack.value).catch(() => null);
}

onMounted(() => {
  void loadSteps();
  void backend.get_call_back().then(result => { callsBack.value = result.on; }).catch(() => null);
  if (!providersLoaded.value) void loadProviders();
});
</script>

<template>
  <h3>Who answers</h3>
  <p v-if="notice" :class="notice.kind === 'error' ? 'problem' : 'warning'" role="status">{{ notice.text }}</p>
  <dl>
    <dt>In the chat</dt>
    <dd>
      <span class="row">
        <select :value="selectedProvider" :disabled="switchingProvider" aria-label="Who answers in the chat" @change="setProvider(value($event))">
          <option v-for="info in providers" :key="info.id" :value="info.id">{{ info.name }}{{ info.ready ? '' : ' (not set up)' }}</option>
        </select>
        <select :value="selectedModel" :disabled="switchingProvider" aria-label="Model in the chat" @change="setProvider(selectedProvider, value($event))">
          <option v-for="model in availableModels" :key="model.id" :value="model.id">{{ model.name }}</option>
        </select>
      </span>
      <p v-if="providersLoaded && !providerReady" class="warning">
        {{ providerNotReadyReason }} <button type="button" class="link" @click="open = selectedProvider">Set it up</button>
      </p>
    </dd>
    <dt>For small tasks</dt>
    <dd>
      <span class="row">
        <select :value="selectedSecondaryProvider" aria-label="Who does small tasks" @change="setSecondary(value($event))">
          <option v-for="info in providers" :key="info.id" :value="info.id">{{ info.name }}{{ info.ready ? '' : ' (not set up)' }}</option>
        </select>
        <select :value="selectedSecondaryModel" aria-label="Model for small tasks" @change="setSecondary(selectedSecondaryProvider, value($event))">
          <option v-for="model in availableSecondaryModels" :key="model.id" :value="model.id">{{ model.name }}</option>
        </select>
      </span>
      <p class="quiet">Describing a project and naming chats, for example. A quick and cheap one is enough.</p>
    </dd>
    <dt><label for="steps">Asks after</label></dt>
    <dd>
      <span class="row">
        <input id="steps" class="field short" type="number" min="1" max="500" :value="steps" :aria-invalid="Boolean(stepsProblem)" @change="saveSteps"> steps
      </span>
      <p v-if="stepsProblem" class="problem" role="alert">{{ stepsProblem }}</p>
      <p class="quiet">After so many steps in one reply the assistant asks if it should go on. Each step uses tokens.</p>
    </dd>
    <dt>Calls you</dt>
    <dd>
      <label class="option">
        <input type="checkbox" :checked="callsBack" @change="saveCallBack">
        When it needs an answer or has finished something long, and you look at something else
      </label>
    </dd>
  </dl>

  <h3>Ways to have an assistant</h3>
  <ul class="list">
    <li v-for="info in providers" :key="info.id" :class="{ open: open === info.id }">
      <span :class="['state', info.ready ? 'good' : info.has_key && info.key_min_length ? 'bad' : 'quiet']">{{ state(info) }}</span>
      <span class="what"><b>{{ info.name }}</b><br><span class="quiet">{{ about(info) }}</span></span>
      <button v-if="info.ready && info.id !== selectedProvider" type="button" :disabled="switchingProvider" @click="setProvider(info.id)">Use it</button>
      <button type="button" :aria-expanded="open === info.id" @click="open = open === info.id ? '' : info.id">
        {{ open === info.id ? 'Close' : info.ready ? 'Change' : 'Set up' }}
      </button>
      <LocalModels v-if="open === info.id && info.id === 'gemma4'" class="setup" />
      <ProviderSetup v-else-if="open === info.id" :key="info.id" class="setup" :info="info" />
    </li>
  </ul>
</template>

<style scoped>
dl {
  display: grid;
  grid-template-columns: 116px minmax(0, 1fr);
  gap: 12px;
}
dt {
  padding-top: 5px;
}
dd p {
  margin-top: 4px;
}
dd > .option {
  padding-top: 5px;
}
dd .row {
  flex-wrap: wrap;
}
select {
  max-width: 100%;
}
li.open {
  flex-wrap: wrap;
}
.setup {
  flex: 1 0 100%;
  min-width: 0;
  padding: 10px 0 4px;
  border-top: 1px solid var(--line);
}
</style>
