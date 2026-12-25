/** Times as people say them. */

/** How long something took, such as "2 min 14 s". */
export function lasting(milliseconds: number): string {
  const seconds = Math.round(milliseconds / 1000);
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return seconds % 60 ? `${minutes} min ${seconds % 60} s` : `${minutes} min`;
  return minutes % 60 ? `${Math.floor(minutes / 60)} h ${minutes % 60} min` : `${minutes / 60} h`;
}

/** The time of day of *seconds* since 1970, with the day if it is another one. */
export function clock(seconds: number): string {
  const time = new Date(seconds * 1000);
  if (time.toDateString() === new Date().toDateString()) return time.toLocaleTimeString(undefined, { timeStyle: 'short' });
  return time.toLocaleString(undefined, { weekday: 'short', day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' });
}
