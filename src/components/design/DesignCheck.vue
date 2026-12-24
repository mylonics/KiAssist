<script setup lang="ts">
/** The check of the design: what was found, with evidence, and what was not looked at. */
import { computed, ref } from 'vue';
import type { Finding } from '../../types/backend';
import { useDesign } from '../../composables/useDesign';
import { SEVERITY, countFindings, fixRequest, groupFindings, placeOf } from '../../shared/findings';

const emit = defineEmits<{ ask: [text: string] }>();
const design = useDesign();
const { review, requirements, outdated } = design;

const groups = computed(() => groupFindings(review.value?.findings ?? []));

const dismissing = ref('');
const reason = ref('');
function askReason(finding: Finding) {
  dismissing.value = finding.id;
  reason.value = '';
}
async function dismiss(finding: Finding) {
  if ((await design.dismiss(finding.id, reason.value))?.success) dismissing.value = '';
}

function show(finding: Finding) {
  const place = placeOf(finding);
  if (place) void design.show(...place);
}
</script>

<template>
  <section>
    <div v-if="review?.running" class="row">
      <span role="status">
        {{ review.stage }}…
        <template v-if="review.with_model && review.topics_done">{{ review.topics_done }} of {{ review.topics }} topics done</template>
      </span>
      <button class="button" @click="design.stopCheck()">Stop</button>
    </div>
    <template v-else>
      <p class="quiet">Looks for mistakes with ERC, DRC, electrical rules and your requirements. Your design is not changed.</p>
      <div class="row">
        <button class="button primary" @click="design.startCheck(false)">{{ review?.path ? 'Check again' : 'Check the design' }}</button>
        <button
          class="button" title="Reads datasheets and compares them with the schematic. Takes some minutes and uses tokens."
          @click="design.startCheck(true)"
        >With the assistant</button>
      </div>
    </template>

    <template v-if="review?.path">
      <p v-if="review.error" class="problem" role="alert">{{ review.error }}</p>
      <p v-if="outdated.check" class="notice">The design changed after this check. Check again to see how it is now.</p>
      <p v-if="review.finished || review.findings.length">
        <b>{{ countFindings(review.findings) }}</b><span v-if="review.finished && !review.with_model" class="quiet">. The assistant did not look at it.</span>
      </p>

      <component :is="group.folded ? 'details' : 'div'" v-for="group in groups" :key="group.kind" :class="['group', group.findings[0].severity]">
        <summary v-if="group.folded">
          <b>{{ SEVERITY[group.findings[0].severity] }}</b> {{ group.findings[0].message }}
          <span class="quiet">and {{ group.findings.length - 1 }} more of this kind</span>
        </summary>
        <ul class="findings">
          <li v-for="finding in group.findings" :key="finding.id" :class="finding.severity">
            <p><b>{{ SEVERITY[finding.severity] }}</b> {{ finding.message }}</p>
            <ul v-if="finding.evidence.length" class="lines quiet"><li v-for="fact in finding.evidence" :key="fact">{{ fact }}</li></ul>
            <p v-if="finding.fix" class="quiet">{{ finding.fix }}</p>
            <form v-if="dismissing === finding.id" class="row" @submit.prevent="dismiss(finding)" @keydown.esc="dismissing = ''">
              <input
                v-model="reason" class="field wide" autofocus aria-label="Why is it right as it is?"
                placeholder="Why is it right as it is? (optional)"
              />
              <button class="button small">Dismiss</button>
              <button type="button" class="button small" @click="dismissing = ''">Cancel</button>
            </form>
            <div v-else class="row">
              <button v-if="placeOf(finding)" class="button small" @click="show(finding)">Show in KiCad</button>
              <button class="button small" @click="emit('ask', fixRequest(finding))">Fix as a draft</button>
              <button class="button small" @click="askReason(finding)">Dismiss</button>
            </div>
          </li>
        </ul>
      </component>

      <details v-if="review.not_checked.length" :open="review.not_checked.length < 6">
        <summary>Not checked ({{ review.not_checked.length }})</summary>
        <ul class="lines"><li v-for="line in review.not_checked" :key="line">{{ line }}</li></ul>
      </details>
      <details v-if="review.checked.length">
        <summary>Checked ({{ review.checked.length }})</summary>
        <ul class="lines"><li v-for="line in review.checked" :key="line">{{ line }}</li></ul>
      </details>
      <details v-if="review.dropped.length">
        <summary>Remarks of the assistant that were not true ({{ review.dropped.length }})</summary>
        <ul class="lines"><li v-for="line in review.dropped" :key="line">{{ line }}</li></ul>
      </details>
      <details v-if="review.dismissed.length">
        <summary>Dismissed ({{ review.dismissed.length }})</summary>
        <ul class="lines">
          <li v-for="finding in review.dismissed" :key="finding.id">
            {{ finding.message }} <span class="quiet">{{ finding.reason || 'No reason given.' }}</span>
            <button class="link" @click="design.restore(finding.id)">Bring back</button>
          </li>
        </ul>
      </details>
      <p v-if="review.tokens" class="quiet">{{ review.model }} used {{ review.tokens.toLocaleString() }} tokens.</p>
    </template>

    <h3 class="second">Your requirements</h3>
    <ul v-if="requirements.length" class="lines">
      <li v-for="requirement in requirements" :key="requirement.id">
        {{ requirement.text }} <button class="link" @click="design.removeRequirement(requirement.id)">Remove</button>
      </li>
    </ul>
    <p class="quiet">
      Every draft and every check is held against them. Tell the assistant to add one, for example
      “Remember: only 0603 or larger, and at least 100 µF on +5V”.
    </p>
  </section>
</template>

<style scoped src="./design.css"></style>
<style scoped>
.findings > li {
  display: flex;
  flex-direction: column;
  gap: 0.375rem;
  padding: 0.5rem 0 0.625rem 0.625rem;
  border-left: 3px solid var(--border-color);
}
.findings > li + li {
  margin-top: 0.5rem;
}
.findings > .error {
  border-color: #b91c1c;
}
.findings > .warning {
  border-color: #b45309;
}
.second {
  margin: 1rem 0 0;
}
</style>
