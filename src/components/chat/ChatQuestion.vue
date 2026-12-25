<script setup lang="ts">
/** What the user wrote. */
defineProps<{ text: string; selection?: string; images?: string[] }>();
</script>

<template>
  <div class="question">
    <div v-if="images?.length" class="sent-images"><img v-for="(image, index) in images" :key="index" :src="image" :alt="`Picture ${index + 1}`"></div>
    <div v-if="text" class="bubble">{{ text }}</div>
    <div class="quiet about"><slot /><span v-if="selection">with {{ selection }} selected</span></div>
  </div>
</template>

<style scoped>
.about {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  justify-content: flex-end;
}
</style>
