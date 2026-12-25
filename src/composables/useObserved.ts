import { onScopeDispose, shallowRef, triggerRef, type ShallowRef } from 'vue';
import type { Observable } from '../shared/observable';

/** Render again whenever *store* changes. */
export function useObserved<T extends Observable>(store: T): ShallowRef<T> {
  const seen = shallowRef(store) as ShallowRef<T>;
  onScopeDispose(store.subscribe(() => triggerRef(seen)));
  return seen;
}
