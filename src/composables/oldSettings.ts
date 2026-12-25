/** Settings that earlier versions kept in the window.  KiAssist itself has them now, for the dock as well. */
import type { NewPartSettings } from '../types/backend';
import { backend } from '../shared/backend';

const KEY = 'kiassist_settings';

interface Old {
  newPartsGo?: 'project' | 'library';
  defaultSymLib?: string;
  lastSymLib?: string;
  variantDefaultSymbols?: Record<string, { library: string; symbol: string }>;
}

export async function moveOldSettings() {
  const kept = localStorage.getItem(KEY);
  if (!kept) return;
  try {
    const old = JSON.parse(kept) as Old;
    const now = await backend.get_new_part_settings();
    const symbols = old.lastSymLib || old.defaultSymLib;
    const changes: Partial<Pick<NewPartSettings, 'goes' | 'symbols'>> = {
      ...(old.newPartsGo === 'library' ? { goes: 'library' } : {}),
      ...(symbols && !now.symbols ? { symbols } : {}),
    };
    if (Object.keys(changes).length) await backend.set_new_part_settings(changes);
    for (const [kind, one] of Object.entries(old.variantDefaultSymbols ?? {})) {
      const link = `${one.library}:${one.symbol}`; // KiAssist refuses one that is not there any more
      if (link !== now.simple[kind]) await backend.set_new_part_settings({ simple: { [kind]: link } });
    }
  } catch { /* they were not readable, so the usual ones stay */ }
  localStorage.removeItem(KEY);
}
