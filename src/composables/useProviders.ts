/**
 * Shared AI-provider state: provider/model selection, API keys, the local
 * Ollama server, and the built-in Gemma models + llama.cpp engine.
 *
 * Module-level (singleton) state so the chat header, the Settings dialog
 * and onboarding cards all see the same values.  The backend is the single
 * source of truth for selections; nothing here is cached in localStorage.
 */
import { computed, ref } from 'vue';
import type {
  GemmaDownloadProgress,
  GemmaModelInfo,
  GemmaServerStatus,
  LlamaEngineStatus,
  LlamaInstallProgress,
  LocalModelSettings,
  ProviderInfo,
  ProviderModel,
} from '../types/backend';
import { onEvent } from '../shared/backend';
import { getApi, normalizeError } from './useApi';

export interface ProviderNotice {
  kind: 'error' | 'warning' | 'info';
  text: string;
}

// ---------------------------------------------------------------- state
const providers = ref<ProviderInfo[]>([]);
const providersLoaded = ref(false);
const selectedProvider = ref('gemma4');
const selectedModel = ref('gemma4-e2b-q4_k_m');
const selectedSecondaryProvider = ref('gemma4');
const selectedSecondaryModel = ref('gemma4-e2b-q4_k_m');
const notice = ref<ProviderNotice | null>(null);
const switchingProvider = ref(false);

const detectedLocalModels = ref<ProviderModel[]>([]);

const gemmaModels = ref<GemmaModelInfo[]>([]);
const gemmaModelsLoaded = ref(false);
const isLoadingGemmaModels = ref(false);
const gemmaServerStatus = ref<GemmaServerStatus>({ running: false, url: null, model_id: null, port: 8741 });
const gemmaDownloadProgress = ref<GemmaDownloadProgress | null>(null);
const gemmaError = ref('');

const engineStatus = ref<LlamaEngineStatus | null>(null);
const engineProgress = ref<LlamaInstallProgress | null>(null);
const localSettings = ref<LocalModelSettings | null>(null);

let downloadTimer: ReturnType<typeof setTimeout> | null = null;
let serverTimer: ReturnType<typeof setTimeout> | null = null;
let engineTimer: ReturnType<typeof setTimeout> | null = null;

function setNotice(n: ProviderNotice | null, autoClearMs = 0) {
  notice.value = n;
  if (n && autoClearMs > 0) {
    const shown = n;
    setTimeout(() => { if (notice.value === shown) notice.value = null; }, autoClearMs);
  }
}

// ------------------------------------------------------------ computed
const currentProviderInfo = computed(() => providers.value.find(p => p.id === selectedProvider.value));
const secondaryProviderInfo = computed(() => providers.value.find(p => p.id === selectedSecondaryProvider.value));
const availableModels = computed<ProviderModel[]>(() => currentProviderInfo.value?.models ?? []);
const availableSecondaryModels = computed<ProviderModel[]>(() => secondaryProviderInfo.value?.models ?? []);
const gemmaHasDownloadedModel = computed(() => gemmaModels.value.some(m => m.downloaded));
const engineInstalled = computed(() =>
  engineStatus.value?.installed ?? providers.value.find(p => p.id === 'gemma4')?.engine_installed ?? false,
);

/** Backend readiness flag for the selected provider. */
const providerReady = computed(() => currentProviderInfo.value?.ready ?? false);
const providerNotReadyReason = computed(() =>
  currentProviderInfo.value?.not_ready_reason || `${currentProviderInfo.value?.name ?? selectedProvider.value} is not ready.`,
);
/** Nothing works yet, so the user has to choose.  A program that was only found is theirs to choose, too. */
const needsSetup = computed(() =>
  !providerReady.value && !currentProviderInfo.value?.agent?.checking && !providers.value.some(p => p.ready && !p.agent),
);
/** Claude Code or Codex, when they could be used at once. */
const readyAgents = computed(() => providers.value.filter(p => p.agent && p.ready));

function modelName(providerId: string, modelId: string): string {
  const info = providers.value.find(p => p.id === providerId);
  return info?.models.find(m => m.id === modelId)?.name ?? modelId;
}

// ---------------------------------------------------------- providers
async function loadProviders(): Promise<void> {
  const api = getApi();
  if (!api) return;
  try {
    const result = await api.get_providers();
    if (!result.success || !result.providers) return;
    providers.value = result.providers;
    if (result.current_provider) selectedProvider.value = result.current_provider;
    if (result.current_model) selectedModel.value = result.current_model;
    if (result.secondary_provider) selectedSecondaryProvider.value = result.secondary_provider;
    if (result.secondary_model) selectedSecondaryModel.value = result.secondary_model;
    const gemma = result.providers.find(p => p.id === 'gemma4');
    if (gemma?.server_status) gemmaServerStatus.value = gemma.server_status;
    providersLoaded.value = true;
    void loadClaudeModelsOnce();
    if (gemmaServerStatus.value.state === 'starting') pollServerStatus();
  } catch (e) {
    console.error('[providers] get_providers failed:', e);
  }
}

onEvent((event) => {
  if (event.type === 'providers') void loadProviders();
});

let claudeModelsLoaded = false;

/** Replace the built-in Claude model list with the one the key can use. */
async function loadClaudeModelsOnce(): Promise<void> {
  if (claudeModelsLoaded || !providers.value.find(p => p.id === 'claude')?.has_key) return;
  claudeModelsLoaded = true;
  // Without a connection the built-in list stays; the setup page can retry.
  const error = await refreshProviderModels('claude');
  if (error) console.warn('[providers] could not list Claude models:', error);
}

function applyResultNotice(result: { success: boolean; error?: string; warning?: string }) {
  if (!result.success) setNotice({ kind: 'error', text: result.error || 'Could not switch model.' });
  else if (result.warning) setNotice({ kind: 'warning', text: result.warning }, 8000);
  else setNotice(null);
}

/** Select the primary provider (and optionally model). */
async function setProvider(provider: string, model?: string): Promise<void> {
  const api = getApi();
  if (!api) return;
  const info = providers.value.find(p => p.id === provider);
  let target = model;
  if (!target) {
    // For local Gemma prefer a model that is actually downloaded.
    const downloaded = provider === 'gemma4' ? info?.models.find(m => m.downloaded) : undefined;
    target = downloaded?.id ?? info?.default_model ?? '';
  }
  switchingProvider.value = true;
  try {
    const result = await api.set_provider(provider, target);
    applyResultNotice(result);
    await loadProviders();
    if (provider === 'gemma4' && (result as { loading?: boolean }).loading) pollServerStatus();
  } catch (e) {
    setNotice({ kind: 'error', text: normalizeError(e) });
  } finally {
    switchingProvider.value = false;
  }
}

async function setSecondary(provider: string, model?: string): Promise<void> {
  const api = getApi();
  if (!api) return;
  const info = providers.value.find(p => p.id === provider);
  const target = model || info?.models.find(m => m.downloaded)?.id || info?.default_model || '';
  try {
    const result = await api.set_secondary_model(provider, target);
    applyResultNotice(result);
    await loadProviders();
  } catch (e) {
    setNotice({ kind: 'error', text: normalizeError(e) });
  }
}

async function saveApiKey(provider: string, key: string): Promise<{ ok: boolean; error?: string; warning?: string }> {
  const api = getApi();
  if (!api) return { ok: false, error: 'Application backend not available. Please restart the application.' };
  try {
    const result = await api.set_api_key(key, provider);
    if (!result.success) return { ok: false, error: result.error || 'Could not save the key.' };
    await loadProviders();
    return { ok: true, warning: result.warning };
  } catch (e) {
    return { ok: false, error: normalizeError(e) };
  }
}

async function refreshProviderModels(provider: string): Promise<string | null> {
  const api = getApi();
  if (!api) return 'Backend not available';
  try {
    const result = await api.fetch_provider_models(provider);
    if (!result.success) return result.error || 'Could not list models.';
    if (provider === 'local') detectedLocalModels.value = result.models ?? [];
    await loadProviders();
    return null;
  } catch (e) {
    return normalizeError(e);
  }
}

/** Set how hard a provider's models work; an empty level is their own default. */
async function setEffort(provider: string, effort: string): Promise<void> {
  const api = getApi();
  if (!api) return;
  try {
    applyResultNotice(await api.set_effort(provider, effort || null));
    await loadProviders();
  } catch (e) {
    setNotice({ kind: 'error', text: normalizeError(e) });
  }
}

async function saveLocalBaseUrl(url: string): Promise<string | null> {
  const api = getApi();
  if (!api) return 'Backend not available';
  const result = await api.set_local_base_url(url);
  if (!result.success) return result.error || 'Failed to save server URL.';
  await loadProviders();
  return result.warning || null;
}

// --------------------------------------------------------------- gemma
async function loadGemmaModels(): Promise<void> {
  const api = getApi();
  if (!api) return;
  isLoadingGemmaModels.value = true;
  try {
    const result = await api.get_gemma_models();
    if (result.success) {
      gemmaModels.value = result.models ?? [];
      gemmaServerStatus.value = result.server_status;
      gemmaError.value = '';
    } else {
      gemmaError.value = result.error || 'Failed to load Gemma models.';
    }
  } catch (e) {
    gemmaError.value = `Failed to load Gemma models: ${normalizeError(e)}`;
  } finally {
    isLoadingGemmaModels.value = false;
    gemmaModelsLoaded.value = true;
  }
}

function pollDownload() {
  if (downloadTimer) clearTimeout(downloadTimer);
  downloadTimer = setTimeout(async () => {
    downloadTimer = null;
    const api = getApi();
    if (!api) return;
    try {
      const progress = await api.get_gemma_download_progress();
      gemmaDownloadProgress.value = progress;
      if (progress.status === 'downloading') {
        pollDownload();
      } else if (progress.status === 'completed') {
        await loadGemmaModels();
        await loadProviders();
      }
    } catch {
      /* stop polling on bridge errors */
    }
  }, 500);
}

async function downloadGemmaModel(modelId: string): Promise<void> {
  const api = getApi();
  if (!api) return;
  gemmaError.value = '';
  const result = await api.download_gemma_model(modelId);
  if (!result.success) {
    gemmaError.value = result.error || 'Download failed.';
    return;
  }
  pollDownload();
}

async function cancelGemmaDownload(): Promise<void> {
  await getApi()?.cancel_gemma_download();
}

async function deleteGemmaModel(modelId: string): Promise<void> {
  const api = getApi();
  if (!api) return;
  gemmaError.value = '';
  const result = await api.delete_gemma_model(modelId);
  if (!result.success) gemmaError.value = result.error || 'Failed to delete model.';
  await loadGemmaModels();
  await loadProviders();
}

/** Poll the server status while a model is loading. */
function pollServerStatus() {
  if (serverTimer) return;
  const tick = async () => {
    const api = getApi();
    if (!api) { serverTimer = null; return; }
    try {
      const status = await api.get_gemma_server_status();
      gemmaServerStatus.value = status;
      if (status.state === 'starting') {
        serverTimer = setTimeout(tick, 1000);
        return;
      }
      serverTimer = null;
      if (!status.running && status.last_error) gemmaError.value = status.last_error;
      await loadProviders();
    } catch {
      serverTimer = null;
    }
  };
  serverTimer = setTimeout(tick, 500);
}

async function startGemmaServer(modelId: string): Promise<void> {
  const api = getApi();
  if (!api) return;
  gemmaError.value = '';
  const result = await api.start_gemma_server(modelId);
  if (!result.success) {
    gemmaError.value = result.error || 'Failed to start the server.';
    return;
  }
  gemmaServerStatus.value = { ...gemmaServerStatus.value, state: 'starting', starting_model_id: modelId };
  pollServerStatus();
}

async function stopGemmaServer(): Promise<void> {
  const api = getApi();
  if (!api) return;
  const result = await api.stop_gemma_server();
  if (!result.success) gemmaError.value = result.error || 'Failed to stop the server.';
  gemmaServerStatus.value = await api.get_gemma_server_status();
  await loadProviders();
}

async function stopStrayServer(): Promise<void> {
  const api = getApi();
  if (!api) return;
  const result = await api.stop_stray_server();
  if (!result.success) gemmaError.value = result.error || 'Could not stop the process.';
  gemmaServerStatus.value = await api.get_gemma_server_status();
}

// -------------------------------------------------------------- engine
async function loadEngineStatus(): Promise<void> {
  const api = getApi();
  if (!api) return;
  try {
    const status = await api.get_llama_engine_status();
    if (status.success) {
      engineStatus.value = status;
      engineProgress.value = status.install;
      if (['downloading', 'extracting'].includes(status.install.status)) pollEngineInstall();
    }
  } catch (e) {
    console.error('[providers] engine status failed:', e);
  }
}

function pollEngineInstall() {
  if (engineTimer) return;
  const tick = async () => {
    const api = getApi();
    if (!api) { engineTimer = null; return; }
    try {
      const progress = await api.get_llama_engine_install_progress();
      engineProgress.value = progress;
      if (['downloading', 'extracting'].includes(progress.status)) {
        engineTimer = setTimeout(tick, 500);
        return;
      }
      engineTimer = null;
      await loadEngineStatus();
      await loadProviders();
    } catch {
      engineTimer = null;
    }
  };
  engineTimer = setTimeout(tick, 300);
}

async function installEngine(backend?: string): Promise<string | null> {
  const api = getApi();
  if (!api) return 'Backend not available';
  const result = await api.install_llama_engine(backend ?? null);
  if (!result.success) return result.error || 'Install failed to start.';
  pollEngineInstall();
  return null;
}

async function cancelEngineInstall(): Promise<void> {
  await getApi()?.cancel_llama_engine_install();
}

async function loadLocalSettings(): Promise<void> {
  const api = getApi();
  if (!api) return;
  const result = await api.get_local_model_settings();
  if (result.success) localSettings.value = result;
}

async function saveLocalSettings(update: { backend?: string; nCtx?: number | null; toolsEnabled?: boolean }): Promise<void> {
  const api = getApi();
  if (!api) return;
  const result = await api.set_local_model_settings(
    update.backend ?? null,
    update.nCtx === undefined ? null : update.nCtx,
    update.toolsEnabled ?? null,
  );
  if (result.success) localSettings.value = result;
}

/** Ask the app to open Settings on the Models tab (optionally a provider). */
export function openModelSettings(provider?: string) {
  window.dispatchEvent(new CustomEvent('kiassist-open-settings', { detail: { tab: 'models', provider } }));
}

export function useProviders() {
  return {
    // state
    providers, providersLoaded, selectedProvider, selectedModel,
    selectedSecondaryProvider, selectedSecondaryModel, notice, switchingProvider,
    detectedLocalModels,
    gemmaModels, gemmaModelsLoaded, isLoadingGemmaModels, gemmaServerStatus, gemmaDownloadProgress, gemmaError,
    engineStatus, engineProgress, localSettings,
    // computed
    currentProviderInfo, secondaryProviderInfo, availableModels, availableSecondaryModels,
    gemmaHasDownloadedModel, engineInstalled, providerReady, providerNotReadyReason, needsSetup, readyAgents,
    // actions
    modelName, setNotice, loadProviders, setProvider, setSecondary, saveApiKey, refreshProviderModels,
    saveLocalBaseUrl, setEffort,
    loadGemmaModels, downloadGemmaModel, cancelGemmaDownload, deleteGemmaModel,
    startGemmaServer, stopGemmaServer, stopStrayServer, pollServerStatus,
    loadEngineStatus, installEngine, cancelEngineInstall, loadLocalSettings, saveLocalSettings,
  };
}
