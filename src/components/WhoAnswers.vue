<script setup lang="ts">
/** The ways to have an assistant, the ones that need nothing else first. */
import { computed } from 'vue';
import { useProviders } from '../composables/useProviders';
import { useWindow } from '../composables/useWindow';

const { readyAgents, setProvider } = useProviders();
const { openSettings } = useWindow();

const others = computed(() => [
  { id: 'gemini', name: 'An API key', about: 'For Claude, GPT or Gemini. Nothing has to be installed, and you pay for what you use', quickest: !readyAgents.value.length },
  ...(readyAgents.value.length ? [] : [{ id: 'claude-code', name: 'A Claude or ChatGPT subscription', about: 'Through Claude Code or Codex on this computer, which have to be installed and signed in' }]),
  { id: 'gemma4', name: 'A model on this computer', about: 'Nothing leaves it. It answers more simply, and needs a large download' },
  { id: 'local', name: 'A server of your own', about: 'Ollama, LM Studio, or another one' },
]);
</script>

<template>
  <ul class="list">
    <li v-for="agent in readyAgents" :key="agent.id">
      <span class="what"><b>{{ agent.name }}</b><br><span class="quiet">On this computer and signed in, so nothing else is needed. {{ agent.agent?.account }}</span></span>
      <button type="button" class="primary" @click="setProvider(agent.id)">Use {{ agent.name }}</button>
    </li>
    <li v-for="way in others" :key="way.id">
      <span class="what"><b>{{ way.name }}</b> <span v-if="'quickest' in way && way.quickest" class="best">Quickest</span><br><span class="quiet">{{ way.about }}</span></span>
      <button type="button" :class="{ primary: 'quickest' in way && way.quickest }" @click="openSettings('assistant', way.id)">Set up</button>
    </li>
  </ul>
</template>

<style scoped>
.best {
  margin-inline-start: 4px;
  padding: 0 6px;
  border-radius: 8px;
  background: var(--tint);
  color: var(--accent);
  font-size: 11px;
  font-weight: 600;
}
</style>
