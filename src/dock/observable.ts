import { useSyncExternalStore } from 'react';
import type { Observable } from '../shared/observable';

/** Render again whenever *store* changes. */
export function useObservable<T extends Observable>(store: T): T {
  useSyncExternalStore(store.subscribe, store.getVersion);
  return store;
}
