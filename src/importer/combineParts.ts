/**
 * Decide what happens when a part is imported while another one is open.
 *
 * Parts are combined without asking only when they are the same part.  Mixing
 * the symbol of one part with the footprint of another gives a wrong board.
 */
import type { ImportedComponent, ImportedFields } from '../types/importer';

const normalize = (value: string) => value.trim().toUpperCase().replace(/\s+/g, '');

const IDENTITY_FIELDS = ['mpn', 'lcsc_pn', 'digikey_pn', 'mouser_pn'] as const;

/** True when both imports name the same part and no part number differs. */
export function isSamePart(a: ImportedComponent, b: ImportedComponent): boolean {
  let matched = false;
  for (const field of IDENTITY_FIELDS) {
    const left = normalize(a.fields[field] || '');
    const right = normalize(b.fields[field] || '');
    if (!left || !right) continue;
    if (left !== right) return false;
    matched = true;
  }
  if (matched) return true;
  // No part number on both sides to compare: go by the name.
  const left = normalize(a.fields.mpn || a.name || '');
  return left !== '' && left === normalize(b.fields.mpn || b.name || '');
}

/** What a part brings along, for telling the user. */
export function partContents(part: ImportedComponent): string[] {
  const contents: string[] = [];
  if (part.symbol_sexpr) contents.push('symbol');
  if (part.footprint_sexpr) contents.push('footprint');
  if (part.step_data || part.model_paths?.length) contents.push('3D model');
  return contents;
}

export function partLabel(part: ImportedComponent): string {
  return part.fields.mpn || part.name || 'Unnamed part';
}

/**
 * Add the files of `added` to `open`.
 *
 * The open part stays the part it is: its name and details are kept, and only
 * empty ones are filled in.  Files that `added` brings replace those of `open`.
 */
export function combineParts(open: ImportedComponent, added: ImportedComponent): ImportedComponent {
  const fields: ImportedFields = { ...open.fields, extra: { ...added.fields.extra, ...open.fields.extra } };
  for (const key of Object.keys(added.fields) as (keyof ImportedFields)[]) {
    if (key !== 'extra' && !fields[key]) fields[key] = added.fields[key];
  }
  for (const [key, value] of Object.entries(added.fields.extra ?? {})) {
    if (!fields.extra[key]) fields.extra[key] = value;
  }

  const combined: ImportedComponent = { ...open, fields };
  if (added.symbol_sexpr) {
    combined.symbol_sexpr = added.symbol_sexpr;
    combined.symbol_path = added.symbol_path;
  }
  if (added.footprint_sexpr) {
    combined.footprint_sexpr = added.footprint_sexpr;
    combined.footprint_path = added.footprint_path;
    // The link has to follow the footprint it names.
    fields.footprint = added.fields.footprint;
    fields.package = added.fields.package || fields.package;
  }
  if (added.step_data || added.model_paths?.length) {
    combined.step_data = added.step_data;
    combined.model_paths = [...(added.model_paths ?? [])];
  }
  if (added.source_info && added.source_info !== open.source_info) {
    combined.source_info = [open.source_info, added.source_info].filter(Boolean).join(' + ');
  }
  return combined;
}
