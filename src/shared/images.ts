/** Pictures that the user adds to a message. */

/** Larger pictures are made smaller by the models themselves, but cost time to send. */
const LONGEST_SIDE = 1568;
export const MAX_IMAGES = 6;

/** The pictures in a paste or a drop. */
export function imageFiles(data: DataTransfer | null): File[] {
  return [...(data?.files ?? [])].filter(file => file.type.startsWith('image/'));
}

/** Read a picture as a `data:` URL of a size that models can use. */
export async function readImage(file: Blob): Promise<string> {
  const picture = await createImageBitmap(file).catch(() => null);
  if (!picture) throw new Error('This picture cannot be read. PNG and JPEG always work.');
  const scale = Math.min(1, LONGEST_SIDE / Math.max(picture.width, picture.height));
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(picture.width * scale));
  canvas.height = Math.max(1, Math.round(picture.height * scale));
  const context = canvas.getContext('2d')!;
  context.fillStyle = '#fff'; // a transparent drawing would turn black as JPEG
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.drawImage(picture, 0, 0, canvas.width, canvas.height);
  picture.close();
  const png = canvas.toDataURL('image/png');
  // Photographs are large as PNG, drawings are small and stay sharp.
  return png.length < 1_500_000 ? png : canvas.toDataURL('image/jpeg', 0.85);
}

/** Read pictures and add them to *known*, up to the limit. */
export async function addImages(known: string[], files: File[]): Promise<string[]> {
  if (known.length + files.length > MAX_IMAGES) throw new Error(`At most ${MAX_IMAGES} pictures fit into a message.`);
  return [...known, ...await Promise.all(files.map(readImage))];
}
