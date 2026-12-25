<script setup lang="ts">
/** A part before it is saved: its drawings, if they fit together, and what goes onto the symbol. */
import { computed, ref, shallowRef, watch } from 'vue';
import { useObserved } from '../../composables/useObserved';
import { missingOf, partsPage } from '../../composables/usePartsPage';
import { useWindow } from '../../composables/useWindow';
import { backend } from '../../shared/backend';
import { count, money, pinsAndPads, unitName } from '../../shared/partWork';
import type { PartDrawing, PartField, PartInBrief, PartModel, Point3 } from '../../types/backend';
import EditText from '../EditText.vue';
import DrawingChooser from './DrawingChooser.vue';
import ModelDialog from './ModelDialog.vue';
import ModelView from './ModelView.vue';
import PartExists from './PartExists.vue';

const emit = defineEmits<{ file: [] }>();
const page = useObserved(partsPage);
const { ask } = useWindow();
/** The page shows this component only with a part. */
const part = computed(() => page.value.part!);
const offer = computed(() => page.value.offer);

const maker = computed(() => {
  const { manufacturer, description, package: size } = part.value;
  const about = description.length > 90 ? `${description.slice(0, 88).trimEnd()}…` : description;
  const by = offer.value?.manufacturer || manufacturer;
  return [about.startsWith(by) ? '' : by, about, offer.value?.package || size].filter(Boolean).join(', ');
});
const nameIn = (link: string) => link.slice(link.lastIndexOf(':') + 1);

// ---------------------------------------------------------------- drawings
const unit = ref(0);
const picture = computed(() => part.value.symbol_pictures[Math.min(unit.value, part.value.symbol_pictures.length - 1)]);
const choosing = ref<'symbol' | 'footprint' | ''>('');
const wordsFor = computed(() => (choosing.value === 'symbol' ? part.value.mpn || part.value.name : part.value.package || nameIn(part.value.footprint_from)));

const model = shallowRef<PartModel | null>(null);
const modelProblem = ref('');
const enlarged = ref(false);
watch(part, async (now) => {
  if (!now.has_model) {
    model.value = null;
    return;
  }
  const found = await backend.get_part_model(now.id).catch((reason: Error) => ({ success: false, error: reason.message }));
  if (now !== part.value) return;
  modelProblem.value = found.success ? '' : found.error ?? 'The 3D model could not be read.';
  model.value = found.success ? found : null;
}, { immediate: true });
const placeModel = (offset: Point3, rotate: Point3) => partsPage.placeModel(offset, rotate);

const brings = (other: PartInBrief) => (['symbol', 'footprint', '3D model'] as PartDrawing[]).filter(what => !other.missing.includes(what));
/** What another file has and this part lacks. */
const fills = (other: PartInBrief) => brings(other).filter(what => missingOf(part.value).includes(what));

// ------------------------------------------------------------------ fields
const used = computed(() => part.value.fields.filter(field => field.used));
const leftOut = computed(() => part.value.fields.filter(field => !field.used));
const showLeftOut = ref(false);
const addsField = ref(false);
const newField = ref({ name: '', value: '' });
const isLink = (text: string) => /^https?:\/\//.test(text);
const labelOf = (field: PartField) => field.about || field.name;

async function addField() {
  const { name, value } = newField.value;
  if (!name.trim() || !await partsPage.setField(name.trim(), value.trim())) return;
  newField.value = { name: '', value: '' };
  addsField.value = false;
}
const draw = () => ask(`Draw a symbol for ${part.value.mpn || part.value.name} from its datasheet. I look at it before it is saved.`);
const findDatasheet = () => ask(`Find the maker’s datasheet of ${part.value.mpn || part.value.name}, and give me the link.`);
</script>

<template>
  <div class="view-of">
    <header class="row">
      <div class="title">
        <h2><EditText :value="part.name" label="Name of the part" :disabled="page.busy" @save="name => partsPage.rename(name)" /></h2>
        <p class="quiet">{{ maker }}</p>
      </div>
      <p class="from">
        <template v-if="offer">
          {{ offer.unit_price === null ? 'No price' : money(offer.unit_price) }}, {{ offer.stock ? `${offer.stock.toLocaleString()} in stock` : 'not in stock' }}<br>
          <a v-if="offer.url" :href="offer.url" target="_blank" rel="noopener">at JLCPCB</a><span v-else class="quiet">at JLCPCB</span>
        </template>
        <span v-else class="quiet">From {{ part.source }}</span>
      </p>
    </header>

    <PartExists v-if="page.comparison && !page.outcome" />

    <div class="views">
      <figure>
        <div class="paper"><img v-if="picture" :src="picture" :alt="`Symbol of ${part.name}`"><p v-else class="none">{{ part.has_symbol ? 'No picture' : 'No symbol' }}</p></div>
        <figcaption>
          <span>Symbol</span>
          <span v-if="part.symbol_pictures.length > 1" class="units" role="group" aria-label="Unit of the symbol">
            <button v-for="(_, index) in part.symbol_pictures" :key="index" type="button" :aria-pressed="index === unit" @click="unit = index">{{ unitName(index) }}</button>
          </span>
          <button type="button" class="link push" @click="choosing = choosing === 'symbol' ? '' : 'symbol'">{{ part.has_symbol ? 'Change' : 'Choose' }}</button>
        </figcaption>
      </figure>
      <figure>
        <div class="copper"><img v-if="part.footprint_picture" :src="part.footprint_picture" :alt="`Footprint of ${part.name}`"><p v-else class="none">{{ part.has_footprint ? 'No picture' : 'No footprint' }}</p></div>
        <figcaption>
          <span class="clip" :title="part.footprint_from">Footprint</span>
          <button type="button" class="link push" @click="choosing = choosing === 'footprint' ? '' : 'footprint'">{{ part.has_footprint ? 'Change' : 'Choose' }}</button>
        </figcaption>
      </figure>
      <figure>
        <div class="space">
          <ModelView v-if="model" :model="model" :name="part.name" />
          <p v-else class="none">{{ modelProblem || (part.has_model ? 'Reading the 3D model…' : 'No 3D model') }}</p>
        </div>
        <figcaption>
          <span>3D model</span>
          <button v-if="model" type="button" class="link push" @click="enlarged = true">Enlarge</button>
          <button v-else-if="!part.has_model" type="button" class="link push" @click="emit('file')">Add a file</button>
        </figcaption>
      </figure>
    </div>
    <DrawingChooser v-if="choosing" :key="choosing" :kind="choosing" :words="wordsFor" @close="choosing = ''" />
    <ModelDialog v-if="enlarged && model" :model="model" :name="part.name" :save="placeModel" @close="enlarged = false" />

    <p v-if="part.mismatch" class="problem">{{ part.mismatch }}</p>
    <ul class="checks">
      <li v-if="part.has_symbol && part.has_footprint && !part.mismatch">{{ pinsAndPads(part) }}</li>
      <li v-if="!part.has_symbol" class="no">
        No symbol. <button type="button" class="link" @click="draw">Have it drawn from the datasheet</button>
      </li>
      <li v-if="!part.has_footprint" class="no">No footprint</li>
      <li v-if="part.has_model">3D model found</li><li v-else class="no">No 3D model</li>
    </ul>
    <p v-for="warning in part.warnings" :key="warning" class="warning">{{ warning }}</p>
    <p v-if="part.kicad_footprint && !part.footprint_linked" class="quiet">
      KiCad has this package too: <span class="mono">{{ part.kicad_footprint }}</span>.
      <button type="button" class="link" :disabled="page.busy" @click="partsPage.chooseFootprint(part.kicad_footprint)">Use KiCad’s footprint</button>
    </p>

    <section v-if="page.othersFromFiles.length" class="others">
      <h3>From your other files</h3>
      <ul class="list">
        <li v-for="other in page.othersFromFiles" :key="other.id">
          <span class="what"><b>{{ other.name }}</b> <span class="quiet">{{ other.source }}</span></span>
          <button v-if="fills(other).length" type="button" :disabled="page.busy" @click="partsPage.takeFrom(other, fills(other))">Add its {{ fills(other).join(' and ') }}</button>
          <details v-else>
            <summary class="quiet">Take a drawing</summary>
            <span class="row">
              <button v-for="what in brings(other)" :key="what" type="button" :disabled="page.busy" @click="partsPage.takeFrom(other, [what])">Its {{ what }}</button>
            </span>
          </details>
        </li>
      </ul>
    </section>

    <dl>
      <template v-for="field in used" :key="field.name">
        <dt :title="field.about ? `Field ${field.name}` : undefined">{{ labelOf(field) }}</dt>
        <dd>
          <EditText :value="field.value" :label="labelOf(field)" :disabled="page.busy" @save="text => partsPage.setField(field.name, text)" />
          <a v-if="isLink(field.value)" :href="field.value" target="_blank" rel="noopener">Open</a>
          <button v-else-if="field.name === 'Datasheet' && !field.value" type="button" class="link" @click="findDatasheet">Have it found</button>
          <button v-if="!['Value', 'Datasheet', 'Description'].includes(field.name)" type="button" class="link out" :disabled="page.busy" @click="partsPage.useField(field.name, false)">Leave out</button>
        </dd>
      </template>
      <dt>Symbol</dt><dd class="mono">{{ part.symbol_from || 'none' }}</dd>
      <dt>Footprint</dt>
      <dd>
        <span class="mono">{{ part.footprint_from || 'none' }}</span>
        <label v-if="part.footprint_linked" class="option copy" title="The part stays complete when the library is not there">
          <input type="checkbox" :checked="part.copy_footprint" :disabled="page.busy" @change="partsPage.copyFootprint(($event.target as HTMLInputElement).checked)"> Copy it to the part
        </label>
      </dd>
      <template v-if="leftOut.length">
        <dt>Left out</dt>
        <dd>{{ count(leftOut.length, 'field') }} that new parts do not get <button type="button" class="link" @click="showLeftOut = !showLeftOut">{{ showLeftOut ? 'Hide' : 'Show' }}</button></dd>
      </template>
      <template v-for="field in showLeftOut ? leftOut : []" :key="`out-${field.name}`">
        <dt>{{ labelOf(field) }}</dt>
        <dd><span class="clip">{{ field.value }}</span> <button type="button" class="link" :disabled="page.busy" @click="partsPage.useField(field.name, true)">Use it</button></dd>
      </template>
    </dl>
    <form v-if="addsField" class="row" @submit.prevent="addField" @keydown.esc="addsField = false">
      <input v-model="newField.name" class="field" autofocus aria-label="Name of the field" placeholder="Name, such as Tolerance">
      <input v-model="newField.value" class="field" aria-label="Text of the field" placeholder="Text">
      <button :disabled="page.busy || !newField.name.trim()">Add</button>
      <button type="button" @click="addsField = false">Cancel</button>
    </form>
    <p v-else><button type="button" class="link" @click="addsField = true">Add a field</button></p>

    <details v-if="offer && Object.keys(offer.specs).length">
      <summary>What JLCPCB says about it</summary>
      <dl><template v-for="(value, name) in offer.specs" :key="name"><dt>{{ name }}</dt><dd>{{ value }}</dd></template></dl>
    </details>
  </div>
</template>

<style scoped>
.view-of {
  display: grid;
  align-content: start;
  grid-template-columns: minmax(0, 1fr);
  gap: 12px;
}
header {
  align-items: start;
}
.title {
  flex: 1;
  min-width: 0;
}
.from {
  flex: none;
  max-width: 45%;
  text-align: end;
  overflow-wrap: anywhere;
}
.views {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}
figure {
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: 8px;
}
figure > div {
  height: 156px;
}
figure img {
  display: block;
  width: 100%;
  height: 100%;
  padding: 8px;
  object-fit: contain;
}
.space {
  background: var(--raised);
}
.none {
  display: grid;
  place-items: center;
  height: 100%;
  padding: 8px;
  color: var(--muted);
  text-align: center;
}
.paper .none {
  color: #5c6370;
}
.copper .none {
  color: #a4abb8;
}
figcaption {
  display: flex;
  gap: 6px;
  align-items: center;
  height: 32px;
  padding: 0 8px;
  border-top: 1px solid var(--line);
  font-size: 12px;
}
.units {
  display: flex;
  gap: 4px;
  overflow-x: auto;
}
.units button {
  padding: 0 7px;
  font-size: 12px;
}
.units button[aria-pressed='true'] {
  border-color: var(--accent);
  color: var(--accent);
}
.checks {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 16px;
}
.checks li::before {
  content: '✓ ';
  color: var(--good);
  font-weight: 700;
}
.checks .no::before {
  content: '! ';
  color: var(--warn);
}
.others {
  display: grid;
  gap: 6px;
}
dl {
  display: grid;
  grid-template-columns: 176px minmax(0, 1fr);
  border-top: 1px solid var(--line);
}
dt,
dd {
  min-width: 0;
  padding: 5px 0;
  border-bottom: 1px solid var(--line);
}
dt {
  color: var(--muted);
}
dd {
  display: flex;
  gap: 10px;
  align-items: baseline;
}
dd > a,
dd > .link {
  flex: none;
}
dd.mono,
dd > .mono {
  overflow-wrap: anywhere;
}
.out {
  margin-inline-start: auto;
  color: var(--muted);
  opacity: 0;
}
dd:hover .out,
.out:focus-visible {
  opacity: 1;
}
.copy {
  margin-inline-start: auto;
  flex: none;
}
.clip {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
details dl {
  margin-top: 6px;
}
</style>
