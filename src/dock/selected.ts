/** The parts that are selected in KiCad, and what the design says about them. */
import { useEffect } from 'react';
import { parts, useParts } from './partsStore';
import { useDock } from './store';

/** The references of the parts that are selected in KiCad. */
export function useSelected(): string[] {
  const { selection } = useDock();
  const found = (selection?.items ?? []).filter(item => item.kind === 'symbol' || item.kind === 'footprint');
  return [...new Set(found.map(item => item.reference ?? ''))].filter(reference => reference && !reference.startsWith('#'));
}

/** The same, and `parts.selected` says more about them. */
export function useDescribed(): string[] {
  const { project } = useDock();
  const references = useSelected();
  useParts();
  const names = references.join(' ');
  useEffect(() => {
    const timer = setTimeout(() => void parts.look(names ? names.split(' ') : []), 250);
    return () => clearTimeout(timer);
  }, [names, project]);
  return references;
}

/** Why the design cannot be changed now, if there is a reason. */
export function hindrance(dock: ReturnType<typeof useDock>): string {
  if (!dock.project) return 'Open a project first.';
  if (dock.otherProject) return 'KiCad shows another project than KiAssist. Choose “Work on it” above first.';
  return '';
}
