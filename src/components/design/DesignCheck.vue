<script setup lang="ts">
/** The check of the design: what was found, with evidence, and what was not looked at. */
import { computed } from 'vue';
import { useAround } from '../../composables/useAround';
import { useDesign } from '../../composables/useDesign';
import { useProviders } from '../../composables/useProviders';
import { useChat } from '../../composables/useChat';
import {
  ROUTE_REQUEST, SEVERITY, addedFindings, countFindings, fixRequest, fixShown, groupFindings, inOneLine, leftToDo, mistakesOf, placeOf,
  type LeftToDo,
} from '../../shared/findings';
import { count } from '../../shared/partWork';
import type { Finding } from '../../types/backend';
import DesignFinding from './DesignFinding.vue';

const design = useDesign();
const { review, outdated, chosen } = design;
const { providerReady } = useProviders();
const { ask, draftBoard, openChat } = useAround();
const groups = computed(() => groupFindings(mistakesOf(review.value?.findings ?? [])));
const left = computed(() => leftToDo(review.value?.findings ?? []));

/** What the user chose to have solved together, as far as it is still there. */
const together = computed(() => mistakesOf(review.value?.findings ?? []).filter(finding => chosen.value.includes(finding.id)));
const isWhole = (findings: Finding[]) => findings.every(finding => chosen.value.includes(finding.id));
function chooseAll(findings: Finding[]) {
  const ids = findings.map(finding => finding.id);
  chosen.value = isWhole(findings) ? chosen.value.filter(id => !ids.includes(id)) : [...new Set([...chosen.value, ...ids])];
}
function fixTogether() {
  ask(fixRequest(together.value), fixShown(together.value));
  chosen.value = [];
}
/** Put them into the message box, beside those that are there. */
function writeAbout() {
  const now = together.value;
  useChat().add(addedFindings(now), ({ findings = [] }) => addedFindings([...findings, ...now.filter(one => !findings.some(known => known.id === one.id))]));
  chosen.value = [];
  openChat();
}

const start = (work: LeftToDo) => (work.id === 'unrouted' ? ask(ROUTE_REQUEST) : draftBoard());
</script>

<template>
  <section class="stack">
    <div v-if="review?.running" class="working">
      <span role="status">
        {{ review.stage }}…
        <template v-if="review.with_model && review.topics_done">{{ review.topics_done }} of {{ review.topics }} topics done</template>
      </span>
      <button type="button" @click="design.stopCheck()">Stop</button>
    </div>
    <template v-else>
      <p class="quiet">Looks for mistakes with ERC, DRC, electrical rules and your requirements. Your design is not changed.</p>
      <div class="row">
        <button type="button" class="primary" @click="design.startCheck(false)">{{ review?.path ? 'Check again' : 'Check the design' }}</button>
        <button
          type="button" :disabled="!providerReady" title="Reads datasheets and compares them with the schematic. Takes some minutes and uses tokens."
          @click="design.startCheck(true)"
        >With the assistant</button>
      </div>
    </template>

    <template v-if="review?.path">
      <p v-if="review.error" class="problem" role="alert">{{ review.error }}</p>
      <p v-if="outdated.check" class="warning">The design changed after this check. Check again to see how it is now.</p>
      <p v-if="review.finished || review.findings.length">
        <b>{{ countFindings(review.findings) }}</b><span v-if="review.finished && !review.with_model" class="quiet">. The assistant did not look at it.</span>
      </p>

      <component :is="group.folded ? 'details' : 'div'" v-for="group in groups" :key="group.kind">
        <summary v-if="group.folded">
          <b>{{ SEVERITY[group.findings[0].severity] }}</b> {{ group.findings[0].message }}
          <span class="quiet">and {{ group.findings.length - 1 }} more of this kind</span>
        </summary>
        <button v-if="group.folded" type="button" class="link all" @click="chooseAll(group.findings)">{{ isWhole(group.findings) ? 'Choose none' : 'Choose all' }}</button>
        <ul class="list"><DesignFinding v-for="finding in group.findings" :key="finding.id" :finding="finding" /></ul>
      </component>

      <div v-if="together.length" class="together" role="status">
        <b>{{ count(together.length, 'finding') }} chosen</b>
        <span class="row">
          <button type="button" class="primary" :disabled="!providerReady" @click="fixTogether">{{ together.length > 1 ? 'Fix together as a draft' : 'Fix as a draft' }}</button>
          <button type="button" @click="writeAbout">Write about {{ together.length > 1 ? 'them' : 'it' }}</button>
          <button type="button" class="link" @click="chosen = []">Choose none</button>
        </span>
      </div>

      <template v-if="left.length">
        <h3>Left to do on the board</h3>
        <ul class="list">
          <li v-for="work in left" :key="work.id">
            <div class="what">
              <b>{{ work.title }}</b><br><span class="quiet">{{ work.about }}</span>
              <details>
                <summary class="quiet">Show {{ work.findings.length > 1 ? 'them' : 'it' }}</summary>
                <ul class="lines">
                  <li v-for="finding in work.findings" :key="finding.id">
                    {{ inOneLine(finding) }}
                    <button v-if="placeOf(finding)" type="button" class="link" @click="design.show(...placeOf(finding)!)">Show in KiCad</button>
                  </li>
                </ul>
              </details>
            </div>
            <button type="button" :disabled="work.id === 'unrouted' && !providerReady" @click="start(work)">{{ work.action }}</button>
          </li>
        </ul>
      </template>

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
            {{ ' ' }}<button type="button" class="link" @click="design.restore(finding.id)">Bring back</button>
          </li>
        </ul>
      </details>
      <p v-if="review.tokens" class="quiet">{{ review.model }} used {{ review.tokens.toLocaleString() }} tokens.</p>
    </template>
  </section>
</template>

<style scoped>
.all {
  margin-block: 6px;
}
/* In sight while the user goes through the findings. */
.together {
  position: sticky;
  z-index: 1;
  bottom: 8px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px 12px;
  align-items: center;
  justify-content: space-between;
  padding: 8px 12px;
  border: 1px solid var(--accent);
  border-radius: 10px;
  background: var(--bg);
  box-shadow: 0 0 0 8px var(--bg);
}
.together .row {
  flex-wrap: wrap;
}
</style>
