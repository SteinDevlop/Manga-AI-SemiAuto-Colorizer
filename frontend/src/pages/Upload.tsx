/* Etapa Upload dentro de un proyecto.
 *
 * Acepta imágenes con CUALQUIER nombre y archivos ZIP/CBZ (se extraen en el
 * servidor y cada imagen se encola una por una). La validación autoritativa
 * es la del servidor, que mira el contenido; aquí solo se avisa del tamaño.
 *
 * Por modo de procesamiento:
 *  - fast: varias imágenes y/o ZIP vía /images, en tandas con progreso real.
 *    Avanza directo a Colorización (cola).
 *  - complex: una imagen (o un ZIP con una sola imagen) vía /pages. Avanza a
 *    Análisis.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { api } from "../api/client";
import type { ProjectDetail } from "../components/ProjectLayout";
import {
  type FileOutcome,
  formatBytes,
  isArchiveName,
  naturalCompare,
  outcomesFromResponse,
  planBatches,
  sizeProblem,
  summarize,
} from "../utils/uploadPlan";

type UploadStatus = "idle" | "uploading" | "done" | "error";

type Row = {
  id: number;
  file: File;
  outcome: FileOutcome | null;
  error: string | null;
  uploading: boolean;
};

let rowSeq = 0;

export function Upload() {
  const { id: projectIdParam } = useParams<{ id: string }>();
  const projectId = projectIdParam ?? "";
  const navigate = useNavigate();
  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [rows, setRows] = useState<Row[]>([]);
  const [status, setStatus] = useState<UploadStatus>("idle");
  const [progress, setProgress] = useState(0);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [expanded, setExpanded] = useState<number | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    api
      .getProject(projectId)
      .then((p) => {
        if (cancelled) return;
        setProject(p);
        if (p.stage_progress.includes("upload")) setStatus("done");
      })
      .catch(() => {
        if (!cancelled) setUploadError("No se pudo cargar el proyecto.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
      abortRef.current?.abort();
    };
  }, [projectId]);

  const isFast = project?.processing_mode === "fast";
  const isUploadDone = status === "done" || project?.stage_progress.includes("upload");
  const nextLabel = isFast ? "Continuar a Colorización" : "Continuar a Análisis";
  const nextRoute = isFast ? `/projects/${projectId}/colorize` : `/projects/${projectId}/analysis`;
  const uploading = status === "uploading";

  const totals = useMemo(() => summarize(rows.map((r) => r.outcome)), [rows]);
  const pendingRows = rows.filter((r) => !(r.outcome && r.outcome.state !== "error"));

  const addFiles = (incoming: File[]) => {
    setUploadError(null);
    if (!incoming.length) return;
    if (!isFast && rows.length + incoming.length > 1) {
      setUploadError(
        "El modo Completo trabaja con una imagen por proyecto (también puede ser un ZIP con una sola imagen). Para subir varias, crea un proyecto en modo Rápido.",
      );
      return;
    }
    const added: Row[] = incoming.map((file) => ({
      id: ++rowSeq,
      file,
      outcome: null,
      error: sizeProblem(file),
      uploading: false,
    }));
    setRows((prev) =>
      isFast
        ? [...prev, ...added].sort((a, b) => naturalCompare(a.file.name, b.file.name) || a.id - b.id)
        : added,
    );
  };

  const removeRow = (id: number) => setRows((prev) => prev.filter((r) => r.id !== id));

  const markRows = (ids: Set<number>, patch: Partial<Row>) =>
    setRows((prev) => prev.map((r) => (ids.has(r.id) ? { ...r, ...patch } : r)));

  const cancel = () => abortRef.current?.abort();

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setUploadError(null);
    const toSend = rows.filter((r) => !(r.outcome && r.outcome.state !== "error") && !sizeProblem(r.file));
    if (!toSend.length) {
      setUploadError(rows.length ? "No hay archivos válidos por subir." : "Selecciona al menos un archivo.");
      return;
    }
    const controller = new AbortController();
    abortRef.current = controller;
    setStatus("uploading");
    setProgress(0);
    markRows(new Set(toSend.map((r) => r.id)), { outcome: null, error: null });

    try {
      if (isFast) {
        const totalBytes = toSend.reduce((s, r) => s + r.file.size, 0) || 1;
        let sentBytes = 0;
        for (const batch of planBatches(toSend.map((r) => ({ ...r, size: r.file.size })))) {
          const ids = new Set(batch.map((r) => r.id));
          const batchBytes = batch.reduce((s, r) => s + r.file.size, 0);
          markRows(ids, { uploading: true });
          try {
            const result = await api.uploadImages(
              projectId,
              batch.map((r) => r.file),
              {
                signal: controller.signal,
                onProgress: (f) => setProgress(Math.round(((sentBytes + f * batchBytes) / totalBytes) * 100)),
              },
            );
            const outcomes = outcomesFromResponse(result);
            setRows((prev) =>
              prev.map((r) => {
                const at = batch.findIndex((b) => b.id === r.id);
                return at >= 0 ? { ...r, uploading: false, outcome: outcomes[at] ?? null } : r;
              }),
            );
          } catch (err) {
            if (err instanceof DOMException && err.name === "AbortError") throw err;
            // Un error de la tanda (p. ej. 422: nada válido) se refleja en sus archivos.
            const cause = (err as Error & { cause?: { details?: { results?: any[] } } }).cause;
            const detailed = cause?.details?.results;
            if (Array.isArray(detailed)) {
              const outcomes = outcomesFromResponse({ results: detailed });
              setRows((prev) =>
                prev.map((r) => {
                  const at = batch.findIndex((b) => b.id === r.id);
                  return at >= 0 ? { ...r, uploading: false, outcome: outcomes[at] ?? null } : r;
                }),
              );
            } else {
              markRows(ids, {
                uploading: false,
                error: err instanceof Error ? err.message : "Error al subir.",
              });
              throw err;
            }
          }
          sentBytes += batchBytes;
          setProgress(Math.round((sentBytes / totalBytes) * 100));
        }
      } else {
        const row = toSend[0];
        markRows(new Set([row.id]), { uploading: true });
        const formData = new FormData();
        formData.append("file", row.file, row.file.name);
        formData.append("project_id", projectId);
        try {
          await api.uploadFile(formData);
        } catch (err) {
          markRows(new Set([row.id]), {
            uploading: false,
            outcome: {
              state: "error",
              message: err instanceof Error ? err.message : "Error al subir.",
              stored: 0,
              skipped: 0,
              errors: 1,
              notes: [],
            },
          });
          throw err;
        }
        markRows(new Set([row.id]), {
          uploading: false,
          outcome: { state: "done", message: null, stored: 1, skipped: 0, errors: 0, notes: [] },
        });
      }
      setProgress(100);
      setStatus("idle");
    } catch (err) {
      setStatus("error");
      if (err instanceof DOMException && err.name === "AbortError") {
        setUploadError("Subida cancelada. Las imágenes ya subidas se conservan; puedes continuar con el resto.");
      } else {
        setUploadError(err instanceof Error ? err.message : "Error al subir los archivos.");
      }
      return;
    } finally {
      abortRef.current = null;
    }
  };

  // Tras una subida sin errores se avanza solo; con errores se deja revisar.
  const finishedAll = rows.length > 0 && rows.every((r) => r.outcome !== null && !r.uploading);
  const hasAnyError = rows.some((r) => r.outcome?.state === "error" || (r.outcome?.errors ?? 0) > 0);
  const canContinue = finishedAll && totals.stored + totals.skipped > 0;

  const handleContinue = async () => {
    setUploadError(null);
    try {
      if (!project?.stage_progress.includes("upload")) {
        await api.transitionStage(projectId, "complete", "upload");
      }
      setStatus("done");
      navigate(nextRoute);
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : "No se pudo avanzar de etapa.");
    }
  };

  const autoAdvanced = useRef(false);
  useEffect(() => {
    if (canContinue && !hasAnyError && status === "idle" && !autoAdvanced.current) {
      autoAdvanced.current = true;
      void handleContinue();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [canContinue, hasAnyError, status]);

  if (loading) {
    return (
      <div style={{ padding: 40, textAlign: "center", color: "var(--ink-muted)" }}>Cargando proyecto…</div>
    );
  }

  if (isUploadDone && !rows.length) {
    return (
      <section className="screen is-active" id="screen-upload">
        <div className="page-head">
          <div>
            <span className="eyebrow">1. Subida</span>
            <h1 className="h1">Subida completada</h1>
            <p style={{ color: "var(--ink-muted)", marginTop: 6 }}>
              Los archivos ya fueron subidos y la etapa Upload está cumplida.
            </p>
          </div>
          <button type="button" className="btn-vermilion" onClick={() => navigate(nextRoute)}>
            {nextLabel}
          </button>
        </div>
      </section>
    );
  }

  const stateBadge = (r: Row) => {
    if (r.uploading) return { text: "Subiendo…", bg: "var(--border)", color: "var(--ink-muted)" };
    if (r.error) return { text: "Error", bg: "#fdecea", color: "#c0392b" };
    if (!r.outcome) return { text: "Pendiente", bg: "var(--border)", color: "var(--ink-muted)" };
    if (r.outcome.state === "error") return { text: "Error", bg: "#fdecea", color: "#c0392b" };
    if (r.outcome.state === "skipped") return { text: "Omitida", bg: "#fff8e1", color: "#8a6d00" };
    return { text: "Listo", bg: "#e8f5e9", color: "#2e7d32" };
  };

  return (
    <section className="screen is-active" id="screen-upload">
      <div className="page-head">
        <div>
          <span className="eyebrow">1. Subida</span>
          <h1 className="h1">Sube las imágenes del proyecto</h1>
          <p style={{ color: "var(--ink-muted)", marginTop: 6 }}>
            {isFast
              ? "Arrastra imágenes (cualquier nombre: 1.png, hola.webp…) o un ZIP/CBZ con el capítulo. Se ordenan de forma natural (2 antes de 10) y se encolan una por una. El modo Rápido salta el Análisis."
              : "Selecciona la imagen original en blanco y negro (o un ZIP con una sola imagen). Se generará una miniatura como portada del proyecto."}
          </p>
        </div>
      </div>

      {uploadError && (
        <div className="alert alert-error" role="alert">
          {uploadError}
          <button
            type="button"
            onClick={() => setUploadError(null)}
            aria-label="Cerrar aviso"
            style={{ marginLeft: 10, background: "none", border: "none", color: "inherit", cursor: "pointer" }}
          >
            ×
          </button>
        </div>
      )}

      <form
        className="form"
        onSubmit={handleSubmit}
        style={{ display: "flex", flexDirection: "column", gap: 14, maxWidth: 760 }}
      >
        <div
          onDragOver={(e) => {
            e.preventDefault();
            if (!uploading) setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            if (!uploading) addFiles(Array.from(e.dataTransfer.files));
          }}
          style={{
            border: `2px dashed ${dragging ? "var(--vermilion, #e34234)" : "var(--border)"}`,
            borderRadius: 10,
            padding: 24,
            textAlign: "center",
            background: dragging ? "rgba(227,66,52,.06)" : "var(--surface)",
            transition: "all .15s",
          }}
        >
          <label htmlFor="project-files" style={{ display: "block", fontWeight: 600, marginBottom: 8 }}>
            {isFast ? "Imágenes o ZIP" : "Imagen original o ZIP"}
          </label>
          <p style={{ margin: "0 0 10px", color: "var(--ink-muted)", fontSize: "0.85rem" }}>
            Arrastra aquí o elige archivos. Se aceptan PNG, JPEG, WebP y ZIP/CBZ.
          </p>
          <input
            ref={inputRef}
            id="project-files"
            type="file"
            accept="image/*,.zip,.cbz,.webp,application/zip,application/x-zip-compressed"
            multiple={isFast}
            onChange={(e) => {
              addFiles(Array.from(e.target.files ?? []));
              e.target.value = "";
            }}
            disabled={uploading}
          />
        </div>

        {rows.length > 0 && (
          <div>
            <div style={{ fontSize: "0.82rem", color: "var(--ink-muted)", marginBottom: 6 }}>
              {rows.length} archivo(s) · {formatBytes(rows.reduce((s, r) => s + r.file.size, 0))}
              {totals.stored + totals.skipped + totals.errors > 0 &&
                ` · ${totals.stored} subida(s), ${totals.skipped} omitida(s), ${totals.errors} con error`}
            </div>
            <ul
              style={{
                listStyle: "none",
                margin: 0,
                padding: 0,
                border: "1px solid var(--border)",
                borderRadius: 6,
                overflow: "hidden",
                maxHeight: 380,
                overflowY: "auto",
              }}
            >
              {rows.map((r) => {
                const badge = stateBadge(r);
                const message = r.error ?? r.outcome?.message ?? null;
                const notes = r.outcome?.notes ?? [];
                return (
                  <li
                    key={r.id}
                    style={{ borderBottom: "1px solid var(--border)", background: badge.text === "Error" ? "#fdecea" : "var(--surface)" }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 10, padding: "8px 12px" }}>
                      <span style={{ flex: 1, fontSize: "0.82rem", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={r.file.name}>
                        {isArchiveName(r.file.name) ? "📦 " : ""}
                        {r.file.name}
                        <span style={{ color: "var(--ink-muted)" }}> · {formatBytes(r.file.size)}</span>
                        {isArchiveName(r.file.name) && !r.outcome && (
                          <span style={{ color: "var(--ink-muted)" }}> · se extraerá al subir</span>
                        )}
                        {r.outcome && isArchiveName(r.file.name) && (
                          <span style={{ color: "var(--ink-muted)" }}>
                            {" "}· {r.outcome.stored} imagen(es)
                            {r.outcome.skipped ? `, ${r.outcome.skipped} omitida(s)` : ""}
                            {r.outcome.errors ? `, ${r.outcome.errors} con error` : ""}
                          </span>
                        )}
                      </span>
                      <span style={{ fontSize: "0.75rem", padding: "2px 6px", borderRadius: 3, background: badge.bg, color: badge.color }}>
                        {badge.text}
                      </span>
                      {notes.length > 0 && (
                        <button
                          type="button"
                          className="btn btn-outline"
                          style={{ fontSize: "0.7rem", padding: "2px 8px" }}
                          onClick={() => setExpanded(expanded === r.id ? null : r.id)}
                          aria-expanded={expanded === r.id}
                        >
                          Detalle
                        </button>
                      )}
                      {!uploading && !(r.outcome && r.outcome.state !== "error") && (
                        <button
                          type="button"
                          onClick={() => removeRow(r.id)}
                          style={{ background: "none", border: "none", color: "var(--ink-muted)", cursor: "pointer", fontSize: "0.9rem" }}
                          title="Quitar archivo"
                          aria-label={`Quitar ${r.file.name}`}
                        >
                          ×
                        </button>
                      )}
                    </div>
                    {message && (
                      <div style={{ padding: "0 12px 8px", fontSize: "0.75rem", color: badge.text === "Error" ? "#c0392b" : "var(--ink-muted)" }}>
                        {message}
                      </div>
                    )}
                    {expanded === r.id && notes.length > 0 && (
                      <ul style={{ margin: 0, padding: "0 12px 10px 28px", fontSize: "0.75rem", color: "var(--ink-muted)", maxHeight: 160, overflowY: "auto" }}>
                        {notes.map((n, i) => (
                          <li key={`${n.path}-${i}`}>
                            <code>{n.path}</code> — {n.state === "error" ? "Error: " : ""}
                            {n.message}
                          </li>
                        ))}
                      </ul>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        )}

        <div className="form-field">
          <span style={{ display: "block", fontWeight: 600, marginBottom: 6 }}>Proyecto</span>
          <div
            id="project-display"
            style={{ display: "flex", alignItems: "center", gap: 10, padding: "9px 14px", border: "1px solid var(--border)", borderRadius: 6, background: "var(--surface)", fontFamily: "var(--font-mono)", fontSize: "0.85rem" }}
          >
            {project?.nombre ?? projectId}
          </div>
        </div>

        {uploading && (
          <div className="form-field">
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: "0.8rem", color: "var(--ink-muted)", marginBottom: 4 }}>
              <span>{isFast ? "Subiendo…" : "Subiendo y validando…"}</span>
              {isFast && <span>{progress}%</span>}
            </div>
            <div
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={isFast ? progress : undefined}
              aria-label="Progreso de subida"
              style={{ height: 6, background: "var(--border)", borderRadius: 3, overflow: "hidden" }}
            >
              <div style={{ width: isFast ? `${progress}%` : "40%", height: "100%", background: "var(--vermilion)", transition: "width .2s" }} />
            </div>
          </div>
        )}

        <div className="form-actions" style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
          <button type="submit" disabled={uploading || !pendingRows.length}>
            {uploading
              ? "Subiendo…"
              : hasAnyError && pendingRows.length
                ? "Reintentar los que fallaron"
                : `Subir ${isFast ? "archivos" : "imagen"}`}
          </button>
          {uploading && (
            <button type="button" className="btn btn-outline" onClick={cancel}>
              Cancelar
            </button>
          )}
          <button
            type="button"
            className="btn btn-outline"
            onClick={() => {
              setRows([]);
              setUploadError(null);
              setProgress(0);
            }}
            disabled={uploading || !rows.length}
          >
            Limpiar lista
          </button>
          {canContinue && (hasAnyError || status === "error") && (
            <button type="button" className="btn-vermilion" onClick={handleContinue}>
              {nextLabel}
            </button>
          )}
        </div>
        {hasAnyError && (
          <p style={{ margin: 0, fontSize: "0.8rem", color: "var(--ink-muted)" }}>
            Algunos archivos fallaron; revisa el motivo en cada fila. Puedes continuar con lo que sí se subió o reintentar.
          </p>
        )}
      </form>
    </section>
  );
}
