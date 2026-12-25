<script setup lang="ts">
/** What keeps KiAssist from working, and what went wrong. */
import { useAround } from '../composables/useAround';
import { useChat } from '../composables/useChat';
import { useObserved } from '../composables/useObserved';
import { useProviders } from '../composables/useProviders';

defineProps<{ /** Nothing works here without a model. */ model?: boolean }>();

const chat = useObserved(useChat());
const { providersLoaded, providerReady, providerNotReadyReason, currentProviderInfo, selectedProvider, refreshProviderModels } = useProviders();
const { openSettings } = useAround();
</script>

<template>
  <p v-if="!chat.connected" class="notice" role="status">KiAssist is not running. Start it, and this goes on by itself.</p>
  <p v-else-if="chat.problem" class="notice problem" role="alert">{{ chat.problem }} <button type="button" class="link" @click="chat.clearProblem()">Dismiss</button></p>
  <p v-else-if="model && providersLoaded && !providerReady" class="notice">
    {{ providerNotReadyReason }}
    <button type="button" class="link" @click="openSettings(selectedProvider)">Set it up</button>
    <template v-if="currentProviderInfo?.agent"> or <button type="button" class="link" @click="refreshProviderModels(selectedProvider)">check again</button></template>
  </p>
</template>
