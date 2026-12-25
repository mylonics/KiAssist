<script setup lang="ts">
/** Curves in one chart.  Its values are read with the pointer or the arrow keys, or in a table. */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { decades, ticks, valueAt, written, type Chart } from '../../shared/curves';

const props = withDefaults(defineProps<{ chart: Chart; height?: number }>(), { height: 220 });

const area = ref<HTMLElement | null>(null);
const width = ref(480);
const observer = new ResizeObserver(([entry]) => { if (entry.contentRect.width) width.value = entry.contentRect.width; });
onMounted(() => observer.observe(area.value!));
onBeforeUnmount(() => observer.disconnect());

const lines = computed(() => props.chart.lines);
const xUnit = computed(() => (props.chart.frequency ? 'Hz' : 's'));
/** From where to where the values go. */
const across = computed(() => {
  const all = lines.value.flatMap(({ points }) => [points[0][0], points[points.length - 1][0]]);
  return [Math.min(...all), Math.max(...all)];
});
const up = computed(() => {
  let [low, high] = [Infinity, -Infinity];
  for (const { points } of lines.value) for (const [, value] of points) {
    if (value < low) low = value;
    if (value > high) high = value;
  }
  // A steady value is a straight line, not the last digits of the calculation.
  const room = Math.max((high - low) * 0.08, Math.max(Math.abs(low), Math.abs(high)) * 1e-5, 1e-15);
  return [low - room, high + room];
});

const xTicks = computed(() => {
  const [low, high] = across.value;
  const count = Math.max(2, Math.floor(width.value / 90));
  return props.chart.frequency ? decades(low, high, count) : ticks(low, high, count);
});
const yTicks = computed(() => ticks(up.value[0], up.value[1], Math.max(2, Math.floor(props.height / 45)), props.chart.unit));
const largest = ([low, high]: number[]) => Math.max(Math.abs(low), Math.abs(high));
const xText = (value: number, digits = 3) => written(value, xUnit.value, digits, props.chart.frequency ? value : largest(across.value));
/** As many digits as it takes to tell one tick from the next. */
const yDigits = computed(() => {
  const step = yTicks.value.length > 1 ? yTicks.value[1] - yTicks.value[0] : 1;
  return Math.min(9, Math.max(3, Math.ceil(Math.log10(largest(up.value) / step)) + 1));
});
const yText = (value: number, more = 0) => written(value, props.chart.unit, yDigits.value + more, largest(up.value));

/** The names stand at the ends of the lines too, where there is room for them. */
const atEnd = computed(() => {
  if (lines.value.length < 2 || width.value < 420 || lines.value.some(({ name }) => name.length > 14)) return [];
  const ends = lines.value.map(({ name, points }) => ({ name, y: yOf(points[points.length - 1][1]) }));
  const sorted = ends.map(({ y }) => y).sort((a, b) => a - b);
  return sorted.some((y, index) => index && y - sorted[index - 1] < 14) ? [] : ends;
});
const left = computed(() => 12 + 6.5 * Math.max(...yTicks.value.map(value => yText(value).length)));
const right = computed(() => width.value - (atEnd.value.length ? 12 + 7 * Math.max(...lines.value.map(({ name }) => name.length)) : 12));
const bottom = computed(() => props.height - 22);
const TOP = 8;

const share = (x: number) => {
  const [low, high] = across.value;
  return props.chart.frequency ? Math.log(x / low) / Math.log(high / low) : (x - low) / (high - low);
};
const xOf = (x: number) => left.value + share(x) * (right.value - left.value);
function yOf(y: number) {
  const [low, high] = up.value;
  return bottom.value - ((y - low) / (high - low)) * (bottom.value - TOP);
}
const paths = computed(() => lines.value.map(({ points }) => `M${points.map(([x, y]) => `${xOf(x).toFixed(1)} ${yOf(y).toFixed(1)}`).join('L')}`));

/** Where the user reads the values: 0 is the start and 1 the end. */
const reading = ref<number | null>(null);
const readAt = (at: number) => {
  const [low, high] = across.value;
  return props.chart.frequency ? low * (high / low) ** at : low + (high - low) * at;
};
const values = computed(() => {
  if (reading.value === null) return null;
  const x = readAt(reading.value);
  return { x, at: xOf(x), lines: lines.value.map(line => ({ name: line.name, value: valueAt(line, x) })) };
});
function point(event: PointerEvent) {
  const place = (event.clientX - area.value!.getBoundingClientRect().left - left.value) / (right.value - left.value);
  reading.value = Math.min(1, Math.max(0, place));
}
const STEPS: Record<string, number> = { ArrowLeft: -0.01, ArrowRight: 0.01, ArrowDown: -0.01, ArrowUp: 0.01, PageDown: -0.1, PageUp: 0.1, Home: -1, End: 1 };
function press(event: KeyboardEvent) {
  const step = STEPS[event.key];
  if (!step) return;
  event.preventDefault();
  reading.value = Math.min(1, Math.max(0, (reading.value ?? 0) + step * (event.shiftKey ? 10 : 1)));
}
const spoken = computed(() => (values.value
  ? `${xText(values.value.x, 4)}: ${values.value.lines.map(({ name, value }) => `${name} ${yText(value, 1)}`).join(', ')}` : 'Press the arrow keys to read values'));

const asTable = ref(false);
const rows = computed(() => {
  const [low, high] = across.value;
  return (props.chart.frequency
    ? decades(low / 10, high, 40).flatMap(decade => [1, 2, 5].map(factor => factor * decade)).filter(x => x >= low * 0.999 && x <= high * 1.001)
    : ticks(low, high, 12)).map(x => ({ x, values: lines.value.map(line => valueAt(line, x)) }));
});
const title = computed(() => {
  const [{ name }, another] = lines.value;
  if (another) return props.chart.title;
  const into = name.match(/^I\((.*)\)$/i);
  return `${props.chart.title} ${into ? `into ${into[1]}` : `of ${name}`}`;
});
</script>

<template>
  <figure class="chart">
    <header>
      <b>{{ title }}</b>
      <ul v-if="lines.length > 1" class="legend"><li v-for="({ name }, at) in lines" :key="name"><i :class="`curve-${at + 1}`" />{{ name }}</li></ul>
      <button type="button" class="link" :aria-pressed="asTable" @click="asTable = !asTable">{{ asTable ? 'Show the curves' : 'Show the numbers' }}</button>
    </header>
    <div v-show="!asTable" ref="area" class="plot" @pointermove="point" @pointerdown="point" @pointerleave="reading = null">
      <svg
        :width="width" :height="height" tabindex="0" role="slider" :aria-label="title" aria-valuemin="0" aria-valuemax="100"
        :aria-valuenow="Math.round((reading ?? 0) * 100)" :aria-valuetext="spoken" @keydown="press" @blur="reading = null"
      >
        <g v-for="tick in yTicks" :key="`y${tick}`">
          <line class="grid" :x1="left" :x2="right" :y1="yOf(tick)" :y2="yOf(tick)" />
          <text :x="left - 6" :y="yOf(tick) + 4" text-anchor="end">{{ yText(tick) }}</text>
        </g>
        <g v-for="tick in xTicks" :key="`x${tick}`">
          <line class="grid" :x1="xOf(tick)" :x2="xOf(tick)" :y1="TOP" :y2="bottom" />
          <text :x="xOf(tick)" :y="height - 6" :text-anchor="xOf(tick) > width - 24 ? 'end' : 'middle'">{{ xText(tick) }}</text>
        </g>
        <path v-for="(path, at) in paths" :key="at" :class="`curve-${at + 1}`" :d="path" />
        <text v-for="{ name, y } in atEnd" :key="name" class="name" :x="right + 6" :y="y + 4">{{ name }}</text>
        <template v-if="values">
          <line class="reading" :x1="values.at" :x2="values.at" :y1="TOP" :y2="bottom" />
          <circle v-for="({ name, value }, at) in values.lines" :key="name" :class="`curve-${at + 1}`" r="4" :cx="values.at" :cy="yOf(value)" />
        </template>
      </svg>
      <div v-if="values" class="values" aria-hidden="true" :style="values.at < width / 2 ? { left: `${values.at + 10}px` } : { right: `${width - values.at + 10}px` }">
        <p>{{ xText(values.x, 4) }}</p>
        <p v-for="({ name, value }, at) in values.lines" :key="name"><i :class="`curve-${at + 1}`" /><b>{{ yText(value, 1) }}</b> {{ name }}</p>
      </div>
    </div>
    <div v-if="asTable" class="numbers">
      <table>
        <thead><tr><th>{{ chart.frequency ? 'Frequency' : 'Time' }}</th><th v-for="{ name } in lines" :key="name">{{ name }}</th></tr></thead>
        <tbody><tr v-for="row in rows" :key="row.x"><td>{{ xText(row.x) }}</td><td v-for="(value, at) in row.values" :key="at">{{ yText(value, 1) }}</td></tr></tbody>
      </table>
    </div>
  </figure>
</template>

<style scoped>
.chart {
  --curve-1: #257de0;
  --curve-2: #f47230;
  --curve-3: #00b894;
  --curve-4: #f2a600;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 4px;
}
@media (prefers-color-scheme: dark) {
  .chart {
    --curve-1: #338ced;
    --curve-2: #e76624;
    --curve-3: #00a888;
    --curve-4: #d28e05;
  }
}
.curve-1 { --curve: var(--curve-1); }
.curve-2 { --curve: var(--curve-2); }
.curve-3 { --curve: var(--curve-3); }
.curve-4 { --curve: var(--curve-4); }
header,
.legend {
  display: flex;
  flex-wrap: wrap;
  gap: 2px 12px;
  align-items: baseline;
  overflow-wrap: anywhere;
}
header .link {
  margin-inline-start: auto;
  font-size: 12px;
}
.legend,
.values {
  font-size: 12px;
}
i {
  display: inline-block;
  width: 12px;
  height: 3px;
  margin-inline-end: 5px;
  border-radius: 2px;
  background: var(--curve);
  vertical-align: middle;
}
.plot {
  position: relative;
  touch-action: pan-y;
}
svg {
  display: block;
  max-width: 100%;
  border-radius: 4px;
}
text {
  fill: var(--muted);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}
.name {
  fill: var(--ink);
}
.grid {
  stroke: var(--line);
}
.reading {
  stroke: var(--muted);
}
path {
  fill: none;
  stroke: var(--curve);
  stroke-width: 2px;
  stroke-linejoin: round;
}
circle {
  fill: var(--curve);
  stroke: var(--bg);
  stroke-width: 2px;
}
.values {
  position: absolute;
  top: 12px;
  max-width: 60%;
  padding: 4px 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--bg);
  overflow-wrap: anywhere;
  pointer-events: none;
}
.values p:first-child {
  color: var(--muted);
}
.numbers {
  max-height: 260px;
  overflow: auto;
}
table {
  width: 100%;
  border-collapse: collapse;
  font-variant-numeric: tabular-nums;
}
th,
td {
  padding: 3px 8px;
  border-bottom: 1px solid var(--line);
  text-align: end;
}
th:first-child,
td:first-child {
  text-align: start;
}
</style>
