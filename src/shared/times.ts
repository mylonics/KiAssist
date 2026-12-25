/** Times as people say them. */

/** How long something took, such as "2 min 14 s". */
export function lasting(milliseconds: number): string {
  const seconds = Math.round(milliseconds / 1000);
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return seconds % 60 ? `${minutes} min ${seconds % 60} s` : `${minutes} min`;
  return minutes % 60 ? `${Math.floor(minutes / 60)} h ${minutes % 60} min` : `${minutes / 60} h`;
}

/** When something was, as short as it can be said: "4 min ago", "Yesterday", "12 Dec". */
export function ago(when: string, now = Date.now()): string {
  const time = new Date(when);
  const minutes = Math.floor((now - time.getTime()) / 60_000);
  if (minutes < 1) return 'Just now';
  if (minutes < 60) return `${minutes} min ago`;
  const today = new Date(now);
  if (time.toDateString() === today.toDateString()) return `${Math.floor(minutes / 60)} h ago`;
  const days = Math.round((new Date(today).setHours(0, 0, 0, 0) - new Date(time).setHours(0, 0, 0, 0)) / 86_400_000);
  if (days === 1) return 'Yesterday';
  if (days < 7) return time.toLocaleDateString(undefined, { weekday: 'long' });
  const sameYear = time.getFullYear() === today.getFullYear();
  return time.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: sameYear ? undefined : 'numeric' });
}

/** The time of day of *seconds* since 1970, with the day if it is another one. */
export function clock(seconds: number): string {
  const time = new Date(seconds * 1000);
  if (time.toDateString() === new Date().toDateString()) return time.toLocaleTimeString(undefined, { timeStyle: 'short' });
  return time.toLocaleString(undefined, { weekday: 'short', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' });
}
