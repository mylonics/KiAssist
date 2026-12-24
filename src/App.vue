<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount, watch } from 'vue';
import ChatBox from './components/ChatBox.vue';
import KiCadInstanceSelector from './components/KiCadInstanceSelector.vue';
import ApiActivityPanel from './components/ApiActivityPanel.vue';
import LlmActivityPanel from './components/LlmActivityPanel.vue';
import ProjectContextPanel from './components/ProjectContextPanel.vue';
import SymbolImporter from './components/SymbolImporter.vue';
import VariantImporter from './components/VariantImporter.vue';
import PartSearch from './components/PartSearch.vue';
import LibraryScanner from './components/LibraryScanner.vue';
import LibraryScanResults from './components/LibraryScanResults.vue';
import DesignView from './components/DesignView.vue';
import AppSettingsDialog from './components/AppSettings.vue';
import ImporterDetails from './components/ImporterDetails.vue';
import ImportConflictDialog from './components/ImportConflictDialog.vue';
import { useAppSettings } from './composables/useAppSettings';
import { useDesign } from './composables/useDesign';
import { useLibraryScanner } from './composables/useLibraryScanner';
import { usePartSearch } from './composables/usePartSearch';
import { waitForApi } from './composables/useApi';
import { combineParts, isSamePart } from './importer/combineParts';
import type { ImportedComponent } from './types/importer';

const activityPanel = ref<InstanceType<typeof ApiActivityPanel> | null>(null);
const llmActivityPanel = ref<InstanceType<typeof LlmActivityPanel> | null>(null);
const chatBox = ref<InstanceType<typeof ChatBox> | null>(null);
const symbolImporter = ref<InstanceType<typeof SymbolImporter> | null>(null);
const rightPanelCollapsed = ref(true);
const rightPanelTab = ref<'context' | 'llm' | 'api'>('context');
const showSettings = ref(false);
const settingsTab = ref<'models' | 'kicad' | 'fields' | 'libraries' | 'variants'>('models');
const settingsProvider = ref<string | undefined>(undefined);
const { hasResults: scannerHasResults } = useLibraryScanner();
const { isOpen: designIsOpen, open: openDesign } = useDesign();
const { isOpen: partSearchIsOpen, open: openPartSearch } = usePartSearch();
/** The search is behind the part that was picked from it, and comes back when that is closed. */
const partSearchWaits = ref(false);
// The view that was asked for last is shown.
watch(scannerHasResults, (has) => { if (has) designIsOpen.value = partSearchIsOpen.value = false; });

function findPart() {
  designIsOpen.value = partSearchWaits.value = false;
  openPartSearch();
}

function showImporter() {
  designIsOpen.value = false;
  partSearchWaits.value ||= partSearchIsOpen.value;
  partSearchIsOpen.value = false;
}

// Load settings from backend on startup
const { loadFieldDefaultsFromBackend, loadLibraryDefaultsFromBackend } = useAppSettings();

// P1.11: when a chat bubble's "🪵 log" link is clicked, focus the LLM
// panel and scroll to the entry.  The chat bubble dispatches a window
// CustomEvent — App.vue is the natural listener since it owns the
// right-panel tab state.
function handleOpenLlmLog(event: Event) {
  const detail = (event as CustomEvent<{ logId?: string }>).detail;
  if (!detail?.logId) return;
  rightPanelCollapsed.value = false;
  rightPanelTab.value = 'llm';
  // Defer so the panel is visible before we try to scroll it.
  setTimeout(() => {
    llmActivityPanel.value?.scrollToEntry?.(detail.logId!);
  }, 0);
}

function openSettings(tab: typeof settingsTab.value = 'models', provider?: string) {
  settingsTab.value = tab;
  settingsProvider.value = provider;
  showSettings.value = true;
}

// Components (chat header, error cards, onboarding) ask for Settings via a
// window event so they don't need a reference to App.
function handleOpenSettings(event: Event) {
  const detail = (event as CustomEvent<{ tab?: typeof settingsTab.value; provider?: string }>).detail ?? {};
  openSettings(detail.tab ?? 'models', detail.provider);
}

onMounted(async () => {
  window.addEventListener('kiassist-open-llm-log', handleOpenLlmLog);
  window.addEventListener('kiassist-open-settings', handleOpenSettings);
  if (await waitForApi(10_000)) {
    await loadFieldDefaultsFromBackend();
    await loadLibraryDefaultsFromBackend();
  }
});

onBeforeUnmount(() => {
  window.removeEventListener('kiassist-open-llm-log', handleOpenLlmLog);
  window.removeEventListener('kiassist-open-settings', handleOpenSettings);
});

// Importer details overlay state
const importedComponent = ref<ImportedComponent | null>(null);
const importWarnings = ref<string[]>([]);

// Changes with every newly opened part, so nothing of the previous one is
// left in the details view.
const importedPartKey = ref(0);
/** A different part, imported while one is open, waiting for the user's choice. */
const pendingImport = ref<{ component: ImportedComponent; warnings: string[] } | null>(null);

function openPart(component: ImportedComponent, warnings: string[]) {
  importedPartKey.value += 1;
  showImporter();
  importedComponent.value = component;
  importWarnings.value = warnings;
}

function addToOpenPart(component: ImportedComponent, warnings: string[]) {
  showImporter();
  importedComponent.value = combineParts(importedComponent.value!, component);
  importWarnings.value = warnings;
}

function handleComponentImported(component: ImportedComponent, warnings: string[]) {
  if (!importedComponent.value) openPart(component, warnings);
  else if (isSamePart(importedComponent.value, component)) addToOpenPart(component, warnings);
  else pendingImport.value = { component, warnings };
}

function resolvePendingImport(choice: 'replace' | 'combine' | 'cancel') {
  const pending = pendingImport.value;
  pendingImport.value = null;
  if (!pending) return;
  if (choice === 'replace') openPart(pending.component, pending.warnings);
  else if (choice === 'combine') addToOpenPart(pending.component, pending.warnings);
}

function handleImporterClose() {
  importedComponent.value = null;
  importWarnings.value = [];
  symbolImporter.value?.resetImporter();
  if (partSearchWaits.value) partSearchIsOpen.value = true;
  partSearchWaits.value = false;
}

function handleContextQuestionsReady(questions: Array<{ question: string; suggestions: string[] }>) {
  // The questions are answered in the chat, so make sure it's visible.
  if (importedComponent.value) handleImporterClose();
  designIsOpen.value = partSearchIsOpen.value = false;
  chatBox.value?.startContextQA(questions);
}

/** Something in the design view or the part search is for the assistant to solve. */
function askAssistant(text: string) {
  designIsOpen.value = partSearchIsOpen.value = false;
  void chatBox.value?.ask(text);
}
</script>

<template>
  <div class="app-container">
    <aside class="left-panel">
      <div class="left-panel-content">
        <KiCadInstanceSelector
          @context-questions-ready="handleContextQuestionsReady"
        />
        <button class="settings-btn" @click="openDesign()" title="Check the design, its supplies, parts list, order files and versions">
          <span class="material-icons settings-btn-icon">fact_check</span>
          <span class="settings-btn-text">Check and order</span>
        </button>
        <button class="settings-btn" @click="findPart" title="Find a part by what it has to do, with stock and price">
          <span class="material-icons settings-btn-icon">manage_search</span>
          <span class="settings-btn-text">Find a part</span>
        </button>
        <div class="left-panel-divider"></div>
        <SymbolImporter
          ref="symbolImporter"
          @component-imported="handleComponentImported"
        />
        <div class="left-panel-divider"></div>
        <VariantImporter
          @component-imported="handleComponentImported"
        />
        <div class="left-panel-divider"></div>
        <LibraryScanner />
        <div class="left-panel-divider"></div>
        <button class="settings-btn" @click="openSettings('models')">
          <span class="material-icons settings-btn-icon">settings</span>
          <span class="settings-btn-text">Settings</span>
        </button>
      </div>
    </aside>
    <main class="chat-panel">
      <DesignView v-if="designIsOpen" @ask="askAssistant" />
      <PartSearch v-else-if="partSearchIsOpen" @ask="askAssistant" @component-imported="handleComponentImported" />
      <ImporterDetails
        v-else-if="importedComponent"
        :key="importedPartKey"
        :component="importedComponent"
        :warnings="importWarnings"
        @close="handleImporterClose"
      />
      <LibraryScanResults v-else-if="scannerHasResults" />
      <!-- Kept mounted (v-show) so an in-progress reply keeps streaming and
           the conversation survives while the importer or scan results
           are shown. -->
      <ChatBox
        v-show="!importedComponent && !scannerHasResults && !designIsOpen && !partSearchIsOpen"
        ref="chatBox"
        :activityPanel="activityPanel"
      />
    </main>
    <button
      class="panel-toggle-btn"
      @click="rightPanelCollapsed = !rightPanelCollapsed"
      :title="rightPanelCollapsed ? 'Show Debug Panel' : 'Hide Debug Panel'"
    >
      <span class="material-icons">{{ rightPanelCollapsed ? 'chevron_left' : 'chevron_right' }}</span>
    </button>
    <aside v-show="!rightPanelCollapsed" class="right-panel">
      <div class="right-panel-tabs">
        <button
          :class="['tab-btn', { active: rightPanelTab === 'context' }]"
          @click="rightPanelTab = 'context'"
          title="Project context (schematic hierarchy, BOM, netlist)"
        >
          <span class="material-icons tab-icon">account_tree</span>
          Context
        </button>
        <button
          :class="['tab-btn', { active: rightPanelTab === 'llm' }]"
          @click="rightPanelTab = 'llm'"
          title="LLM interactions (backend ↔ AI)"
        >
          <span class="material-icons tab-icon">psychology</span>
          LLM
        </button>
        <button
          :class="['tab-btn', { active: rightPanelTab === 'api' }]"
          @click="rightPanelTab = 'api'"
          title="API calls (frontend ↔ backend)"
        >
          <span class="material-icons tab-icon">swap_horiz</span>
          API
        </button>
      </div>
      <div class="right-panel-content">
        <ProjectContextPanel v-show="rightPanelTab === 'context'" />
        <LlmActivityPanel
          v-show="rightPanelTab === 'llm'"
          ref="llmActivityPanel"
          :active="!rightPanelCollapsed && rightPanelTab === 'llm'"
        />
        <ApiActivityPanel v-show="rightPanelTab === 'api'" ref="activityPanel" />
      </div>
    </aside>

    <ImportConflictDialog
      v-if="pendingImport && importedComponent"
      :open="importedComponent"
      :added="pendingImport.component"
      @replace="resolvePendingImport('replace')"
      @combine="resolvePendingImport('combine')"
      @cancel="resolvePendingImport('cancel')"
    />

    <!-- Settings dialog -->
    <AppSettingsDialog
      v-if="showSettings"
      :initial-tab="settingsTab"
      :initial-provider="settingsProvider"
      @close="showSettings = false"
    />
  </div>
</template>

<style>
/* Default color variables (light mode) */
:root {
  --bg-primary: #ffffff;
  --bg-secondary: #f8f9fa;
  --bg-tertiary: #f0f2f5;
  --bg-input: #ffffff;
  --text-primary: #1a1a2e;
  --text-secondary: #5a5a72;
  --border-color: #e1e4e8;
  --accent-color: #5865f2;
  --accent-hover: #4752c4;
  --shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.05);
  --shadow-md: 0 2px 8px rgba(0, 0, 0, 0.08);
  --radius-sm: 4px;
  --radius-md: 6px;
  --radius-lg: 8px;
}

/* Dark mode support */
@media (prefers-color-scheme: dark) {
  :root {
    --bg-primary: #1e1e2e;
    --bg-secondary: #181825;
    --bg-tertiary: #242438;
    --bg-input: #2a2a3c;
    --text-primary: #e8e8f0;
    --text-secondary: #a0a0b8;
    --border-color: #3a3a4c;
    --accent-color: #7289da;
    --accent-hover: #5865f2;
    --shadow-sm: 0 1px 2px rgba(0, 0, 0, 0.2);
    --shadow-md: 0 2px 8px rgba(0, 0, 0, 0.3);
  }
}

* {
  margin: 0;
  padding: 0;
  box-sizing: border-box;
}

html, body {
  height: 100%;
  overflow: hidden;
}

body {
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Roboto', 'Oxygen',
    'Ubuntu', 'Cantarell', 'Fira Sans', 'Droid Sans', 'Helvetica Neue',
    sans-serif;
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
  background-color: var(--bg-secondary);
}

#app {
  height: 100vh;
  width: 100vw;
  overflow: hidden;
}

.app-container {
  display: flex;
  flex-direction: row;
  height: 100%;
  width: 100%;
}

.left-panel {
  width: 260px;
  min-width: 260px;
  max-width: 260px;
  height: 100%;
  background-color: var(--bg-primary);
  border-right: 1px solid var(--border-color);
  overflow: hidden;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  box-shadow: var(--shadow-sm);
}

.left-panel-content {
  flex: 1;
  overflow-y: auto;
  min-height: 0;
}

.left-panel-divider {
  height: 0;
  border-top: 1px solid var(--border-color);
  margin: 0;
}

.settings-btn {
  display: flex;
  align-items: center;
  gap: 0.35rem;
  width: 100%;
  padding: 0.5rem 0.6rem;
  border: none;
  background-color: var(--bg-secondary);
  border-top: 1px solid var(--border-color);
  cursor: pointer;
  color: var(--text-secondary);
  font-size: 0.75rem;
  font-weight: 600;
  transition: all 0.12s;
}

.settings-btn:hover {
  background-color: var(--bg-tertiary);
  color: var(--accent-color);
}

.settings-btn-icon {
  font-size: 1rem;
  color: var(--accent-color);
}

.settings-btn-text {
  flex: 1;
  text-align: left;
}

.chat-panel {
  flex: 1;
  height: 100%;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.panel-toggle-btn {
  width: 20px;
  min-width: 20px;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  border: none;
  background-color: var(--bg-tertiary);
  border-left: 1px solid var(--border-color);
  border-right: 1px solid var(--border-color);
  cursor: pointer;
  padding: 0;
  color: var(--text-secondary);
  transition: background-color 0.15s ease;
  flex-shrink: 0;
}

.panel-toggle-btn:hover {
  background-color: var(--bg-secondary);
  color: var(--accent-color);
}

.panel-toggle-btn .material-icons {
  font-size: 1rem;
}

.right-panel {
  width: 340px;
  min-width: 340px;
  max-width: 340px;
  height: 100%;
  background-color: var(--bg-primary);
  border-left: 1px solid var(--border-color);
  overflow: hidden;
  flex-shrink: 0;
  box-shadow: var(--shadow-sm);
  display: flex;
  flex-direction: column;
}

.right-panel-tabs {
  display: flex;
  border-bottom: 1px solid var(--border-color);
  flex-shrink: 0;
}

.tab-btn {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 0.25rem;
  padding: 0.5rem 0.5rem;
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-size: 0.75rem;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
  border-bottom: 2px solid transparent;
}

.tab-btn:hover {
  background-color: var(--bg-tertiary);
  color: var(--text-primary);
}

.tab-btn.active {
  color: var(--accent-color);
  border-bottom-color: var(--accent-color);
  background-color: var(--bg-secondary);
}

.tab-icon {
  font-size: 1rem;
}

.right-panel-content {
  flex: 1;
  overflow: hidden;
  min-height: 0;
}
</style>