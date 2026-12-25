<script setup lang="ts">
/** What the user wrote. */
defineProps<{
  text: string; selection?: string; images?: string[];
  /** Labels of files and findings. */
  added?: string[];
}>();
</script>

<template>
  <div class="question">
    <div v-if="images?.length" class="sent-images"><img v-for="(image, index) in images" :key="index" :src="image" :alt="`Picture ${index + 1}`"></div>
    <div v-if="text" class="bubble">{{ text }}</div>
    <div v-if="added?.length" class="chips"><span v-for="(label, index) in added" :key="index" class="chip">{{ label }}</span></div>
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
