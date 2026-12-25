/** What pages show: an object that says when it changed. */
export class Observable {
  private listeners = new Set<() => void>();
  private announced = false;

  subscribe(listener: () => void) {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  }

  protected changed() {
    if (this.announced) return;
    this.announced = true;
    queueMicrotask(() => {
      this.announced = false;
      this.listeners.forEach(listener => listener());
    });
  }
}
