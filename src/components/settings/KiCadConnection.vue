<script setup lang="ts">
/** Whether KiAssist is connected to KiCad, and the button that does it.  In the settings and at the first start. */
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { useKiCadSetup } from '../../composables/useKiCadSetup';

const { status, error, ready, check: look, setUp: change } = useKiCadSetup();
const working = ref(false);
let timer: ReturnType<typeof setTimeout> | undefined;
let open = true;

/** What the user has to do first, if anything. */
const before = computed(() => {
  const found = status.value;
  if (!found) return '';
  if (!found.kicad_version) return 'KiCad was not found on this computer. Install KiCad 11.';
  if (!found.can_edit) return `KiAssist needs KiCad 11. This computer has KiCad ${found.kicad_version}.`;
  if (!found.opened_once) return 'Open KiCad and its Schematic Editor once, answer its first questions, and close it again.';
  if (found.running && !ready.value) return 'Close KiCad first. It would overwrite the settings when it closes.';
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

onMounted(check);
onUnmounted(() => {
  open = false;
  clearTimeout(timer);
});
</script>

<template>
  <div class="stack">
    <p v-if="!status && !error" class="quiet">Looking at KiCad…</p>
    <template v-if="status">
      <ul class="list">
        <li><i :class="['dot', { off: !status.can_edit }]" aria-hidden="true" /> KiCad 11 is {{ status.can_edit ? '' : 'not ' }}installed</li>
        <li><i :class="['dot', { off: !status.api_on }]" aria-hidden="true" /> KiCad’s API is {{ status.api_on ? 'on, so changes appear in the open design' : 'off, so KiAssist cannot change the open design' }}</li>
        <li><i :class="['dot', { off: !status.dock_added }]" aria-hidden="true" /> KiAssist is {{ status.dock_added ? '' : 'not ' }}in the Schematic Editor’s panel Remote Symbols</li>
        <li><i :class="['dot', { off: !status.button_added }]" aria-hidden="true" /> The PCB Editor has {{ status.button_added ? 'a' : 'no' }} button for KiAssist</li>
      </ul>
      <p v-if="before" class="warning">{{ before }}</p>
      <template v-if="!ready">
        <div class="row">
          <button type="button" class="primary" :disabled="working || Boolean(before)" @click="setUp">{{ working ? 'Connecting…' : 'Connect to KiCad' }}</button>
          <span class="quiet">Changes two of KiCad’s settings, its API and the list of that panel, and adds the button</span>
        </div>
      </template>
    </template>
    <p v-if="error" class="problem" role="alert">{{ error }}</p>
  </div>
</template>
