<script setup lang="ts">
/** What can be done with the part, at the bottom of the dock. */
import { computed } from 'vue';
import { useKiCad } from '../composables/useKiCad';
import { useObserved } from '../composables/useObserved';
import { inKiCad } from '../shared/kicadPanel';
import { listed } from '../shared/partWork';
import { parts } from './parts';
import { useDock } from './useDock';

const { hindrance, openMainWindow } = useDock();
const { references, schematicOpen } = useKiCad();
const page = useObserved(parts);

/** The part that can be placed or saved now. */
const part = computed(() => (!page.value.outcome || page.value.outcome.kind === 'saved' ? page.value.part : null));
const saved = computed(() => (page.value.outcome?.kind === 'saved' ? page.value.outcome : null));
const near = computed(() => references.value[0] ?? '');
const reason = computed(() => hindrance.value || page.value.targetProblem);
const where = computed(() => (page.value.intoProject ? `this project, ${page.value.library}` : page.value.library));
const adds = computed(() => page.value.comparison?.adds ?? []);
const label = computed(() => {
  if (part.value?.mismatch) return 'Place it anyway';
  if (near.value && !inKiCad) return `Place next to ${near.value}`;
  return schematicOpen.value || inKiCad ? 'Place in the sheet' : 'Place in the schematic';
});

/** The selected parts, if they can take the number of this one.  That of a resistor does not belong into a chip. */
const same = computed(() => {
  const { selected } = page.value;
  return selected?.references.every(reference => reference.replace(/\d.*$/, '') === part.value?.prefix) ? selected : null;
});
/** The part was looked for because of them. */
const meant = computed(() => Boolean(same.value) && page.value.words.trim() === same.value?.search);
const names = computed(() => listed(same.value?.references ?? []));
const have = computed(() => (same.value && same.value.references.length > 1 ? 'have' : 'has'));
const number = computed(() => page.value.offer?.mpn || part.value?.mpn || '');
const SIZE = /(?:^|\D)(01005|0201|0402|0603|0805|1206|1210|1812|2010|2512)(?:\D|$)/;
/** The size of the part, if it does not fit the footprint of the selected ones. */
const otherSize = computed(() => {
  const size = SIZE.exec(page.value.offer?.package || part.value?.package || '')?.[1];
  return size && same.value?.size && size !== same.value.size ? size : '';
});
</script>

<template>
  <div v-if="page.busy || page.problem || page.outcome?.kind === 'placing' || part" class="do">
    <p v-if="page.problem && !page.busy" class="problem" role="alert">{{ page.problem }}</p>
    <div v-if="page.busy" class="row">
      <span class="grow" role="status">{{ page.stage || 'Working' }}{{ /[….]$/.test(page.stage) ? '' : '…' }}</span>
      <button type="button" @click="parts.stop()">Stop</button>
    </div>
    <div v-else-if="page.outcome?.kind === 'placing'" class="row">
      <p class="grow" role="status"><b>On your cursor.</b> Click in the sheet to set it down. Esc puts it back.</p>
      <button type="button" @click="parts.back()">Done</button>
    </div>
    <template v-else-if="part && !part.has_symbol">
      <p>There is no symbol for {{ part.name }} here. KiAssist’s window can take one from a file, or have the assistant draw it from the datasheet.</p>
      <div class="actions"><button type="button" @click="openMainWindow()">Open KiAssist</button></div>
    </template>
    <template v-else-if="part">
      <p v-if="reason" class="quiet">{{ reason }}</p>
      <p v-for="warning in page.warnings" :key="warning" class="warning">{{ warning }}</p>
      <p v-if="saved" role="status"><b>Saved.</b> It is in {{ saved.libId.split(':')[0] }}.</p>
      <template v-if="same">
        <p v-if="same.mpn.toUpperCase() === number.toUpperCase()" class="quiet">{{ names }} {{ have }} this part number already.</p>
        <template v-else>
          <p v-if="otherSize" class="warning">This part is {{ otherSize }}, but {{ names }} {{ have }} a footprint for {{ same.size }}.</p>
          <button type="button" :class="{ primary: meant }" @click="parts.useFor(same.references)">Use for {{ names }}</button>
          <p class="quiet">Writes {{ number }} into {{ names }}. The footprint stays {{ same.package || 'empty' }}.</p>
        </template>
      </template>
      <div class="actions">
        <button type="button" :class="{ primary: !meant }" :disabled="Boolean(reason)" @click="parts.place(near, 'use')">{{ label }}</button>
        <template v-if="page.alreadyThere && !saved">
          <button v-if="!inKiCad && adds.length" type="button" :disabled="Boolean(reason)" @click="parts.place(near, 'update')">Update it first</button>
          <button type="button" :disabled="Boolean(reason)" @click="parts.place(near, 'replace')">Replace it first</button>
        </template>
        <button v-else-if="!page.alreadyThere" type="button" :disabled="Boolean(reason)" @click="parts.save()">Only save</button>
      </div>
      <p v-if="!reason && !saved" class="quiet">
        {{ page.alreadyThere ? `There is a ${part.name} already, in ${where}.` : `Goes into ${where}.` }}
        {{ page.alreadyThere && adds.length ? `It lacks this: ${adds.join(', ')}.` : '' }}
        {{ !schematicOpen && !inKiCad ? 'The schematic is not open in KiCad, so it goes into its file.' : '' }}
      </p>
    </template>
  </div>
</template>
