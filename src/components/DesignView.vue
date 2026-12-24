<script setup lang="ts">
/** The design of the open project: what a check of it found. */
import { useDesign, type DesignTab } from '../composables/useDesign';
import DesignCheck from './design/DesignCheck.vue';
const emit = defineEmits<{ ask: [text: string] }>();
const { tab, error, close } = useDesign();

const TABS: { id: DesignTab; title: string; view: object }[] = [
  { id: 'check', title: 'Check', view: DesignCheck },
];

/** Tabs are changed with the arrow keys, as everywhere else. */
function move(event: KeyboardEvent, step: number) {
  const index = TABS.findIndex(entry => entry.id === tab.value);
  const next = (index + step + TABS.length) % TABS.length;
  tab.value = TABS[next].id;
  ((event.currentTarget as HTMLElement).children[next] as HTMLElement).focus();
}
</script>

<template>
  <div class="design">
    <header>
      <div role="tablist" aria-label="Design" @keydown.left="move($event, -1)" @keydown.right="move($event, 1)">
        <button
          v-for="entry in TABS" :id="`design-tab-${entry.id}`" :key="entry.id" role="tab" :aria-selected="entry.id === tab"
          :tabindex="entry.id === tab ? 0 : -1" @click="tab = entry.id"
        >{{ entry.title }}</button>
      </div>
      <button class="back" @click="close">Back to the chat</button>
    </header>
    <div class="content" role="tabpanel" :aria-labelledby="`design-tab-${tab}`">
      <p v-if="error" class="problem" role="alert">{{ error }}</p>
      <component :is="TABS.find(entry => entry.id === tab)?.view" @ask="(text: string) => emit('ask', text)" />
    </div>
  </div>
</template>

<style scoped>
.design {
  display: flex;
  flex-direction: column;
  height: 100%;
  color: var(--text-primary);
}
header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 0.5rem;
  padding: 0 0.75rem;
  border-bottom: 1px solid var(--border-color);
  background: var(--bg-secondary);
}
[role='tablist'] {
  display: flex;
  overflow-x: auto;
}
button {
  font: inherit;
  font-size: 0.8125rem;
  color: var(--text-primary);
  white-space: nowrap;
  cursor: pointer;
}
button:focus-visible {
  outline: 2px solid var(--accent-color);
  outline-offset: -2px;
}
[role='tab'] {
  padding: 0.75rem 0.625rem;
  border: 0;
  border-bottom: 2px solid transparent;
  background: none;
  color: var(--text-secondary);
}
[role='tab'][aria-selected='true'] {
  border-bottom-color: var(--accent-color);
  color: var(--text-primary);
  font-weight: 600;
}
.back {
  padding: 0.25rem 0.625rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background: var(--bg-primary);
}
.content {
  flex: 1;
  overflow-y: auto;
  padding: 1rem;
  font-size: 0.875rem;
  line-height: 1.45;
}
.content > * {
  max-width: 64rem;
}
.problem {
  margin-bottom: 0.75rem;
  padding: 0.25rem 0 0.25rem 0.5rem;
  border-left: 3px solid #b91c1c;
  overflow-wrap: anywhere;
}
</style>
