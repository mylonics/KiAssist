<script setup lang="ts">
/** Settings: the separate program that routes boards. */
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { backend } from '../../shared/backend';
import type { RouterStatus } from '../../types/backend';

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
  <template v-if="router">
    <p v-if="router.installed">
      <i class="dot" aria-hidden="true" /> {{ router.name }} {{ router.version }} is installed. Ask the assistant to route a board, or some of its nets. The
      result is a draft that you look at first.
    </p>
    <p v-else-if="!router.supported" class="quiet">{{ router.name }}, which KiAssist uses for routing, is not made for this kind of computer.</p>
    <p v-else>
      KiAssist routes boards with {{ router.name }}, a free program of its own ({{ router.licence }} license,
      <a :href="router.website" target="_blank" rel="noopener">website</a>). It loads about {{ router.download_mb }} MB from GitHub and PyPI, and
      takes {{ router.disk_mb }} MB in KiAssist’s folder.
    </p>
    <div class="row">
      <button v-if="router.installed" type="button" :disabled="Boolean(working)" @click="change('remove')">
        {{ working === 'remove' ? 'Removing…' : 'Remove it' }}
      </button>
      <button v-else-if="router.supported" type="button" class="primary" :disabled="installing" @click="change('install')">
        {{ installing ? 'Installing, this takes a minute or two…' : `Install ${router.name}` }}
      </button>
    </div>
  </template>
  <p v-if="error" class="problem" role="alert">{{ error }}</p>
</template>
