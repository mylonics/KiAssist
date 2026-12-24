<script setup lang="ts">
/** Settings: the separate program that routes boards. */
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { backend } from '../shared/backend';
import type { RouterStatus } from '../types/backend';

const router = ref<RouterStatus | null>(null);
const working = ref<'' | 'install' | 'remove'>('');
const error = ref('');
let timer: ReturnType<typeof setTimeout> | undefined;
let open = true;

/** The assistant can install it as well. */
const installing = computed(() => working.value === 'install' || Boolean(router.value?.installing));

async function run(action: () => Promise<RouterStatus>) {
  const result = await action().catch((reason: Error): RouterStatus => ({ success: false, error: reason.message }));
  if (result.name) router.value = result;
  error.value = result.success ? '' : result.error ?? 'It did not work.';
}

async function look() {
  if (!working.value) await run(() => backend.get_router());
  if (open && router.value?.installing) timer = setTimeout(look, 3000);
}

async function change(what: 'install' | 'remove') {
  working.value = what;
  await run(() => (what === 'install' ? backend.install_router() : backend.remove_router()));
  working.value = '';
}

onMounted(look);
onUnmounted(() => {
  open = false;
  clearTimeout(timer);
});
</script>

<template>
  <section v-if="router" class="router">
    <h3>Automatic routing</h3>
    <p v-if="router.installed" class="quiet">
      {{ router.name }} {{ router.version }} is installed. Ask KiAssist to route a board, or some of its nets.
    </p>
    <p v-else-if="!router.supported" class="quiet">{{ router.name }}, which KiAssist uses for it, is not made for this kind of computer.</p>
    <p v-else class="quiet">
      KiAssist uses {{ router.name }} for it, a separate free program ({{ router.licence }} license,
      <a :href="router.website" target="_blank" rel="noopener">website</a>). It loads about {{ router.download_mb }} MB from
      GitHub and PyPI and takes {{ router.disk_mb }} MB in KiAssist’s folder.
    </p>
    <button v-if="router.installed" :disabled="Boolean(working)" @click="change('remove')">
      {{ working === 'remove' ? 'Removing…' : 'Remove' }}
    </button>
    <button v-else-if="router.supported" :disabled="installing" @click="change('install')">
      {{ installing ? 'Installing, this takes a minute or two…' : 'Install' }}
    </button>
    <p v-if="error" class="problem" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.router {
  display: grid;
  justify-items: start;
  gap: 0.625rem;
}
h3,
p {
  margin: 0;
}
h3 {
  font-size: 0.9375rem;
}
.quiet {
  color: var(--text-secondary);
  font-size: 0.8125rem;
}
.quiet a {
  color: var(--accent-color);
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
button:focus-visible {
  outline: 2px solid var(--accent-color);
  outline-offset: 2px;
}
</style>
