<script setup lang="ts">
/** Settings: connect KiAssist to KiCad and open its dock. */
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { useKiCadSetup } from '../composables/useKiCadSetup';
import { backend } from '../shared/backend';
import RouterSetup from './RouterSetup.vue';

const { status, error, ready, check: look, setUp: change } = useKiCadSetup();
const working = ref(false);
const copied = ref(false);
let timer: ReturnType<typeof setTimeout> | undefined;
let open = true;

/** What the user has to do first, if anything. */
const before = computed(() => {
  const found = status.value;
  if (!found) return '';
  if (!found.kicad_version) return 'KiCad was not found on this computer. Install KiCad 11.';
  if (!found.can_edit) return `KiAssist needs KiCad 11. This computer has KiCad ${found.kicad_version}.`;
  if (!found.opened_once) return 'Open KiCad and its Schematic Editor once, answer its first questions, and close it again.';
  if (found.running && !ready.value) return 'Close KiCad. It would overwrite the settings when it closes.';
  return '';
});

/** The user opens and closes KiCad while this is shown. */
async function check() {
  if (!working.value) await look();
  if (open) timer = setTimeout(check, 3000);
}

async function setUp() {
  working.value = true;
  await change();
  working.value = false;
}

async function openDock() {
  const result = await backend.open_dock().catch((reason: Error) => ({ success: false, error: reason.message }));
  error.value = result.success ? '' : result.error ?? 'It did not work.';
}

async function copy() {
  await navigator.clipboard.writeText(status.value?.panel_address ?? '');
  copied.value = true;
  setTimeout(() => { copied.value = false; }, 1500);
}

onMounted(check);
onUnmounted(() => {
  open = false;
  clearTimeout(timer);
});
</script>

<template>
  <div class="kicad-setup">
    <p v-if="!status && !error" class="quiet">Looking at KiCad…</p>
    <template v-if="status">
      <h3>{{ ready ? 'KiAssist is connected to KiCad' : 'Connect KiAssist to KiCad' }}</h3>
      <ul>
        <li :class="{ done: status.can_edit }">KiCad 11 is installed</li>
        <li :class="{ done: status.api_on }">KiCad’s API is on, so changes appear in the open design</li>
        <li :class="{ done: status.dock_added }">The dock is in the Schematic Editor’s Remote Symbols panel</li>
      </ul>
      <p v-if="before">{{ before }}</p>
      <button v-if="!ready" class="primary" :disabled="working || Boolean(before)" @click="setUp">
        {{ working ? 'Setting up…' : 'Set up KiCad' }}
      </button>
      <p v-if="!ready" class="quiet">This changes two of KiCad’s settings: the API switch and the list of remote symbol providers.</p>
      <p v-else class="quiet">
        If the panel is hidden, open it in the Schematic Editor with View &gt; Panels &gt; Remote Symbols. It works while KiAssist runs.
      </p>

      <h3>Dock as a window</h3>
      <p class="quiet">KiCad has no such panel in the PCB Editor. This small window stays above KiCad instead.</p>
      <button @click="openDock">Open the dock</button>

      <details>
        <summary>Add the dock by hand</summary>
        <p class="quiet">Enter this as “Metadata URL” in the settings of the Remote Symbols panel. It has your key in it, so keep it to yourself.</p>
        <div class="address">
          <code>{{ status.panel_address }}</code>
          <button @click="copy">{{ copied ? 'Copied' : 'Copy' }}</button>
        </div>
      </details>
    </template>
    <RouterSetup />
    <p v-if="error" class="problem" role="alert">{{ error }}</p>
  </div>
</template>

<style scoped>
.kicad-setup {
  display: grid;
  justify-items: start;
  gap: 0.625rem;
  padding: 1rem;
  color: var(--text-primary);
  font-size: 0.875rem;
}
h3,
p,
ul {
  margin: 0;
  padding: 0;
}
h3 {
  font-size: 0.9375rem;
}
h3:not(:first-child),
.router {
  margin-top: 0.75rem;
}
ul {
  display: grid;
  gap: 0.25rem;
  list-style: none;
}
li {
  padding-inline-start: 1.375rem;
  position: relative;
}
li::before {
  content: '';
  position: absolute;
  inset: 0.375rem auto auto 0.125rem;
  width: 0.5rem;
  height: 0.5rem;
  border: 1.5px solid var(--text-secondary);
  border-radius: 50%;
}
li.done::before {
  border-color: #1c7a3e;
  background: #1c7a3e;
}
.quiet {
  color: var(--text-secondary);
  font-size: 0.8125rem;
}
.problem {
  color: #b3341f;
}
button {
  padding: 0.375rem 0.75rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-secondary);
  color: var(--text-primary);
  font-size: 0.8125rem;
  cursor: pointer;
}
button:disabled {
  opacity: 0.6;
  cursor: default;
}
button:focus-visible,
summary:focus-visible {
  outline: 2px solid var(--accent-color);
  outline-offset: 2px;
}
.primary {
  border-color: var(--accent-color);
  background: var(--accent-color);
  color: #fff;
}
details {
  width: 100%;
  margin-top: 0.5rem;
}
summary {
  cursor: pointer;
}
.address {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  margin-top: 0.5rem;
}
.address code {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
  font-size: 0.75rem;
}
</style>
