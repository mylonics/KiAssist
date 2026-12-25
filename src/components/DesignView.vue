<script setup lang="ts">
/** The design of the open project: what is left to do, and its checks, parts, orders and versions. */
import { computed } from 'vue';
import { useDesign, type DesignTab } from '../composables/useDesign';
import { useProject } from '../composables/useProject';
import DesignBoard from './design/DesignBoard.vue';
import DesignCheck from './design/DesignCheck.vue';
import DesignOrder from './design/DesignOrder.vue';
import DesignOverview from './design/DesignOverview.vue';
import DesignParts from './design/DesignParts.vue';
import DesignSupplies from './design/DesignSupplies.vue';
import DesignVersions from './design/DesignVersions.vue';

const { tab, busy, stage, error, review, outdated, stop, startCheck } = useDesign();
const { project } = useProject();

const TABS: { id: DesignTab; title: string; view: object }[] = [
  { id: 'overview', title: 'Overview', view: DesignOverview },
  { id: 'check', title: 'Check', view: DesignCheck },
  { id: 'board', title: 'Board', view: DesignBoard },
  { id: 'parts', title: 'Parts list', view: DesignParts },
  { id: 'order', title: 'Order', view: DesignOrder },
  { id: 'versions', title: 'Versions', view: DesignVersions },
  { id: 'supplies', title: 'Supplies and pins', view: DesignSupplies },
];
const view = computed(() => TABS.find(entry => entry.id === tab.value)?.view);
</script>

<template>
  <div class="design">
    <header class="row">
      <h2>Design</h2>
      <nav class="tabs row" aria-label="Design">
        <button v-for="entry in TABS" :key="entry.id" type="button" :aria-current="entry.id === tab ? 'page' : undefined" @click="tab = entry.id">{{ entry.title }}</button>
      </nav>
      <template v-if="project && tab === 'overview'">
        <span v-if="review?.finished && outdated.check" class="quiet push">The design has changed since the check</span>
        <button type="button" :class="['primary', { push: !(review?.finished && outdated.check) }]" :disabled="review?.running" @click="startCheck(false)">
          {{ review?.running ? 'Checking…' : review?.path ? 'Check again' : 'Check the design' }}
        </button>
      </template>
    </header>
    <div class="page">
      <p v-if="error" class="problem" role="alert">{{ error }}</p>
      <div v-if="busy && tab !== 'overview'" class="working"><span role="status">{{ stage || 'Reading the design' }}…</span><button type="button" @click="stop">Stop</button></div>
      <component :is="view" v-if="project" :key="project.path" />
      <p v-else class="quiet">Open a project first. Its name is at the top on the left.</p>
    </div>
  </div>
</template>

<style scoped>
.design {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
  min-height: 0;
}
header {
  flex-wrap: wrap;
  padding: 10px 20px;
  border-bottom: 1px solid var(--line);
}
.tabs {
  flex-wrap: wrap;
  gap: 2px;
}
.tabs button {
  border-color: transparent;
}
.tabs button[aria-current] {
  border-color: var(--line);
  background: var(--raised);
  font-weight: 600;
}
</style>
