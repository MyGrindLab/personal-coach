/** Mirrors the API's upload rules (§4 POST /uploads). The server re-checks both. */
export const UPLOAD_EXTENSIONS = [
  '.fit',
  '.gpx',
  '.tcx',
  '.csv',
  '.zip',
  '.pdf',
  '.png',
  '.jpg',
  '.jpeg',
  '.txt',
] as const;

/** Server default MAX_UPLOAD_MB. */
export const MAX_UPLOAD_MB = 200;

export type UploadCheckError = 'type' | 'size';

export function checkUpload(file: { name: string; size: number }): UploadCheckError | null {
  const name = file.name.toLowerCase();
  if (!UPLOAD_EXTENSIONS.some((ext) => name.endsWith(ext))) return 'type';
  if (file.size > MAX_UPLOAD_MB * 1024 * 1024) return 'size';
  return null;
}
