<script setup lang="ts">
/** The first start: what there is to set up, in one list.  Each step can wait. */
import { computed } from 'vue';
import { useKiCadSetup } from '../composables/useKiCadSetup';
import { useProject } from '../composables/useProject';
import { useProviders } from '../composables/useProviders';
import { useWindow, type Page } from '../composables/useWindow';
import KiCadConnection from './settings/KiCadConnection.vue';
import WhoAnswers from './WhoAnswers.vue';

const { ready: connected, status } = useKiCadSetup();
const { currentProviderInfo, providerReady, selectedModel, modelName, selectedProvider } = useProviders();
const { project, others, choose, browse } = useProject();
const { page } = useWindow();

const suggested = computed(() => [...others.value.open, ...others.value.recent].slice(0, 4));
const go = (to: Page) => { page.value = to; };
</script>

<template>
  <div class="page">
    <div class="start stack">
      <div>
        <h2>Set up KiAssist</h2>
        <p class="quiet">Each step can wait. Parts and checks work without an assistant.</p>
      </div>
      <ol class="list">
        <li>
          <span :class="['nr', { done: connected }]" aria-hidden="true">{{ connected ? '✓' : 1 }}</span>
          <div class="what stack">
            <b>{{ connected ? 'KiCad 11 is connected' : 'Connect KiCad' }}</b>
            <p v-if="connected" class="quiet">Its API is on, and KiAssist is in the Schematic Editor’s panel Remote Symbols{{ status?.button_added ? ' and in the toolbar of the PCB Editor' : '' }}.</p>
            <KiCadConnection v-else />
          </div>
        </li>
        <li>
          <span :class="['nr', { done: providerReady }]" aria-hidden="true">{{ providerReady ? '✓' : 2 }}</span>
          <div class="what stack">
            <b>{{ providerReady ? `${currentProviderInfo?.name} answers` : 'Choose who answers' }}</b>
            <p v-if="providerReady" class="quiet">With {{ modelName(selectedProvider, selectedModel) }}. The chat has a list to change it.</p>
            <WhoAnswers v-else />
          </div>
        </li>
        <li>
          <span :class="['nr', { done: project }]" aria-hidden="true">{{ project ? '✓' : 3 }}</span>
          <div class="what stack">
            <b>{{ project ? `${project.name} is open` : 'Open a project' }}</b>
            <p v-if="project" class="quiet">{{ project.open ? 'It is open in KiCad. KiAssist follows what you open there.' : 'It is not open in KiCad.' }}</p>
            <div class="row wrap">
              <template v-if="!project"><button v-for="one in suggested" :key="one.path" type="button" :title="one.path" @click="choose(one)">{{ one.name }}</button></template>
              <button type="button" @click="browse">{{ project || suggested.length ? 'Another project…' : 'Choose a project…' }}</button>
            </div>
          </div>
        </li>
      </ol>
      <div class="row end">
        <button type="button" :class="{ primary: providerReady }" @click="go('chat')">Go to the chat</button>
        <button type="button" @click="go('parts')">Find a part</button>
        <span v-if="!connected || !providerReady" class="quiet">You can come back to this from the top left.</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.start {
  width: min(600px, 100%);
  margin: 16px auto 0;
  gap: 16px;
}
/* It stays in view while the list above scrolls. */
.end {
  position: sticky;
  bottom: -16px;
  padding-block: 12px;
  background: var(--bg);
}
.start > .list > li {
  align-items: start;
  padding: 14px;
}
.nr {
  display: grid;
  flex: none;
  place-items: center;
  width: 22px;
  height: 22px;
  border: 1px solid var(--edge);
  border-radius: 50%;
  font-size: 12px;
  font-weight: 600;
}
.nr.done {
  border-color: var(--good);
  color: var(--good);
}
.what {
  gap: 6px;
}
.wrap {
  flex-wrap: wrap;
}
</style>
