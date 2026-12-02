/* Etapa Upload dentro de un proyecto.
 *
 * Selecciona y sube una o varias imágenes originales del proyecto, genera
 * las miniaturas de portada (backend), registra cada imagen con su posición
 * de ordenación persistida y estado "pending". Upload no es retornable:
 * una vez completada no se puede volver a subir para ese proyecto.
 *
 * Comportamiento por modo de procesamiento:
 *  - complex: subida de archivo único vía endpoint legacy (/pages/upload),
 *    crea un Page y avanza a Análisis.
 *  - fast: subida multi-archivo vía endpoint /images, crea registros Image,
 *    salta el Análisis y avanza directamente a Colorización.
 */
import { useEffect, useState } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { api } from "../api/client";
import type { ProjectDetail } from "../components/ProjectLayout";

const ACCEPTED_MIME_TYPES = ["image/png", "image/jpeg", "image/webp"];
const MAX_UPLOAD_BYTES = 50 * 1024 * 1024; // 50 MB

type UploadStatus = "idle" | "uploading" | "done" | "error";

type FileResult = {
  file: File;
  status: "idle" | "uploading" | "done" | "error";
  error: string | null;
};

export function Upload() {
  const { id: projectIdParam } = useParams<{ id: string }>();
  const projectId = projectIdParam ?? "";
  const navigate = useNavigate();
  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [files, setFiles] = useState<File[]>([]);
  const [fileResults, setFileResults] = useState<FileResult[]>([]);
  const [status, setStatus] = useState<UploadStatus>("idle");
  const [progress, setProgress] = useState(0);
  const [uploadError, setUploadError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    api.getProject(projectId)
      .then((p) => {
        if (!cancelled) {
          setProject(p);
          // Si Upload ya está completada, no permite volver a subir.
          if (p.stage_progress.includes("upload")) {
            setStatus("done");
          }
        }
      })
      .catch(() => {
        if (!cancelled) setUploadError("No se pudo cargar el proyecto.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => { cancelled = true; };
  }, [projectId]);

  const isUploadDone = status === "done" || (project?.stage_progress.includes("upload"));
  const isFast = project?.processing_mode === "fast";

  // Validar archivos al seleccionarlos.
  const handleFileChange = (event: React.ChangeEvent<HTMLInputElement>) => {
    setUploadError(null);
    const selected = Array.from(event.target.files ?? []);
    if (!selected.length) {
      setFiles([]);
      setFileResults([]);
      return;
    }

    // Modo complex: solo un archivo.
    if (!isFast && selected.length > 1) {
      setUploadError("El modo complejo solo admite una imagen por proyecto.");
      setFiles([]);
      setFileResults([]);
      return;
    }

    const invalid: File[] = [];
    const valid: File[] = [];

    for (const f of selected) {
      if (!ACCEPTED_MIME_TYPES.includes(f.type)) {
        invalid.push(f);
      } else if (f.size > MAX_UPLOAD_BYTES) {
        invalid.push(f);
      } else {
        valid.push(f);
      }
    }

    if (invalid.length) {
      const names = invalid.map((f) => f.name).join(", ");
      setUploadError(
        `Archivos no válidos (tipo o tamaño): ${names}. Use PNG/JPEG/WebP de hasta 50 MB.`,
      );
    }

    setFiles(valid);
    setFileResults(
      valid.map((f) => ({ file: f, status: "idle" as const, error: null })),
    );
  };

  const handleRemoveFile = (index: number) => {
    setFiles((prev) => prev.filter((_, i) => i !== index));
    setFileResults((prev) => prev.filter((_, i) => i !== index));
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setUploadError(null);
    setProgress(0);
    if (!files.length) {
      setUploadError("Selecciona al menos una imagen para subir.");
      return;
    }

    setStatus("uploading");
    setFileResults(
      files.map((f) => ({ file: f, status: "uploading" as const, error: null })),
    );

    // Indicador de progreso simulado durante la subida.
    let t = 0;
    const iv = setInterval(() => {
      t = Math.min(t + 10, 90);
      setProgress(t);
    }, 100);

    try {
      if (isFast) {
        // --- Modo fast: subida multi-archivo vía /images (crea registros Image) ---
        const result = await api.uploadImages(projectId, files);
        setProgress(100);

        const storedByName = new Map(
          result.stored.map((s) => [s.nombre_archivo_original, s]),
        );
        const errorsByName = new Map(
          result.errors.map((e) => [e.filename, e.message]),
        );

        setFileResults((prev) =>
          prev.map((fr) => {
            const stored = storedByName.get(fr.file.name);
            if (stored) {
              return { ...fr, status: "done" as const };
            }
            const err = errorsByName.get(fr.file.name);
            return {
              ...fr,
              status: "error" as const,
              error: err || "Error desconocido al subir.",
            };
          }),
        );

        if (result.stored_count > 0) {
          await api.transitionStage(projectId, "complete", "upload");
          setStatus("done");
          // Fast salta el Análisis: ir directamente a Colorización.
          navigate(`/projects/${projectId}/colorize`);
        } else {
          setStatus("error");
          setUploadError("No se pudo subir ninguna imagen.");
        }
      } else {
        // --- Modo complex: archivo único vía endpoint legacy /pages/upload ---
        const file = files[0];
        const formData = new FormData();
        formData.append("file", file);
        formData.append("project_id", projectId);

        await api.uploadFile(formData);
        setProgress(100);

        setFileResults((prev) =>
          prev.map((fr) => ({ ...fr, status: "done" as const })),
        );

        await api.transitionStage(projectId, "complete", "upload");
        setStatus("done");
        navigate(`/projects/${projectId}/analysis`);
      }
    } catch (err) {
      setStatus("error");
      setFileResults((prev) =>
        prev.map((fr) => ({ ...fr, status: "error" as const, error: err instanceof Error ? err.message : "Error al subir." })),
      );
      setUploadError(
        err instanceof Error ? err.message : "Error al subir las imágenes.",
      );
    } finally {
      clearInterval(iv);
      setProgress(0);
    }
  };

  const maxSizeMB = MAX_UPLOAD_BYTES / (1024 * 1024);
  const nextLabel = isFast ? "Continuar a Colorización" : "Continuar a Análisis";
  const nextRoute = isFast ? `/projects/${projectId}/colorize` : `/projects/${projectId}/analysis`;

  if (loading) {
    return (
      <div style={{ padding: 40, textAlign: "center", color: "var(--ink-muted)" }}>
        Cargando proyecto…
      </div>
    );
  }

  // Upload ya completada para este proyecto.
  if (isUploadDone && !files.length) {
    return (
      <section className="screen is-active" id="screen-upload">
        <div className="page-head">
          <div>
            <span className="eyebrow">1. Subida</span>
            <h1 className="h1">Subida completada</h1>
            <p style={{ color: "var(--ink-muted)", marginTop: 6 }}>
              Las imágenes ya fueron subidas y la etapa Upload está cumplida.
            </p>
          </div>
          <button
            type="button"
            className="btn-vermilion"
            onClick={() => navigate(nextRoute)}
          >
            {nextLabel}
          </button>
        </div>
      </section>
    );
  }

  return (
    <section className="screen is-active" id="screen-upload">
      <div className="page-head">
        <div>
          <span className="eyebrow">1. Subida</span>
          <h1 className="h1">Sube las imágenes del proyecto</h1>
          <p style={{ color: "var(--ink-muted)", marginTop: 6 }}>
            {isFast
              ? "Selecciona una o varias imágenes en blanco y negro. Se procesarán en orden numérico natural (2.png antes de 10.png). El modo Fast salta el Análisis y va directo a Colorización."
              : "Selecciona la imagen original en blanco y negro. Se generará una miniatura como portada del proyecto."}
          </p>
        </div>
      </div>

      {uploadError && (
        <div className="alert alert-error" role="alert">
          {uploadError}
          <button
            type="button"
            onClick={() => setUploadError(null)}
            style={{ marginLeft: 10, background: "none", border: "none", color: "inherit", cursor: "pointer" }}
          >
            ×
          </button>
        </div>
      )}

      <form className="form" onSubmit={handleSubmit} style={{ display: "flex", flexDirection: "column", gap: 14, maxWidth: 700 }}>
        <div className="form-field">
          <label htmlFor="project-files" style={{ display: "block", fontWeight: 600, marginBottom: 6 }}>
            Imágenes originales
          </label>
          <input
            id="project-files"
            type="file"
            accept="image/png,image/jpeg,image/webp"
            multiple={isFast}
            onChange={handleFileChange}
            disabled={status === "uploading"}
          />
          {files.length > 0 && (
            <div style={{ marginTop: 8, fontSize: "0.82rem", color: "var(--ink-muted)" }}>
              {files.length} archivo(s) seleccionado(s) ·
              {(files.reduce((s, f) => s + f.size, 0) / 1024 / 1024).toFixed(2)} MB
              {!isFast && " (modo complejo: un solo archivo)"}
            </div>
          )}
          {fileResults.length > 0 && (
            <div style={{ marginTop: 8, border: "1px solid var(--border)", borderRadius: 6, overflow: "hidden" }}>
              {fileResults.map((fr, i) => (
                <div
                  key={i}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    gap: 10,
                    padding: "8px 12px",
                    borderBottom: i < fileResults.length - 1 ? "1px solid var(--border)" : "none",
                    background: fr.status === "error" ? "#fdecea" : "var(--surface)",
                  }}
                >
                  <span style={{ flex: 1, fontSize: "0.82rem" }}>{fr.file.name}</span>
                  <span
                    style={{
                      fontSize: "0.75rem",
                      padding: "2px 6px",
                      borderRadius: 3,
                      background:
                        fr.status === "done"
                          ? "#e8f5e9"
                          : fr.status === "error"
                          ? "#fdecea"
                          : "var(--border)",
                      color:
                        fr.status === "done"
                          ? "#2e7d32"
                          : fr.status === "error"
                          ? "#c0392b"
                          : "var(--ink-muted)",
                    }}
                  >
                    {fr.status === "done" ? "Listo" : fr.status === "error" ? "Error" : "Pendiente"}
                  </span>
                  {fr.error && (
                    <span style={{ fontSize: "0.75rem", color: "#c0392b", marginLeft: 8 }}>{fr.error}</span>
                  )}
                  <button
                    type="button"
                    onClick={() => handleRemoveFile(i)}
                    style={{ background: "none", border: "none", color: "var(--ink-muted)", cursor: "pointer", fontSize: "0.8rem" }}
                    title="Quitar archivo"
                  >
                    ×
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="form-field">
          <label htmlFor="project-display" style={{ display: "block", fontWeight: 600, marginBottom: 6 }}>
            Proyecto
          </label>
          <div id="project-display" style={{ display: "flex", alignItems: "center", gap: 10, padding: "9px 14px", border: "1px solid var(--border)", borderRadius: 6, background: "var(--surface)", fontFamily: "var(--font-mono)", fontSize: "0.85rem" }}>
            {project?.nombre ?? projectId}
          </div>
        </div>

        {status === "uploading" && (
          <div className="form-field">
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: "0.8rem", color: "var(--ink-muted)", marginBottom: 4 }}>
              <span>Subiendo…</span>
              <span>{progress}%</span>
            </div>
            <div style={{ height: 6, background: "var(--border)", borderRadius: 3, overflow: "hidden" }}>
              <div
                style={{ width: `${progress}%`, height: "100%", background: "var(--vermilion)" }}
              />
            </div>
          </div>
        )}

        <div className="form-actions">
          <button
            type="submit"
            disabled={status === "uploading" || !files.length || isUploadDone}
          >
            {status === "uploading"
              ? "Subiendo…"
              : isUploadDone
              ? "Ya subido"
              : `Subir ${isFast ? "imágenes" : "imagen"}`}
          </button>
          <button
            type="button"
            className="btn btn-outline"
            onClick={() => {
              setFiles([]);
              setFileResults([]);
              setUploadError(null);
              setProgress(0);
            }}
            disabled={status === "uploading" || !files.length}
          >
            Limpiar selección
          </button>
        </div>

        {status === "done" && (
          <div className="form-actions">
            <button
              type="button"
              className="btn btn-vermilion"
              onClick={() => navigate(nextRoute)}
            >
              {nextLabel}
            </button>
          </div>
        )}
      </form>
    </section>
  );
}
