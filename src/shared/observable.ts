/** What pages show: an object that says when it changed. */
export class Observable {
  private version = 0;
  private listeners = new Set<() => void>();
  private announced = false;

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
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
