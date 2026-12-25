/** Files that the user adds to a message, besides pictures. */
import type { Added } from '../types/backend';
import { backend } from './backend';

export const MAX_ADDED = 8;
const MAX_BYTES = 50_000_000;

/** The files in a paste or a drop.  Cells that are copied from a table come as text and as a picture of it, and are pasted as text. */
export function filesOf(data: DataTransfer | null): File[] {
  const files = [...(data?.files ?? [])];
  const text = data?.getData('text/plain').trim();
  const isCopyOfText = Boolean(text) && files.every(file => file.type.startsWith('image/') && file.name !== text);
  return isCopyOfText ? [] : files;
}

const read = (file: File) => new Promise<string>((done, failed) => {
  const reader = new FileReader();
  reader.onload = () => done(reader.result as string);
  reader.onerror = () => failed(new Error(`${file.name} could not be read. A folder cannot be added.`));
  reader.readAsDataURL(file);
});

/** Give *file* to the backend, which keeps it and says what the assistant gets of it. */
export async function addFile(file: File): Promise<Added> {
  if (file.size > MAX_BYTES) throw new Error(`${file.name} is too large. 50 MB is the limit.`);
  const { added, error } = await backend.add_file(file.name, await read(file));
  if (!added) throw new Error(error || `${file.name} could not be added.`);
  return added;
}
