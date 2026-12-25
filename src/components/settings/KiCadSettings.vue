<script setup lang="ts">
/** Settings: connect KiAssist to KiCad, and open its dock. */
import { ref } from 'vue';
import { useKiCadSetup } from '../../composables/useKiCadSetup';
import { backend } from '../../shared/backend';
import KiCadConnection from './KiCadConnection.vue';

const { status, error, ready, changeButton } = useKiCadSetup();
const copied = ref(false);

async function openDock() {
  const result = await backend.open_dock().catch((reason: Error) => ({ success: false, error: reason.message }));
  error.value = result.success ? '' : result.error ?? 'It did not work.';
}
async function copy() {
  await navigator.clipboard.writeText(status.value?.panel_address ?? '');
  copied.value = true;
  setTimeout(() => { copied.value = false; }, 1500);
}
</script>

<template>
  <KiCadConnection />
  <template v-if="status">
    <template v-if="ready">
      <h3>In the Schematic Editor</h3>
      <p>KiAssist is in the panel Remote Symbols. If it is hidden, View &gt; Panels &gt; Remote Symbols shows it. It works while KiAssist runs.</p>
    </template>
    <h3>In the PCB Editor</h3>
    <p>
      KiCad has no such panel there. KiAssist’s dock is a small window instead, which stays above KiCad.
      {{ status.button_added ? 'The button KiAssist in the toolbar opens it, and starts KiAssist if it does not run.' : 'A button in the toolbar can open it.' }}
    </p>
    <div class="row">
      <button type="button" @click="openDock">Open the dock</button>
      <button v-if="status.can_edit" type="button" @click="changeButton(!status.button_added)">{{ status.button_added ? 'Remove the button' : 'Add the button' }}</button>
    </div>
    <p v-if="status.button_added" class="quiet">KiCad shows a new button when the PCB Editor is opened the next time.</p>
    <details>
      <summary>Add the panel by hand</summary>
      <p class="quiet">Enter this as “Metadata URL” in the settings of the panel Remote Symbols. It has your key in it, so keep it to yourself.</p>
      <div class="row address"><code>{{ status.panel_address }}</code><button type="button" @click="copy">{{ copied ? 'Copied' : 'Copy' }}</button></div>
    </details>
  </template>
</template>

<style scoped>
.address {
  margin-top: 6px;
}
code {
  flex: 1;
  min-width: 0;
  overflow-wrap: anywhere;
}
</style>
