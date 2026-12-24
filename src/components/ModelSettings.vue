<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';
import type { ProviderInfo } from '../types/backend';
import { useProviders } from '../composables/useProviders';
import { backend } from '../shared/backend';

const props = defineProps<{
  /** Provider whose setup section should be shown first. */
  initialProvider?: string;
}>();

const p = useProviders();

const configuring = ref(props.initialProvider || p.selectedProvider.value || 'gemma4');
watch(() => props.initialProvider, (v) => { if (v) selectConfig(v); });

const configuringInfo = computed(() => p.providers.value.find(x => x.id === configuring.value));

// ---- API keys ----------------------------------------------------------
const apiKeyInput = ref('');
const apiKeyError = ref('');
const apiKeySuccess = ref('');
const refreshingModels = ref(false);
const refreshError = ref('');

const EFFORT_LABELS: Record<string, string> = {
  low: 'Low', medium: 'Medium', high: 'High', xhigh: 'Extra high', max: 'Maximum',
};

function validateKey(key: string, info: ProviderInfo): string | null {
  if (key.length < info.key_min_length) {
    return `API key seems too short (minimum ${info.key_min_length} characters).`;
  }
  if (info.key_prefix && !key.startsWith(info.key_prefix)) {
    return `This doesn't look like a ${info.name} API key (expected it to start with "${info.key_prefix}").`;
  }
  return null;
}

async function saveKey() {
  const key = apiKeyInput.value.trim();
  const info = configuringInfo.value;
  if (!key || !info) return;
  apiKeyError.value = '';
  apiKeySuccess.value = '';
  const invalid = validateKey(key, info);
  if (invalid) { apiKeyError.value = invalid; return; }
  const result = await p.saveApiKey(info.id, key);
  if (!result.ok) { apiKeyError.value = result.error || 'Could not save the key.'; return; }
  apiKeyInput.value = '';
  apiKeySuccess.value = result.warning || `${info.name} key saved.`;
}

async function refreshModels(providerId: string) {
  refreshingModels.value = true;
  refreshError.value = '';
  refreshError.value = (await p.refreshProviderModels(providerId)) || '';
  refreshingModels.value = false;
}

// ---- Local (Ollama / LM Studio) ---------------------------------------
const localUrlInput = ref('');
const localUrlMessage = ref('');
const detectingLocal = ref(false);

async function saveLocalUrl() {
  const url = localUrlInput.value.trim();
  if (!url) { localUrlMessage.value = 'Server URL cannot be empty.'; return; }
  localUrlMessage.value = (await p.saveLocalBaseUrl(url)) || 'Saved.';
}

async function detectLocal() {
  detectingLocal.value = true;
  localUrlMessage.value = (await p.refreshProviderModels('local')) || '';
  detectingLocal.value = false;
}

// ---- Built-in local models (llama.cpp) ---------------------------------
const backendChoice = ref('auto');
const engineMessage = ref('');
const ctxChoice = ref<string>('default');
const CTX_OPTIONS: Array<{ value: string; label: string }> = [
  { value: 'default', label: 'Default (32K)' },
  { value: '0', label: 'Auto — largest that fits in memory' },
  { value: '8192', label: '8K' },
  { value: '16384', label: '16K' },
  { value: '32768', label: '32K' },
  { value: '65536', label: '64K' },
  { value: '131072', label: '128K' },
];

const engine = computed(() => p.engineStatus.value);
const installing = computed(() => ['downloading', 'extracting'].includes(p.engineProgress.value?.status ?? ''));
const serverStarting = computed(() => p.gemmaServerStatus.value.state === 'starting');

async function installEngine() {
  engineMessage.value = (await p.installEngine(backendChoice.value)) || '';
}

async function onBackendChange() {
  await p.saveLocalSettings({ backend: backendChoice.value });
  await p.loadEngineStatus();
}

async function onCtxChange() {
  const nCtx = ctxChoice.value === 'default' ? -1 : Number(ctxChoice.value);
  await p.saveLocalSettings({ nCtx });
}

async function onToolsToggle(event: Event) {
  await p.saveLocalSettings({ toolsEnabled: (event.target as HTMLInputElement).checked });
}

async function stopStray() {
  const s = p.gemmaServerStatus.value.stray;
  const what = s?.name ? `${s.name} (PID ${s.pid})` : 'the process';
  if (!window.confirm(`Stop ${what}? It is using the local model server port.`)) return;
  await p.stopStrayServer();
}

function formatBytes(bytes: number): string {
  if (!bytes) return '0 B';
  const sizes = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), sizes.length - 1);
  return `${(bytes / Math.pow(1024, i)).toFixed(1)} ${sizes[i]}`;
}

function formatEta(seconds: number): string {
  if (seconds <= 0) return '';
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`;
  return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`;
}

function selectConfig(id: string) {
  configuring.value = id;
  apiKeyInput.value = '';
  apiKeyError.value = '';
  apiKeySuccess.value = '';
  refreshError.value = '';
  if (id === 'gemma4') loadLocalModelState();
  // They may have signed in since.
  const info = p.providers.value.find(x => x.id === id);
  if (info?.agent && !info.ready) void p.loadProviders();
  if (id === 'local') localUrlInput.value = p.providers.value.find(x => x.id === 'local')?.base_url ?? '';
}

async function loadLocalModelState() {
  await Promise.all([p.loadGemmaModels(), p.loadEngineStatus(), p.loadLocalSettings()]);
  const s = p.localSettings.value;
  if (s) {
    backendChoice.value = s.backend || 'auto';
    ctxChoice.value = s.n_ctx === null || s.n_ctx === undefined ? 'default' : String(s.n_ctx);
  }
}

function providerStatus(info: ProviderInfo): 'ok' | 'missing' | 'neutral' {
  if (info.id === 'local') return info.ready ? 'ok' : 'neutral';
  return info.ready ? 'ok' : 'missing';
}

// ---- How long a reply works before it asks -----------------------------
const stepLimit = ref<number | null>(null);
const stepLimitError = ref('');

async function saveStepLimit(event: Event) {
  const text = (event.target as HTMLInputElement).value.trim();
  const result = await backend.set_step_limit(text ? Number(text) : null).catch(error => ({ success: false, error: String(error) }));
  stepLimitError.value = result.success ? '' : result.error ?? 'This was not saved.';
  if (result.success) await loadStepLimit();
}

async function loadStepLimit() {
  const result = await backend.get_step_limit().catch(() => null);
  if (result?.success) stepLimit.value = result.steps;
}

onMounted(async () => {
  void loadStepLimit();
  if (!p.providersLoaded.value) await p.loadProviders();
  selectConfig(configuring.value);
});
</script>

<template>
  <div class="model-settings">
    <!-- ================= Model selection ================= -->
    <section class="settings-section">
      <h4 class="settings-section-title">Chat models</h4>

      <div v-if="p.notice.value" :class="['notice', `notice-${p.notice.value.kind}`]">
        <span class="material-icons">{{ p.notice.value.kind === 'error' ? 'error_outline' : 'info' }}</span>
        <span>{{ p.notice.value.text }}</span>
      </div>

      <div class="settings-model-row">
        <label class="modal-label">Main model</label>
        <p class="settings-hint">Used for chat and in-depth tasks.</p>
        <div class="settings-model-selects">
          <select
            class="model-select"
            :value="p.selectedProvider.value"
            :disabled="p.switchingProvider.value"
            aria-label="Main AI provider"
            @change="p.setProvider(($event.target as HTMLSelectElement).value)"
          >
            <option v-for="info in p.providers.value" :key="info.id" :value="info.id">
              {{ info.name }}{{ info.ready ? '' : ' (not set up)' }}
            </option>
          </select>
          <select
            class="model-select"
            :value="p.selectedModel.value"
            :disabled="p.switchingProvider.value"
            aria-label="Main AI model"
            @change="p.setProvider(p.selectedProvider.value, ($event.target as HTMLSelectElement).value)"
          >
            <option v-for="m in p.availableModels.value" :key="m.id" :value="m.id">{{ m.name }}</option>
          </select>
        </div>
        <div v-if="p.currentProviderInfo.value && !p.currentProviderInfo.value.ready" class="model-status-warning">
          <span class="material-icons">warning_amber</span>
          <span>{{ p.providerNotReadyReason.value }}</span>
          <button class="btn-link" @click="selectConfig(p.selectedProvider.value)">Set up</button>
        </div>
      </div>

      <div class="settings-model-row">
        <label class="modal-label">Quick model</label>
        <p class="settings-hint">Used for background work such as summarising project context.</p>
        <div class="settings-model-selects">
          <select
            class="model-select"
            :value="p.selectedSecondaryProvider.value"
            aria-label="Quick AI provider"
            @change="p.setSecondary(($event.target as HTMLSelectElement).value)"
          >
            <option v-for="info in p.providers.value" :key="info.id" :value="info.id">
              {{ info.name }}{{ info.ready ? '' : ' (not set up)' }}
            </option>
          </select>
          <select
            class="model-select"
            :value="p.selectedSecondaryModel.value"
            aria-label="Quick AI model"
            @change="p.setSecondary(p.selectedSecondaryProvider.value, ($event.target as HTMLSelectElement).value)"
          >
            <option v-for="m in p.availableSecondaryModels.value" :key="m.id" :value="m.id">{{ m.name }}</option>
          </select>
        </div>
      </div>
      <div class="settings-model-row">
        <label class="modal-label" for="step-limit">Steps before it asks</label>
        <p class="settings-hint">After this many steps in one reply the assistant asks if it should go on. Each step uses tokens.</p>
        <div class="settings-model-selects">
          <input
            id="step-limit" class="model-select" type="number" min="1" max="500" :value="stepLimit"
            :aria-invalid="Boolean(stepLimitError)" @change="saveStepLimit"
          >
        </div>
        <p v-if="stepLimitError" class="settings-hint" role="alert">{{ stepLimitError }}</p>
      </div>
    </section>

    <!-- ================= Provider setup ================= -->
    <section class="settings-section">
      <h4 class="settings-section-title">Provider setup</h4>
      <div class="provider-tabs" role="tablist">
        <button
          v-for="info in p.providers.value"
          :key="info.id"
          role="tab"
          :aria-selected="configuring === info.id"
          :class="['provider-tab', { active: configuring === info.id }]"
          @click="selectConfig(info.id)"
        >
          {{ info.name }}
          <span v-if="providerStatus(info) === 'ok'" class="key-indicator key-ok" title="Ready">&#10003;</span>
          <span v-else-if="providerStatus(info) === 'missing'" class="key-indicator key-missing" title="Not set up">&#10007;</span>
        </button>
      </div>

      <!-- Cloud providers -->
      <div v-if="configuringInfo && !['local', 'gemma4'].includes(configuring)" class="provider-pane">
        <template v-if="configuringInfo.agent">
          <p class="modal-description">
            Answers come through {{ configuringInfo.agent.program }} on this computer, with the account you are signed in to
            there. A subscription pays for them, within its limits, instead of an API key. KiAssist does not see your sign-in.
          </p>
          <div class="card">
            <div class="card-header">
              <span class="material-icons">terminal</span>
              <strong>{{ configuringInfo.agent.program }} {{ configuringInfo.agent.version }}</strong>
              <span v-if="configuringInfo.ready" class="pill pill-ok">ready</span>
              <span v-else-if="!configuringInfo.agent.checking" class="pill pill-missing">
                {{ configuringInfo.agent.installed ? 'not ready' : 'not installed' }}
              </span>
            </div>
            <p v-if="configuringInfo.ready" class="settings-hint">Paid by: {{ configuringInfo.agent.account }}</p>
            <p v-else-if="!configuringInfo.agent.installed" class="settings-hint">
              <a :href="configuringInfo.agent.install_url" target="_blank" rel="noopener">Install {{ configuringInfo.agent.program }}</a>,
              run <code>{{ configuringInfo.agent.sign_in }}</code> in a terminal to sign in, and check again.
            </p>
            <p v-else class="settings-hint" role="status">{{ configuringInfo.not_ready_reason }}</p>
            <p v-if="configuringInfo.agent.billed_by_use" class="settings-hint warn-text">
              Each request is billed by use. To use a subscription, remove the API key from {{ configuringInfo.agent.program }}
              or your environment, then run <code>{{ configuringInfo.agent.sign_in }}</code> in a terminal.
            </p>
            <div class="inline-row">
              <button class="btn-secondary btn-sm" :disabled="refreshingModels" @click="refreshModels(configuring)">
                <span class="material-icons btn-icon" :class="{ spinning: refreshingModels }">refresh</span>
                {{ refreshingModels ? 'Checking…' : 'Check again' }}
              </button>
            </div>
          </div>
        </template>
        <template v-else>
          <p class="modal-description">
            <template v-if="configuringInfo.has_key">A {{ configuringInfo.name }} API key is configured. Enter a new one to replace it.</template>
            <template v-else>Enter your {{ configuringInfo.name }} API key.</template>
            <template v-if="configuringInfo.key_url">
              Get a key at <a :href="configuringInfo.key_url" target="_blank" rel="noopener">{{ configuringInfo.key_url }}</a>.
            </template>
            Keys are stored in your operating system's credential store.
          </p>
          <div class="inline-row">
            <input
              v-model="apiKeyInput"
              type="password"
              class="api-key-input"
              :placeholder="`${configuringInfo.name} API key`"
              autocomplete="off"
              @keydown.enter="saveKey"
            />
            <button class="btn-primary btn-sm" :disabled="!apiKeyInput.trim()" @click="saveKey">Save key</button>
          </div>
          <div v-if="apiKeyError" class="error-banner"><span class="material-icons error-icon">warning</span>{{ apiKeyError }}</div>
          <div v-else-if="apiKeySuccess" class="success-banner banner">{{ apiKeySuccess }}</div>
        </template>
        <div v-if="configuringInfo.effort_levels?.length" class="inline-row">
          <label class="modal-label inline-label" for="effort-select">Effort</label>
          <select
            id="effort-select"
            class="model-select"
            :value="configuringInfo.effort ?? ''"
            @change="p.setEffort(configuring, ($event.target as HTMLSelectElement).value)"
          >
            <option value="">Model default</option>
            <option v-for="level in configuringInfo.effort_levels" :key="level" :value="level">{{ EFFORT_LABELS[level] ?? level }}</option>
          </select>
          <span class="settings-hint">
            Higher levels think longer and {{ configuringInfo.agent ? 'reach the limits of your plan sooner' : 'cost more' }}.
          </span>
        </div>
        <div v-if="configuringInfo.has_key && !configuringInfo.agent" class="inline-row">
          <button class="btn-secondary btn-sm" :disabled="refreshingModels" @click="refreshModels(configuring)">
            <span class="material-icons btn-icon" :class="{ spinning: refreshingModels }">refresh</span>
            {{ refreshingModels ? 'Loading…' : 'Load available models' }}
          </button>
          <span class="settings-hint">Adds every model your key can use to the model list.</span>
        </div>
        <div v-if="refreshError && !configuringInfo.agent" class="error-banner"><span class="material-icons error-icon">warning</span>{{ refreshError }}</div>
      </div>

      <!-- Ollama / LM Studio -->
      <div v-else-if="configuring === 'local'" class="provider-pane">
        <p class="modal-description">
          Connect to an OpenAI-compatible server such as <strong>Ollama</strong>
          (<code>http://localhost:11434/v1</code>) or <strong>LM Studio</strong> (<code>http://localhost:1234/v1</code>).
        </p>
        <div class="inline-row">
          <input v-model="localUrlInput" type="text" class="api-key-input" placeholder="http://localhost:11434/v1" @keydown.enter="saveLocalUrl" />
          <button class="btn-primary btn-sm" :disabled="!localUrlInput.trim()" @click="saveLocalUrl">Save</button>
          <button class="btn-secondary btn-sm" :disabled="detectingLocal" @click="detectLocal">
            {{ detectingLocal ? 'Detecting…' : 'Detect models' }}
          </button>
        </div>
        <p v-if="localUrlMessage" class="settings-hint">{{ localUrlMessage }}</p>
        <div v-if="p.detectedLocalModels.value.length" class="local-models-list">
          <span v-for="m in p.detectedLocalModels.value" :key="m.id" class="local-model-chip">{{ m.name }}</span>
        </div>
      </div>

      <!-- Built-in local models (llama.cpp) -->
      <div v-else-if="configuring === 'gemma4'" class="provider-pane">
        <p class="modal-description">
          Run Gemma models entirely on this computer with the llama.cpp inference engine.
          Nothing leaves your machine once the engine and a model are downloaded.
        </p>

        <!-- Engine -->
        <div class="card">
          <div class="card-header">
            <span class="material-icons">memory</span>
            <strong>Inference engine</strong>
            <span v-if="engine?.installed" class="pill pill-ok">
              {{ engine.active?.build || 'custom' }} · {{ engine.active?.backend || engine.active?.source }}
            </span>
            <span v-else class="pill pill-missing">not installed</span>
          </div>
          <p v-if="engine" class="settings-hint">
            <template v-if="engine.gpu.nvidia">GPU: {{ engine.gpu.nvidia_name || 'NVIDIA' }} (driver supports CUDA {{ engine.gpu.cuda_driver_version }}). </template>
            <template v-else-if="engine.gpu.vulkan">A Vulkan-capable GPU driver was found. </template>
            <template v-else>No GPU acceleration detected; models will run on the CPU. </template>
            Recommended: <strong>{{ engine.recommended_backend || '—' }}</strong>.
          </p>
          <div class="inline-row">
            <label class="modal-label inline-label" for="backend-select">Acceleration</label>
            <select id="backend-select" v-model="backendChoice" class="model-select" :disabled="installing" @change="onBackendChange">
              <option value="auto">Automatic</option>
              <option value="cuda">NVIDIA CUDA</option>
              <option value="vulkan">Vulkan (any GPU)</option>
              <option value="cpu">CPU only</option>
              <option value="metal">Metal (macOS)</option>
            </select>
            <button class="btn-primary btn-sm" :disabled="installing" @click="installEngine">
              {{ engine?.installed ? (engine.update_available ? 'Update engine' : 'Reinstall') : 'Install engine' }}
            </button>
          </div>
          <p v-if="engine?.plan_error" class="settings-hint warn-text">{{ engine.plan_error }}</p>
          <p v-else-if="engine && !installing" class="settings-hint">
            Downloads {{ engine.planned_assets.join(' + ') }} from the llama.cpp releases on GitHub.
          </p>
          <div v-if="installing && p.engineProgress.value" class="progress-block">
            <div class="progress-info">
              <span>{{ p.engineProgress.value.status === 'extracting' ? 'Extracting…' : `Downloading ${p.engineProgress.value.asset}` }}</span>
              <span>{{ p.engineProgress.value.percent.toFixed(0) }}%</span>
            </div>
            <div class="progress-bar-bg"><div class="progress-bar-fill" :style="{ width: p.engineProgress.value.percent + '%' }"></div></div>
            <div class="progress-details">
              <span>{{ formatBytes(p.engineProgress.value.downloaded_bytes) }} / {{ formatBytes(p.engineProgress.value.total_bytes) }}</span>
              <span v-if="p.engineProgress.value.speed_bytes_per_sec > 0">{{ formatBytes(p.engineProgress.value.speed_bytes_per_sec) }}/s</span>
              <button class="btn-secondary btn-sm" @click="p.cancelEngineInstall()">Cancel</button>
            </div>
          </div>
          <div v-else-if="p.engineProgress.value?.status === 'error'" class="error-banner">
            <span class="material-icons error-icon">warning</span>Engine install failed: {{ p.engineProgress.value.error }}
          </div>
          <div v-if="engineMessage" class="error-banner"><span class="material-icons error-icon">warning</span>{{ engineMessage }}</div>
        </div>

        <!-- Server -->
        <div :class="['gemma-server-status', { 'server-running': p.gemmaServerStatus.value.running, 'server-starting': serverStarting }]">
          <span v-if="serverStarting" class="material-icons status-icon spinning">sync</span>
          <span v-else class="material-icons status-icon">{{ p.gemmaServerStatus.value.running ? 'check_circle' : 'radio_button_unchecked' }}</span>
          <span v-if="serverStarting">Loading {{ p.modelName('gemma4', p.gemmaServerStatus.value.starting_model_id || '') }}…</span>
          <span v-else-if="p.gemmaServerStatus.value.running">
            Running <strong>{{ p.modelName('gemma4', p.gemmaServerStatus.value.model_id || '') }}</strong>
            <template v-if="p.gemmaServerStatus.value.n_ctx"> · {{ (p.gemmaServerStatus.value.n_ctx / 1024).toFixed(0) }}K context</template>
          </span>
          <span v-else>Server not running — it starts automatically when you chat.</span>
          <button v-if="p.gemmaServerStatus.value.running || serverStarting" class="btn-secondary btn-sm gemma-stop-btn" @click="p.stopGemmaServer()">Stop</button>
        </div>
        <div v-if="p.gemmaServerStatus.value.stray" class="warning-banner banner">
          <span class="material-icons">report</span>
          <span>
            Another program{{ p.gemmaServerStatus.value.stray.name ? ` (${p.gemmaServerStatus.value.stray.name})` : '' }}
            is using the model server port — possibly a server left running by an older KiAssist version.
          </span>
          <button class="btn-secondary btn-sm" @click="stopStray">Stop it</button>
        </div>
        <div v-if="p.gemmaError.value" class="error-banner"><span class="material-icons error-icon">warning</span><span class="pre-wrap">{{ p.gemmaError.value }}</span></div>

        <!-- Settings -->
        <div class="inline-row">
          <label class="modal-label inline-label" for="ctx-select">Context size</label>
          <select id="ctx-select" v-model="ctxChoice" class="model-select" @change="onCtxChange">
            <option v-for="o in CTX_OPTIONS" :key="o.value" :value="o.value">{{ o.label }}</option>
          </select>
          <span class="settings-hint">Applies the next time a model starts. Larger needs more memory.</span>
        </div>
        <label class="checkbox-row">
          <input type="checkbox" :checked="p.localSettings.value?.tools_enabled ?? true" @change="onToolsToggle" />
          Let local models use KiCad tools (the tool list needs about 13K tokens of context)
        </label>

        <!-- Download progress -->
        <div v-if="p.gemmaDownloadProgress.value?.status === 'downloading'" class="progress-block">
          <div class="progress-info">
            <span>Downloading <strong>{{ p.gemmaDownloadProgress.value.filename }}</strong></span>
            <span>{{ p.gemmaDownloadProgress.value.percent.toFixed(1) }}%</span>
          </div>
          <div class="progress-bar-bg"><div class="progress-bar-fill" :style="{ width: p.gemmaDownloadProgress.value.percent + '%' }"></div></div>
          <div class="progress-details">
            <span>{{ formatBytes(p.gemmaDownloadProgress.value.downloaded_bytes) }} / {{ formatBytes(p.gemmaDownloadProgress.value.total_bytes) }}</span>
            <span v-if="p.gemmaDownloadProgress.value.speed_bytes_per_sec > 0">{{ formatBytes(p.gemmaDownloadProgress.value.speed_bytes_per_sec) }}/s</span>
            <span v-if="p.gemmaDownloadProgress.value.eta_seconds > 0">ETA {{ formatEta(p.gemmaDownloadProgress.value.eta_seconds) }}</span>
            <button class="btn-secondary btn-sm" @click="p.cancelGemmaDownload()">Cancel</button>
          </div>
        </div>
        <div v-else-if="p.gemmaDownloadProgress.value?.status === 'error'" class="error-banner">
          <span class="material-icons error-icon">warning</span>Download failed: {{ p.gemmaDownloadProgress.value.error }}
        </div>

        <!-- Models -->
        <div v-if="p.isLoadingGemmaModels.value && !p.gemmaModels.value.length" class="settings-hint">Loading models…</div>
        <div class="gemma-models-grid">
          <div
            v-for="model in p.gemmaModels.value"
            :key="model.id"
            :class="['gemma-model-card', { downloaded: model.downloaded, active: p.gemmaServerStatus.value.model_id === model.id }]"
          >
            <div class="gemma-model-header">
              <strong>{{ model.name }}</strong>
              <span class="gemma-size-badge">{{ model.size_label }}</span>
            </div>
            <p class="gemma-model-desc">{{ model.description }}</p>
            <div class="gemma-model-actions">
              <button
                v-if="!model.downloaded"
                class="btn-primary btn-sm"
                :disabled="p.gemmaDownloadProgress.value?.status === 'downloading'"
                @click="p.downloadGemmaModel(model.id)"
              >Download</button>
              <template v-else>
                <span v-if="p.gemmaServerStatus.value.model_id === model.id" class="gemma-active-label">
                  <span class="material-icons btn-icon">check</span>Loaded
                </span>
                <button
                  v-else
                  class="btn-primary btn-sm"
                  :disabled="serverStarting || !p.engineInstalled.value"
                  :title="p.engineInstalled.value ? 'Load this model now' : 'Install the inference engine first'"
                  @click="p.startGemmaServer(model.id)"
                >Load</button>
                <button
                  v-if="p.selectedProvider.value !== 'gemma4' || p.selectedModel.value !== model.id"
                  class="btn-secondary btn-sm"
                  @click="p.setProvider('gemma4', model.id)"
                >Use for chat</button>
                <button
                  class="btn-secondary btn-sm btn-danger"
                  :disabled="p.gemmaServerStatus.value.model_id === model.id"
                  title="Delete the downloaded file"
                  @click="p.deleteGemmaModel(model.id)"
                ><span class="material-icons btn-icon">delete</span></button>
              </template>
            </div>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.model-settings { padding: 1rem; display: flex; flex-direction: column; gap: 0.25rem; }
.settings-section { margin-bottom: 1rem; padding-bottom: 1rem; border-bottom: 1px solid var(--border-color); }
.settings-section:last-of-type { border-bottom: none; margin-bottom: 0; padding-bottom: 0; }
.settings-section-title { font-size: 0.875rem; font-weight: 600; color: var(--text-primary); margin: 0 0 0.75rem; }
.settings-model-row { margin-bottom: 0.75rem; }
.settings-hint { font-size: 0.75rem; color: var(--text-secondary); margin: 0 0 0.5rem; }
.warn-text { color: #f9a825; }
.settings-model-selects { display: flex; gap: 0.5rem; }
.settings-model-selects .model-select { flex: 1; min-width: 0; }
.modal-label { display: block; font-size: 0.8125rem; color: var(--text-secondary); font-weight: 500; margin-bottom: 0.375rem; }
.inline-label { margin: 0; white-space: nowrap; }
.model-select {
  padding: 0.375rem 0.625rem; background-color: var(--bg-input); color: var(--text-primary);
  border: 1px solid var(--border-color); border-radius: var(--radius-sm); font-size: 0.8125rem; cursor: pointer;
}
.model-select:focus { outline: none; border-color: var(--accent-color); box-shadow: 0 0 0 2px rgba(88, 101, 242, 0.2); }
.model-status-warning {
  display: flex; align-items: center; gap: 0.375rem; margin-top: 0.375rem; padding: 0.375rem 0.625rem;
  border-radius: var(--radius-sm); background-color: rgba(251, 188, 4, 0.08); border: 1px solid rgba(251, 188, 4, 0.25);
  font-size: 0.75rem; color: #f9a825;
}
.model-status-warning .material-icons { font-size: 0.9375rem; flex-shrink: 0; }
.btn-link { background: none; border: none; color: var(--accent-color); font-size: 0.75rem; font-weight: 600; cursor: pointer; padding: 0; text-decoration: underline; margin-left: auto; }
.notice { display: flex; gap: 0.5rem; align-items: flex-start; padding: 0.5rem 0.75rem; border-radius: var(--radius-sm); font-size: 0.8125rem; margin-bottom: 0.75rem; }
.notice .material-icons { font-size: 1rem; }
.notice-error { background: rgba(220, 38, 38, 0.08); border: 1px solid rgba(220, 38, 38, 0.25); color: #ef4444; }
.notice-warning { background: rgba(251, 188, 4, 0.08); border: 1px solid rgba(251, 188, 4, 0.3); color: #f9a825; }
.notice-info { background: rgba(88, 101, 242, 0.08); border: 1px solid rgba(88, 101, 242, 0.25); color: var(--accent-color); }
.provider-tabs { display: flex; gap: 0.5rem; flex-wrap: wrap; margin-bottom: 0.75rem; }
.provider-tab {
  padding: 0.375rem 0.75rem; background: transparent; border: 1px solid var(--border-color); border-radius: var(--radius-sm);
  font-size: 0.8125rem; cursor: pointer; color: var(--text-secondary); display: flex; align-items: center; gap: 0.25rem;
}
.provider-tab.active { border-color: var(--accent-color); color: var(--accent-color); background-color: rgba(88, 101, 242, 0.08); }
.provider-tab:hover:not(.active) { border-color: var(--text-secondary); color: var(--text-primary); }
.key-indicator { font-size: 0.6875rem; font-weight: 700; line-height: 1; }
.key-ok { color: #22c55e; }
.key-missing { color: #ef4444; }
.provider-pane { display: flex; flex-direction: column; gap: 0.5rem; }
.modal-description { color: var(--text-secondary); line-height: 1.5; font-size: 0.8125rem; margin: 0; }
.modal-description a { color: var(--accent-color); text-decoration: none; font-weight: 500; }
.inline-row { display: flex; align-items: center; gap: 0.5rem; flex-wrap: wrap; }
.api-key-input {
  flex: 1; min-width: 180px; padding: 0.5rem 0.75rem; border: 1px solid var(--border-color); border-radius: var(--radius-md);
  font-family: inherit; font-size: 0.875rem; background-color: var(--bg-input); color: var(--text-primary);
}
.api-key-input:focus { outline: none; border-color: var(--accent-color); }
.error-banner {
  display: flex; align-items: flex-start; gap: 0.5rem; padding: 0.5rem 0.75rem; background-color: rgba(220, 38, 38, 0.08);
  border: 1px solid rgba(220, 38, 38, 0.2); border-radius: var(--radius-md); color: #ef4444; font-size: 0.8125rem;
}
.error-icon { font-size: 1.1rem; flex-shrink: 0; }
.pre-wrap { white-space: pre-wrap; word-break: break-word; }
.banner { display: flex; align-items: center; gap: 0.5rem; padding: 0.5rem 0.75rem; border-radius: var(--radius-sm); font-size: 0.8125rem; }
.success-banner { background-color: rgba(52, 168, 83, 0.08); border: 1px solid #34a853; color: #34a853; }
.warning-banner { background-color: rgba(251, 188, 4, 0.08); border: 1px solid #fbbc04; color: #f9a825; }
.btn-primary {
  padding: 0.5rem 1rem; background: linear-gradient(135deg, var(--accent-color) 0%, var(--accent-hover) 100%); color: white;
  border: none; border-radius: var(--radius-md); font-size: 0.875rem; font-weight: 500; cursor: pointer;
}
.btn-primary:disabled { opacity: 0.5; cursor: not-allowed; }
.btn-secondary {
  padding: 0.5rem 1rem; background: transparent; color: var(--text-primary); border: 1px solid var(--border-color);
  border-radius: var(--radius-md); font-size: 0.875rem; font-weight: 500; cursor: pointer;
}
.btn-secondary:hover:not(:disabled) { background-color: var(--bg-tertiary); }
.btn-secondary:disabled { opacity: 0.5; cursor: not-allowed; }
.btn-sm { padding: 0.25rem 0.75rem !important; font-size: 0.75rem !important; }
.btn-danger { color: #ea4335; border-color: #ea4335; }
.btn-icon { font-size: 1rem; vertical-align: middle; }
.card { border: 1px solid var(--border-color); border-radius: var(--radius-md); padding: 0.75rem; background: var(--bg-secondary); display: flex; flex-direction: column; gap: 0.5rem; }
.card-header { display: flex; align-items: center; gap: 0.5rem; font-size: 0.875rem; }
.card-header .material-icons { font-size: 1.1rem; color: var(--accent-color); }
.pill { margin-left: auto; font-size: 0.6875rem; padding: 0.125rem 0.5rem; border-radius: 999px; }
.pill-ok { background: rgba(52, 168, 83, 0.12); color: #34a853; }
.pill-missing { background: rgba(220, 38, 38, 0.1); color: #ef4444; }
.checkbox-row { display: flex; align-items: center; gap: 0.5rem; font-size: 0.8125rem; color: var(--text-primary); }
.gemma-server-status {
  display: flex; align-items: center; gap: 0.5rem; padding: 0.5rem 0.75rem; border-radius: var(--radius-sm);
  background-color: var(--bg-tertiary); border: 1px solid var(--border-color); font-size: 0.8125rem;
}
.gemma-server-status.server-running { border-color: #34a853; background-color: rgba(52, 168, 83, 0.08); }
.gemma-server-status.server-starting { border-color: #fbbc04; background-color: rgba(251, 188, 4, 0.08); }
.status-icon { font-size: 1.125rem; color: var(--text-secondary); }
.server-running .status-icon { color: #34a853; }
.gemma-stop-btn { margin-left: auto; }
.progress-block { padding: 0.5rem 0.75rem; background-color: var(--bg-tertiary); border: 1px solid var(--border-color); border-radius: var(--radius-sm); }
.progress-info { display: flex; justify-content: space-between; font-size: 0.8125rem; margin-bottom: 0.375rem; }
.progress-bar-bg { width: 100%; height: 6px; background-color: var(--border-color); border-radius: 3px; overflow: hidden; }
.progress-bar-fill { height: 100%; background-color: var(--accent-color); border-radius: 3px; transition: width 0.3s ease; }
.progress-details { display: flex; gap: 0.75rem; font-size: 0.75rem; color: var(--text-secondary); margin-top: 0.375rem; align-items: center; }
.gemma-models-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 0.75rem; }
.gemma-model-card { padding: 0.75rem; border: 1px solid var(--border-color); border-radius: var(--radius-sm); background-color: var(--bg-secondary); }
.gemma-model-card.downloaded { border-color: var(--accent-color); }
.gemma-model-card.active { border-color: #34a853; background-color: rgba(52, 168, 83, 0.05); }
.gemma-model-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 0.375rem; font-size: 0.8125rem; gap: 0.5rem; }
.gemma-size-badge { font-size: 0.6875rem; padding: 0.125rem 0.375rem; border-radius: 9999px; background-color: var(--bg-tertiary); color: var(--text-secondary); white-space: nowrap; }
.gemma-model-desc { font-size: 0.75rem; color: var(--text-secondary); margin: 0 0 0.5rem; line-height: 1.35; }
.gemma-model-actions { display: flex; gap: 0.375rem; align-items: center; flex-wrap: wrap; }
.gemma-active-label { display: inline-flex; align-items: center; gap: 0.125rem; font-size: 0.75rem; color: #34a853; font-weight: 600; }
.local-models-list { display: flex; flex-wrap: wrap; gap: 0.375rem; }
.local-model-chip { padding: 0.25rem 0.5rem; background-color: var(--bg-tertiary); border: 1px solid var(--border-color); border-radius: var(--radius-sm); font-size: 0.75rem; font-family: 'SF Mono', 'Consolas', monospace; }
code { font-family: 'SF Mono', 'Consolas', monospace; font-size: 0.8125rem; background-color: var(--bg-tertiary); padding: 0.1em 0.3em; border-radius: 3px; }
.spinning { animation: spin 1.2s linear infinite; }
@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
</style>
