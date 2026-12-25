<script setup lang="ts">
/** Set up one provider: a program with a sign-in of its own, an API key, or the address of a server. */
import { onMounted, ref } from 'vue';
import type { ProviderInfo } from '../../types/backend';
import { useProviders } from '../../composables/useProviders';

const props = defineProps<{ info: ProviderInfo }>();
const { providers, providerReady, loadProviders, setProvider, saveApiKey, refreshProviderModels, saveLocalBaseUrl, setEffort, detectedLocalModels } = useProviders();

const EFFORT: Record<string, string> = { low: 'Low', medium: 'Medium', high: 'High', xhigh: 'Extra high', max: 'Maximum' };

const text = ref(props.info.id === 'local' ? props.info.base_url ?? '' : '');
const working = ref(false);
const problem = ref('');
const said = ref('');
// They may have signed in since.
onMounted(() => { if (props.info.agent && !props.info.ready) void loadProviders(); });

/** Say why this cannot be a key of this provider. */
function wrongKey(key: string): string {
  const { key_min_length: length, key_prefix: prefix, name } = props.info;
  if (prefix && !key.startsWith(prefix)) return `This does not look like a key of ${name}. Those start with “${prefix}”.`;
  return key.length < length ? `This is too short for a key. It has at least ${length} characters.` : '';
}
async function run(work: () => Promise<{ problem?: string | null; said?: string | null }>) {
  working.value = true;
  problem.value = said.value = '';
  const result = await work();
  working.value = false;
  problem.value = result.problem ?? '';
  said.value = result.said ?? '';
}
/** Let this one answer if nobody can yet, and say so. */
async function takeOver(): Promise<string> {
  if (providerReady.value) return '';
  await setProvider(props.info.id);
  return ` ${props.info.name} answers from now on.`;
}
/** Ask the provider something, to see if it accepts the key. */
const tryKey = async (saved = '') => {
  const failed = await refreshProviderModels(props.info.id);
  if (!failed) return { said: `The key works.${await takeOver()}${saved}` };
  await loadProviders();
  const now = providers.value.find(one => one.id === props.info.id);
  return now?.ready ? { said: `The key is saved, but it could not be tried: ${failed}${saved}` } : { problem: failed };
};
const saveKey = () => run(async () => {
  const key = text.value.trim(), wrong = wrongKey(key);
  if (wrong) return { problem: wrong };
  const saved = await saveApiKey(props.info.id, key);
  if (!saved.ok) return { problem: saved.error || 'The key was not saved.' };
  text.value = '';
  return tryKey(saved.warning ? ` ${saved.warning}` : '');
});
const saveAddress = () => run(async () => {
  const wrong = await saveLocalBaseUrl(text.value.trim());
  if (wrong) return { problem: wrong };
  const failed = await refreshProviderModels(props.info.id);
  return failed ? { problem: `The address is saved, but the server does not answer. ${failed}` } : { said: `The address is saved.${await takeOver()}` };
});
const look = () => run(async () => ({ problem: await refreshProviderModels(props.info.id) }));
const tryAgain = () => run(() => tryKey());
</script>

<template>
  <div class="stack">
    <template v-if="info.agent">
      <p class="quiet">
        KiAssist uses the account you are signed in to there, and does not see your sign-in. Your subscription pays for the
        answers, within its limits.
      </p>
      <p v-if="info.ready"><b>{{ info.agent.program }} {{ info.agent.version }}</b> is signed in: {{ info.agent.account }}.</p>
      <p v-else-if="!info.agent.installed">
        <a :href="info.agent.install_url" target="_blank" rel="noopener">Install {{ info.agent.program }}</a>, run
        <code>{{ info.agent.sign_in }}</code> in a terminal to sign in, and look again.
      </p>
      <p v-else role="status">{{ info.not_ready_reason }}</p>
      <p v-if="info.agent.billed_by_use" class="warning">
        Each request costs extra, because {{ info.agent.program }} uses an API key. To use a subscription, remove the key from it or
        from your environment, and run <code>{{ info.agent.sign_in }}</code> in a terminal.
      </p>
      <div class="row"><button type="button" :disabled="working" @click="look">{{ working ? 'Looking…' : 'Look again' }}</button></div>
    </template>

    <template v-else-if="info.id === 'local'">
      <p class="quiet">
        Any server that speaks OpenAI’s language, such as Ollama (<code>http://localhost:11434/v1</code>) or LM Studio
        (<code>http://localhost:1234/v1</code>).
      </p>
      <form class="row" @submit.prevent="saveAddress">
        <input v-model="text" class="field" aria-label="Address of the server" placeholder="http://localhost:11434/v1" spellcheck="false">
        <button :disabled="working || !text.trim()">Save</button>
        <button type="button" :disabled="working" @click="look">{{ working ? 'Looking…' : 'Look for models' }}</button>
      </form>
      <p v-if="detectedLocalModels.length">It has {{ detectedLocalModels.map(model => model.name).join(', ') }}.</p>
    </template>

    <template v-else>
      <p class="quiet">
        <a v-if="info.key_url" :href="info.key_url" target="_blank" rel="noopener">Get a key</a>{{ info.key_url ? ', and paste it here. ' : '' }}It is kept in
        your computer’s store for passwords{{ info.has_key ? '. There is one already. A new one takes its place.' : '.' }}
      </p>
      <p v-if="info.has_key && !info.ready && !problem" class="problem">{{ info.not_ready_reason }}</p>
      <form class="row" @submit.prevent="saveKey">
        <input v-model="text" class="field" type="password" :aria-label="`API key for ${info.name}`" placeholder="API key" autocomplete="off">
        <button class="primary" :disabled="working || !text.trim()">{{ working && text ? 'Trying it…' : 'Save the key' }}</button>
      </form>
      <div v-if="info.has_key" class="row">
        <button type="button" :disabled="working" title="Asks for the models that it can use" @click="tryAgain">{{ working ? 'Trying it…' : 'Try the key' }}</button>
      </div>
    </template>

    <p v-if="problem" class="problem" role="alert">{{ problem }}</p>
    <p v-else-if="said" role="status">{{ said }}</p>

    <label v-if="info.effort_levels?.length" class="row">
      Effort
      <select :value="info.effort ?? ''" @change="setEffort(info.id, ($event.target as HTMLSelectElement).value)">
        <option value="">As the model likes</option>
        <option v-for="level in info.effort_levels" :key="level" :value="level">{{ EFFORT[level] ?? level }}</option>
      </select>
      <span class="quiet">More takes longer and {{ info.agent ? 'reaches the limits of your plan sooner' : 'costs more' }}</span>
    </label>
  </div>
</template>

<style scoped>
form .field {
  flex: 1;
}
label.row {
  flex-wrap: wrap;
}
</style>
