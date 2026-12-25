<script setup lang="ts">
/** What changed in the design since an earlier version. */
import { onMounted, ref } from 'vue';
import { useDesign } from '../../composables/useDesign';
import MarkedPicture from '../chat/MarkedPicture.vue';

const design = useDesign();
const { versions, noVersions, comparison, busy } = design;
onMounted(() => { if (!versions.value && !busy.value) void design.loadVersions(); });

const against = ref('commit');
const whole = ref(false);
const day = (date: string) => new Date(date).toLocaleDateString(undefined, { dateStyle: 'medium' });
</script>

<template>
  <section class="stack">
    <form class="row" @submit.prevent="design.compareWith(against)">
      <label class="row grow">
        Compare the design with
        <select v-model="against" class="field">
          <option value="commit">the last commit</option>
          <option value="saved">what is saved, when KiCad has changes that are not</option>
          <optgroup v-if="versions?.length" label="Commits that changed the design">
            <option v-for="version in versions" :key="version.id" :value="version.id">{{ day(version.date) }}: {{ version.subject }} ({{ version.short }})</option>
          </optgroup>
        </select>
      </label>
      <button class="primary" :disabled="busy">Compare</button>
    </form>
    <p v-if="noVersions" class="quiet">{{ noVersions }}</p>

    <template v-if="comparison">
      <p><b>{{ comparison.same ? 'Nothing changed' : 'What changed' }}</b> <span class="quiet">from {{ comparison.before }} to {{ comparison.after }}</span></p>
      <p v-for="note in comparison.notes" :key="note" class="warning">{{ note }}</p>
      <figure v-for="picture in comparison.pictures" :key="picture.title">
        <figcaption class="row">
          <b>{{ picture.title }}</b>
          <button type="button" class="link" @click="whole = !whole">{{ whole ? 'Zoom to the change' : 'Whole page' }}</button>
        </figcaption>
        <div class="pair">
          <div><span class="quiet">Before</span>
            <MarkedPicture v-if="picture.before" :picture="picture.before" :whole="whole" :label="`${picture.title} before`" />
            <p v-else class="quiet">Did not exist</p>
          </div>
          <div><span class="quiet">After</span>
            <MarkedPicture v-if="picture.after" :picture="picture.after" :whole="whole" :label="`${picture.title} after`" />
            <p v-else class="quiet">Does not exist any more</p>
          </div>
        </div>
      </figure>
      <template v-for="[title, lines] in [
        ['Schematic', comparison.schematic], ['Board', comparison.board], ['New findings of ERC and DRC', comparison.new_issues],
        ['Findings that are gone', comparison.solved_issues]] as [string, string[]][]" :key="title"
      >
        <details v-if="lines.length" open>
          <summary>{{ title }} ({{ lines.length }})</summary>
          <ul class="lines"><li v-for="line in lines" :key="line">{{ line }}</li></ul>
        </details>
      </template>
    </template>
  </section>
</template>

<style scoped>
.grow {
  flex: 1;
  flex-wrap: wrap;
  min-width: 0;
}
select {
  flex: 0 1 auto;
  width: auto;
  max-width: 100%;
}
.pair {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
  gap: 8px;
  margin-top: 4px;
}
</style>
