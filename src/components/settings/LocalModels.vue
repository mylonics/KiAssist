<script setup lang="ts">
/** Set up models that run on this computer: the engine, the models, and what they may do. */
import { computed, onMounted, ref } from 'vue';
import { useProviders } from '../../composables/useProviders';

const {
  engineStatus: engine, engineProgress, engineInstalled, gemmaServerStatus: server, gemmaDownloadProgress: download, gemmaError,
  gemmaModels, isLoadingGemmaModels, localSettings, selectedProvider, selectedModel, modelName, setProvider,
  loadGemmaModels, loadEngineStatus, loadLocalSettings, saveLocalSettings, installEngine, cancelEngineInstall,
  downloadGemmaModel, cancelGemmaDownload, deleteGemmaModel, startGemmaServer, stopGemmaServer, stopStrayServer,
} = useProviders();

const KINDS = [
  { id: 'auto', name: 'What is fastest here' }, { id: 'cuda', name: 'NVIDIA CUDA' }, { id: 'vulkan', name: 'Vulkan, any graphics card' },
  { id: 'metal', name: 'Metal, on a Mac' }, { id: 'cpu', name: 'Without a graphics card' },
];
const SIZES = [
  { id: 'default', name: 'Usual (32K)' }, { id: '0', name: 'As much as the memory holds' }, { id: '8192', name: '8K' }, { id: '16384', name: '16K' },
  { id: '32768', name: '32K' }, { id: '65536', name: '64K' }, { id: '131072', name: '128K' },
];

const kind = ref('auto');
const problem = ref('');
const size = computed(() => String(localSettings.value?.n_ctx ?? 'default'));
const installing = computed(() => ['downloading', 'extracting'].includes(engineProgress.value?.status ?? ''));
const downloading = computed(() => download.value?.status === 'downloading');
const starting = computed(() => server.value.state === 'starting');
const removing = ref('');

onMounted(async () => {
  await Promise.all([loadGemmaModels(), loadEngineStatus(), loadLocalSettings()]);
  kind.value = localSettings.value?.backend || 'auto';
});

async function changeKind() {
  await saveLocalSettings({ backend: kind.value });
  await loadEngineStatus();
}
async function install() {
  problem.value = (await installEngine(kind.value)) ?? '';
}
async function remove(id: string) {
  if (removing.value !== id) removing.value = id;
  else {
    removing.value = '';
    await deleteGemmaModel(id);
  }
}

const bytes = (amount: number) => (amount < 1e6 ? `${Math.round(amount / 1e3)} kB` : amount < 1e9 ? `${Math.round(amount / 1e6)} MB` : `${(amount / 1e9).toFixed(1)} GB`);
const left = (seconds: number) => (seconds < 60 ? `${Math.round(seconds)} s` : seconds < 3600 ? `${Math.round(seconds / 60)} min` : `${(seconds / 3600).toFixed(1)} h`);
</script>

<template>
  <div class="stack">
    <p class="quiet">Nothing leaves this computer once the engine and a model are there.</p>

    <h4>1. The engine, llama.cpp</h4>
    <p v-if="engine?.installed">
      <i class="dot" aria-hidden="true" /> It is installed{{ engine.active?.build ? `, build ${engine.active.build}` : '' }}.
      {{ engine.update_available ? 'There is a newer one.' : '' }}
    </p>
    <div v-if="installing && engineProgress" class="progress">
      <span role="status">{{ engineProgress.status === 'extracting' ? 'Unpacking it…' : `Loading ${engineProgress.asset}, ${bytes(engineProgress.downloaded_bytes)} of ${bytes(engineProgress.total_bytes)}` }}</span>
      <button type="button" @click="cancelEngineInstall()">Stop</button>
      <progress max="100" :value="engineProgress.percent" />
    </div>
    <template v-else>
      <div class="row wrap">
        <label class="row">Runs with
          <select v-model="kind" @change="changeKind"><option v-for="one in KINDS" :key="one.id" :value="one.id">{{ one.name }}</option></select>
        </label>
        <button type="button" :class="{ primary: !engine?.installed }" @click="install">
          {{ !engine?.installed ? 'Install the engine' : engine.update_available ? 'Update it' : 'Install it again' }}
        </button>
      </div>
      <p v-if="engine" class="quiet">
        {{ engine.gpu.nvidia ? `This computer has ${engine.gpu.nvidia_name || 'an NVIDIA card'}.` : engine.gpu.vulkan ? 'This computer has a graphics card for Vulkan.' : '' }}
        <template v-if="!engine.plan_error">It loads {{ engine.planned_assets.join(' and ') }} from the releases of llama.cpp on GitHub.</template>
      </p>
      <p v-if="engine?.plan_error || problem" class="problem" role="alert">{{ problem || engine?.plan_error }}</p>
      <p v-else-if="engineProgress?.status === 'error'" class="problem" role="alert">The engine was not installed: {{ engineProgress.error }}</p>
    </template>

    <h4>2. A model</h4>
    <p v-if="isLoadingGemmaModels && !gemmaModels.length" class="quiet">Looking for models…</p>
    <div v-if="downloading && download" class="progress">
      <span role="status">
        Loading {{ download.filename }}, {{ bytes(download.downloaded_bytes) }} of {{ bytes(download.total_bytes) }}{{ download.eta_seconds > 0 ? `, ${left(download.eta_seconds)} left` : '' }}
      </span>
      <button type="button" @click="cancelGemmaDownload()">Stop</button>
      <progress max="100" :value="download.percent" />
    </div>
    <p v-else-if="download?.status === 'error'" class="problem" role="alert">The model was not loaded: {{ download.error }}</p>
    <ul class="models">
      <li v-for="model in gemmaModels" :key="model.id" class="row">
        <span class="what"><b>{{ model.name }}</b> <span class="quiet">{{ model.size_label }}. {{ model.description }}</span></span>
        <button v-if="!model.downloaded" type="button" :disabled="downloading" @click="downloadGemmaModel(model.id)">Download</button>
        <template v-else>
          <span v-if="selectedProvider === 'gemma4' && selectedModel === model.id" class="quiet">In use</span>
          <button v-else type="button" @click="setProvider('gemma4', model.id)">Use it</button>
          <button
            v-if="server.model_id !== model.id" type="button" :disabled="starting || !engineInstalled"
            :title="engineInstalled ? 'Start it now, so that the first answer comes sooner' : 'Install the engine first'" @click="startGemmaServer(model.id)"
          >Start</button>
          <button type="button" :disabled="server.model_id === model.id" @click="remove(model.id)" @blur="removing = ''">
            {{ removing === model.id ? 'Really delete it?' : 'Delete' }}
          </button>
        </template>
      </li>
    </ul>

    <div v-if="server.running || starting" class="working">
      <span role="status">
        {{ starting ? `Starting ${modelName('gemma4', server.starting_model_id || '')}…` : `${modelName('gemma4', server.model_id || '')} is running` }}{{ !starting && server.n_ctx ? `, with ${Math.round(server.n_ctx / 1024)}K of context` : '' }}
      </span>
      <button type="button" @click="stopGemmaServer()">Stop</button>
    </div>
    <p v-if="server.stray" class="warning">
      {{ server.stray.name ? `Another program, ${server.stray.name},` : 'Another program' }} uses the port that the models need. It may be left over from an
      older KiAssist. <button type="button" class="link" @click="stopStrayServer()">Stop it</button>
    </p>
    <pre v-if="gemmaError" class="problem" role="alert">{{ gemmaError }}</pre>

    <h4>What it may do</h4>
    <label class="row wrap">Context
      <select :value="size" @change="saveLocalSettings({ nCtx: ($event.target as HTMLSelectElement).value === 'default' ? -1 : Number(($event.target as HTMLSelectElement).value) })">
        <option v-for="one in SIZES" :key="one.id" :value="one.id">{{ one.name }}</option>
      </select>
      <span class="quiet">How much it can read at once. It counts from the next start, and more needs more memory</span>
    </label>
    <label class="option">
      <input type="checkbox" role="switch" :checked="localSettings?.tools_enabled ?? true" @change="saveLocalSettings({ toolsEnabled: ($event.target as HTMLInputElement).checked })">
      <span>Use KiCad’s tools <span class="quiet">Their description takes about 6K of the context</span></span>
    </label>
  </div>
</template>

<style scoped>
.wrap {
  flex-wrap: wrap;
}
.progress {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 4px 8px;
  align-items: center;
  overflow-wrap: anywhere;
}
progress {
  grid-column: 1 / -1;
  width: 100%;
  accent-color: var(--accent);
}
.models > li {
  padding: 5px 0;
}
.models button {
  flex: none;
}
.what {
  flex: 1;
  min-width: 0;
}
.option {
  align-items: center;
}
</style>
