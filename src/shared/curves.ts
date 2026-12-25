/** Curves of a simulation, put together to charts. */
import type { Simulation } from '../types/backend';
import { backend } from './backend';

const known = new Map<string, Promise<Simulation | null>>();
/** The simulation that a step made, or null when it is not kept any more. */
export function simulationOf(id: string): Promise<Simulation | null> {
  let loading = known.get(id);
  if (!loading) {
    loading = backend.get_simulation(id).then(result => result.simulation ?? null);
    known.set(id, loading);
    loading.catch(() => known.delete(id));
  }
  return loading;
}

export interface Line {
  name: string;
  points: [x: number, y: number][];
}
export interface Chart {
  title: string;
  /** Of the values. */
  unit: string;
  /** Hertz on a logarithmic axis, or else seconds. */
  frequency: boolean;
  lines: Line[];
}

/** More lines than this in one chart are hard to tell apart. */
const TOGETHER = 4;

/** One chart for each unit, since a chart has one scale. */
export function chartsOf({ analysis, curves }: Simulation): Chart[] {
  const frequency = analysis === 'ac';
  const chart = (title: string, unit: string, names: string[], column = 1): Chart[] => (
    Array.from({ length: Math.ceil(names.length / TOGETHER) }, (_, index) => ({
      title, unit, frequency,
      lines: names.slice(index * TOGETHER, (index + 1) * TOGETHER).map(name => ({
        name, points: curves[name].map(point => [point[0], point[column]] as [number, number]),
      })),
    }))
  );
  const all = Object.keys(curves).filter(name => curves[name].length > 1);
  if (frequency) return [...chart('Level', 'dB', all), ...chart('Phase', '°', all, 2)];
  const isCurrent = (name: string) => /^I\(/i.test(name);
  return [...chart('Voltage', 'V', all.filter(name => !isCurrent(name))), ...chart('Current', 'A', all.filter(isCurrent))];
}

const PREFIXES: [number, string][] = [[1e9, 'G'], [1e6, 'M'], [1e3, 'k'], [1, ''], [1e-3, 'm'], [1e-6, 'µ'], [1e-9, 'n'], [1e-12, 'p']];

/** Write a value as people do: 1.59 kHz.  With *like* it has the prefix that this value would have. */
export function written(value: number, unit: string, digits = 3, like = value): string {
  if (unit === 'dB' || unit === '°') return `${Number(value.toPrecision(digits)) + 0}${unit === 'dB' ? ' dB' : '°'}`;
  const size = Math.abs(like);
  const [factor, prefix] = PREFIXES.find(([least]) => size >= least * 0.9995) ?? (size ? PREFIXES[PREFIXES.length - 1] : [1, '']);
  return `${Number((value / factor).toPrecision(digits)) + 0} ${prefix}${unit}`;
}

/** Round values from *low* to *high*, about *count* of them. */
export function ticks(low: number, high: number, count: number, unit = ''): number[] {
  const rough = (high - low) / count;
  const power = 10 ** Math.floor(Math.log10(rough));
  const steps = unit === '°' ? [1, 2, 5, 15, 30, 45, 90, 180, 360, 720] : [1, 2, 5, 10].map(factor => factor * power);
  const step = steps.find(one => one >= rough * 0.999) ?? 10 * power;
  const first = Math.ceil(low / step - 1e-9);
  return Array.from({ length: Math.floor(high / step + 1e-9) - first + 1 }, (_, index) => Number(((first + index) * step).toPrecision(12)));
}

/** Powers of ten from *low* to *high*, *count* at most. */
export function decades(low: number, high: number, count: number): number[] {
  const [first, last] = [Math.ceil(Math.log10(low) - 1e-9), Math.floor(Math.log10(high) + 1e-9)];
  const every = Math.max(1, Math.ceil((last - first + 1) / count));
  return Array.from({ length: Math.max(0, Math.floor((last - first) / every) + 1) }, (_, index) => 10 ** (first + index * every));
}

/** The value of a line at *x*, between its points. */
export function valueAt({ points }: Line, x: number): number {
  let [low, high] = [0, points.length - 1];
  while (high - low > 1) {
    const middle = (low + high) >> 1;
    if (points[middle][0] <= x) low = middle;
    else high = middle;
  }
  const [[x0, y0], [x1, y1]] = [points[low], points[high]];
  return x1 > x0 ? y0 + (y1 - y0) * Math.min(1, Math.max(0, (x - x0) / (x1 - x0))) : y1;
}
