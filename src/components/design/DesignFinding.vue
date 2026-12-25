<script setup lang="ts">
/** One finding of the check: what it is, why, and what can be done. */
import { computed, ref } from 'vue';
import type { Finding } from '../../types/backend';
import { useDesign } from '../../composables/useDesign';
import { useWindow } from '../../composables/useWindow';
import { SEVERITY, fixRequest, placeOf } from '../../shared/findings';

const props = defineProps<{ finding: Finding }>();

const design = useDesign();
const { ask } = useWindow();
const place = computed(() => placeOf(props.finding));
const dismissing = ref(false);
const reason = ref('');
</script>

<template>
  <li class="finding">
    <i :class="['dot', { error: 'err', warning: 'warning', note: 'off' }[finding.severity]]" role="img" :aria-label="SEVERITY[finding.severity]" />
    <div class="what">
      <p><b>{{ finding.message }}</b></p>
      <ul v-if="finding.evidence.length" class="quiet"><li v-for="fact in finding.evidence" :key="fact">{{ fact }}</li></ul>
      <p v-if="finding.fix" class="quiet">{{ finding.fix }}</p>
      <form v-if="dismissing" class="row" @submit.prevent="design.dismiss(finding.id, reason)" @keydown.esc="dismissing = false">
        <input v-model="reason" class="field" autofocus aria-label="Why is it right as it is?" placeholder="Why is it right as it is? (optional)">
        <button>Dismiss</button>
        <button type="button" @click="dismissing = false">Cancel</button>
      </form>
    </div>
    <span v-if="!dismissing" class="row">
      <button v-if="place" type="button" @click="design.show(...place)">Show in KiCad</button>
      <button type="button" @click="ask(fixRequest(finding))">Fix as a draft</button>
      <button type="button" @click="dismissing = true; reason = ''">Dismiss</button>
    </span>
  </li>
</template>

<style scoped>
.finding.finding {
  align-items: baseline;
}
form {
  margin-top: 6px;
}
form .field {
  flex: 1;
}
/* The buttons go below the text when there is no room beside it. */
.finding {
  flex-wrap: wrap;
}
.what {
  flex: 1 1 380px;
}
</style>
