<script setup lang="ts">
/** What else a draft does: warnings, findings of the checks, and nets. */
import type { DraftSummary } from '../../types/backend';
import { checkResult, isIssue } from '../../shared/drafts';

defineProps<{ draft: DraftSummary }>();
</script>

<template>
  <p v-for="warning in draft.warnings" :key="warning" class="warning">{{ warning }}</p>
  <details v-if="draft.about?.length" class="more" open>
    <summary>Good to know</summary>
    <ul><li v-for="line in draft.about" :key="line">{{ line }}</li></ul>
  </details>
  <details v-if="draft.hard_to_read?.length" class="more" open>
    <summary>Hard to read</summary>
    <ul><li v-for="line in draft.hard_to_read" :key="line">{{ line }}</li></ul>
  </details>
  <details v-if="draft.new_issues.length" class="more" open>
    <summary>What {{ draft.check }} finds</summary>
    <ul>
      <li v-for="(issue, index) in draft.new_issues" :key="index">
        <template v-if="isIssue(issue)"><b>{{ issue.severity }}</b> {{ issue.message }}{{ issue.items.length ? `: ${issue.items.join(', ')}` : '' }}</template>
        <template v-else>{{ issue }}</template>
      </li>
    </ul>
  </details>
  <p v-else class="quiet">{{ checkResult(draft) }}</p>
  <p v-if="draft.usual_issues?.length" class="quiet">More of what {{ draft.check }} finds all over this design: {{ draft.usual_issues.join(', ') }}</p>
  <details v-if="draft.design_issues?.length" class="more" open>
    <summary>What KiAssist's rules find</summary>
    <ul><li v-for="issue in draft.design_issues" :key="issue.message"><b>{{ issue.severity }}</b> {{ issue.message }} {{ issue.fix }}</li></ul>
  </details>
  <details v-if="draft.nets.length" class="more">
    <summary>Nets that change{{ draft.only_nets?.length ? `: only ${draft.only_nets.join(', ')}` : '' }}</summary>
    <ul><li v-for="net in draft.nets" :key="net">{{ net }}</li></ul>
  </details>
</template>
