<script setup lang="ts">
/** What the user wrote. */
defineProps<{ text: string; selection?: string; images?: string[] }>();
</script>

<template>
  <div class="question">
    <div v-if="images?.length" class="sent-images"><img v-for="(image, index) in images" :key="index" :src="image" :alt="`Picture ${index + 1}`"></div>
    <div v-if="text" class="bubble">{{ text }}</div>
    <div class="quiet"><template v-if="selection">with {{ selection }} selected</template> <slot /></div>
  </div>
</template>
