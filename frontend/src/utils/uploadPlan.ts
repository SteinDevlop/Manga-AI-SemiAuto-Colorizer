/* Lógica pura de la subida de imágenes: orden natural, tandas y resumen.
 *
 * Nada aquí depende del nombre de los archivos para decidir si son válidos:
 * el servidor valida por contenido. El nombre solo sirve para ordenar y mostrar.
 */
import type { UploadFileResult, UploadImagesResponse } from "../api/client";

export const MAX_BATCH_FILES = 25;
export const MAX_BATCH_BYTES = 80 * 1024 * 1024;
export const MAX_FILE_BYTES = 50 * 1024 * 1024;
export const MAX_ARCHIVE_BYTES = 1024 * 1024 * 1024;

const ARCHIVE_EXT = /\.(zip|cbz)$/i;

export function isArchiveName(name: string): boolean {
  return ARCHIVE_EXT.test(name);
}

/** Comparación natural: `2.png` < `10.png`, sin distinguir mayúsculas. */
export function naturalCompare(a: string, b: string): number {
  return a.localeCompare(b, undefined, { numeric: true, sensitivity: "base" });
}

/** Ordena de forma natural conservando el orden de llegada en empates. */
export function sortFilesNatural<T extends { name: string }>(files: T[]): T[] {
  return files
    .map((f, i) => ({ f, i }))
    .sort((x, y) => naturalCompare(x.f.name, y.f.name) || x.i - y.i)
    .map((x) => x.f);
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

/** Aviso de tamaño por archivo (no valida formato). */
export function sizeProblem(file: { name: string; size: number }): string | null {
  const limit = isArchiveName(file.name) ? MAX_ARCHIVE_BYTES : MAX_FILE_BYTES;
  return file.size > limit ? `Supera el máximo de ${formatBytes(limit)}.` : null;
}

/** Agrupa en tandas (por cantidad y bytes) para no mandar todo en una sola petición. */
export function planBatches<T extends { size: number }>(
  files: T[],
  maxFiles = MAX_BATCH_FILES,
  maxBytes = MAX_BATCH_BYTES,
): T[][] {
  const batches: T[][] = [];
  let current: T[] = [];
  let bytes = 0;
  for (const f of files) {
    if (current.length && (current.length >= maxFiles || bytes + f.size > maxBytes)) {
      batches.push(current);
      current = [];
      bytes = 0;
    }
    current.push(f);
    bytes += f.size;
  }
  if (current.length) batches.push(current);
  return batches;
}

export type FileOutcome = {
  state: "done" | "skipped" | "error";
  message: string | null;
  stored: number;
  skipped: number;
  errors: number;
  /** Entradas de un ZIP que no se guardaron, con su motivo. */
  notes: Array<{ path: string; state: "skipped" | "error"; message: string }>;
};

const CODE_TEXT: Record<string, string> = {
  duplicate: "Ya existía en el proyecto",
  ignored_entry: "Entrada de sistema ignorada",
  not_an_image: "No es una imagen",
  invalid_image: "No es una imagen válida",
  unsupported_format: "Formato no permitido (use PNG, JPEG o WebP)",
  file_too_large: "Archivo demasiado grande",
  image_too_many_pixels: "Imagen con demasiados píxeles",
  encrypted_entry: "Entrada cifrada",
  nested_archive_not_supported: "ZIP dentro de ZIP no soportado",
  unsupported_archive: "Formato comprimido no soportado (use ZIP o CBZ)",
  invalid_archive: "ZIP dañado",
  too_many_entries: "El ZIP tiene demasiadas entradas",
  archive_bomb_suspected: "ZIP sospechoso (tamaño descomprimido excesivo)",
  single_image_required: "El modo Completo admite una sola imagen",
};

export function describeCode(code?: string, message?: string): string {
  return (code && CODE_TEXT[code]) || message || "Error desconocido";
}

/** Traduce el resultado de una tanda a un resultado por archivo (por índice). */
export function outcomesFromResponse(response: Pick<UploadImagesResponse, "results">): FileOutcome[] {
  return response.results.map((r: UploadFileResult) => {
    if (r.kind === "archive" && r.entries) {
      const stored = r.entries.filter((e) => e.status === "stored").length;
      const skipped = r.entries.filter((e) => e.status === "skipped").length;
      const errors = r.entries.filter((e) => e.status === "error").length;
      const notes = r.entries
        .filter((e) => e.status === "skipped" || e.status === "error")
        .map((e) => ({
          path: e.path,
          state: e.status as "skipped" | "error",
          message: describeCode(e.code, e.message),
        }));
      if (stored === 0 && skipped + errors === 0) {
        return { state: "error", message: "El ZIP no contiene archivos.", stored, skipped, errors, notes };
      }
      return {
        state: stored > 0 || (skipped > 0 && errors === 0) ? "done" : "error",
        message: stored === 0 && errors > 0 ? "Ninguna imagen válida en el ZIP." : null,
        stored,
        skipped,
        errors,
        notes,
      };
    }
    if (r.status === "stored") return { state: "done", message: null, stored: 1, skipped: 0, errors: 0, notes: [] };
    if (r.status === "skipped") {
      return { state: "skipped", message: describeCode(r.code, r.message), stored: 0, skipped: 1, errors: 0, notes: [] };
    }
    if (r.status === "error" && r.code) {
      return { state: "error", message: describeCode(r.code, r.message), stored: 0, skipped: 0, errors: 1, notes: [] };
    }
    return { state: "error", message: describeCode(r.code, r.message), stored: 0, skipped: 0, errors: 1, notes: [] };
  });
}

export function summarize(outcomes: Array<FileOutcome | null>) {
  let stored = 0;
  let skipped = 0;
  let errors = 0;
  for (const o of outcomes) {
    if (!o) continue;
    stored += o.stored;
    skipped += o.skipped;
    errors += o.errors;
  }
  return { stored, skipped, errors };
}
