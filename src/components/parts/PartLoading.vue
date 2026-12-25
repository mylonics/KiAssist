<script setup lang="ts">
/** A part that is being fetched: what is known of it already, and where its drawings will be. */
import { useObserved } from '../../composables/useObserved';
import { partsPage } from '../../composables/usePartsPage';
import { offered } from '../../shared/partWork';

const page = useObserved(partsPage);
</script>

<template>
  <div class="view-of" aria-busy="true">
    <header class="row part-head">
      <div class="title">
        <h2>{{ page.openingName || 'Your part' }}</h2>
        <p class="quiet">{{ [page.offer?.manufacturer, page.offer?.package].filter(Boolean).join(', ') || 'Fetching it…' }}</p>
      </div>
      <p v-if="page.offer" class="from">{{ offered(page.offer) }}<br><span class="quiet">at JLCPCB</span></p>
    </header>
    <div class="drawings">
      <figure v-for="name in ['Symbol', 'Footprint', '3D model']" :key="name">
        <div class="wait" />
        <figcaption>{{ name }}</figcaption>
      </figure>
    </div>
    <p class="quiet">You can choose another part meanwhile.</p>
  </div>
</template>

<style scoped>
.wait {
  background: var(--raised);
  animation: wait 1.6s ease-in-out infinite;
}
@keyframes wait {
  50% {
    background: var(--line);
  }
}
@media (prefers-reduced-motion: reduce) {
  .wait {
    animation: none;
  }
}
</style>
