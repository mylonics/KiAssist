/** Whether KiAssist is connected to KiCad, shared by everything that shows it. */
import { computed, ref } from 'vue';
import { backend } from '../shared/backend';
import type { KiCadSetup } from '../types/backend';

const status = ref<KiCadSetup | null>(null);
const error = ref('');
const ready = computed(() => Boolean(status.value?.api_on && status.value.dock_added));

async function run(action: () => Promise<KiCadSetup>) {
  try {
    const result = await action();
    error.value = result.success ? '' : result.error ?? 'It did not work.';
    if (result.success) status.value = result;
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : String(reason);
  }
}

export function useKiCadSetup() {
  return {
    status, error, ready,
    check: () => run(() => backend.get_kicad_setup()),
    setUp: () => run(() => backend.set_up_kicad()),
    changeButton: (wanted: boolean) => run(() => backend.change_board_button(wanted)),
  };
}
