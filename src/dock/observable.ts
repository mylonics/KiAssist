/** What pages show: an object that says when it changed. */
import { useSyncExternalStore } from 'react';

export class Observable {
  private version = 0;
  private listeners = new Set<() => void>();
  private announced = false;

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getVersion = () => this.version;

  protected changed() {
    if (this.announced) return;
    this.announced = true;
    queueMicrotask(() => {
      this.announced = false;
      this.version += 1;
      this.listeners.forEach(listener => listener());
    });
  }
}

/** Render again whenever *store* changes. */
export function useObservable<T extends Observable>(store: T): T {
  useSyncExternalStore(store.subscribe, store.getVersion);
  return store;
}
