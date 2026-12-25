<script setup lang="ts">
/** A question that was asked beside a reply.  Its answer opens beside the chat. */
import type { SessionMessage } from '../../types/backend';
import { useBeside } from '../../composables/useBeside';

defineProps<{ message: SessionMessage }>();
const { openSide } = useBeside();
</script>

<template>
  <div class="card placed">
    <div class="row">
      <span class="what"><span class="quiet">Asked beside the reply:</span> {{ message.meta.beside }}</span>
      <button type="button" @click="openSide(message.id)">Show the answer</button>
    </div>
  </div>
</template>
