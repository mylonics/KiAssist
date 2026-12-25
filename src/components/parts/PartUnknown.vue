<script setup lang="ts">
/** No source has the part.  Three ways to go on. */
import { useObserved } from '../../composables/useObserved';
import { partsPage } from '../../composables/usePartsPage';
import { useWindow } from '../../composables/useWindow';

const emit = defineEmits<{ file: [] }>();
const page = useObserved(partsPage);
const { ask } = useWindow();

const draw = () => ask(`Draw a symbol for ${page.value.unknown} from its datasheet: find the maker’s datasheet, read the pin table, and use the footprint in KiCad’s libraries that fits its package. I look at it before it is saved.`, `Draw a symbol for ${page.value.unknown} from its datasheet`);
const describe = () => ask(`No source has the part ${page.value.unknown}. Ask me what it has to do, then find a part that fits and can be bought.`);
</script>

<template>
  <div class="unknown">
    <h2>No source has {{ page.unknown }}</h2>
    <p class="quiet">
      Looked in this design, your libraries, KiCad’s libraries, JLCPCB, EasyEDA and Octopart. Check the number, or go on in one of these ways.
    </p>
    <ul class="list">
      <li>
        <span class="what"><b>Drop a CAD file</b><br><span class="quiet">A ZIP from the maker or from a CAD site{{ page.sites.length ? ', see the links on the left' : '' }}</span></span>
        <button type="button" @click="emit('file')">Choose a file…</button>
      </li>
      <li>
        <span class="what"><b>Draw it from its datasheet</b><br><span class="quiet">The assistant reads the pin table and draws a symbol. You check it before it is saved</span></span>
        <button type="button" @click="draw">Start</button>
      </li>
      <li>
        <span class="what"><b>Describe what it has to do</b><br><span class="quiet">The assistant looks for a part that fits</span></span>
        <button type="button" @click="describe">Ask</button>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.unknown {
  display: grid;
  gap: 12px;
  max-width: 680px;
  padding-top: 24px;
}
</style>
