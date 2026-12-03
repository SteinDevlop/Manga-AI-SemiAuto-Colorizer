/* Etapas del modo Rápido (fast): cola de colorización y exportación.
 *
 * El modo Rápido no tiene análisis: sube imágenes (o un ZIP), las encola y las
 * coloriza una tras otra. Estas dos pantallas muestran la cola con su estado,
 * permiten iniciarla, reintentar las fallidas y exportar los resultados.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { api, API_BASE, type ProjectImage } from "../../api/client";

const ACTIVE_STATES = new Set(["queued", "processing"]);
const POLL_MS = 3000;

const INFER_SIZES = [
  { value: 512, label: "512 px", ramMb: 500, desc: "Rápido, menos detalle" },
  { value: 768, label: "768 px", ramMb: 700, desc: "Equilibrio calidad/velocidad" },
  { value: 1024, label: "1024 px", ramMb: 950, desc: "Máximo detalle, más lento" },
];

const STATE_LABEL: Record<string, string> = {
  pending: "En espera",
  queued: "En cola",
  processing: "Procesando",
  done: "Listo",
  failed: "Error",
};

const STATE_CLASS: Record<string, string> = {
  pending: "badge",
  queued: "badge badge-running",
  processing: "badge badge-running",
  done: "badge badge-done",
  failed: "badge badge-failed",
};

/** Carga una imagen protegida (requiere token) como URL de objeto, solo al ser visible. */
function SecureThumb({
  projectId,
  image,
  kind,
}: {
  projectId: string;
  image: ProjectImage;
  kind: "original" | "result";
}) {
  const ref = useRef<HTMLDivElement | null>(null);
  const [url, setUrl] = useState<string | null>(null);
  const [visible, setVisible] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return;
    }
    const io = new IntersectionObserver(
      (entries) => entries.some((e) => e.isIntersecting) && setVisible(true),
      { rootMargin: "200px" },
    );
    io.observe(el);
    return () => io.disconnect();
  }, []);

  useEffect(() => {
    if (!visible) return;
    if (kind === "result" && !image.tiene_resultado) return;
    let cancelled = false;
    let objectUrl: string | null = null;
    setFailed(false);
    api
      .projectImageBlob(projectId, image.id, kind)
      .then((blob) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      })
      .catch(() => !cancelled && setFailed(true));
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [visible, projectId, image.id, kind, image.tiene_resultado, image.updated_at]);

  return (
    <div
      ref={ref}
      style={{
        aspectRatio: "3 / 4",
        background: "var(--surface)",
        border: "1px solid var(--border)",
        display: "grid",
        placeItems: "center",
        overflow: "hidden",
      }}
    >
      {url ? (
        <img
          src={url}
          alt={image.nombre_archivo_original}
          loading="lazy"
          style={{ width: "100%", height: "100%", objectFit: "contain" }}
        />
      ) : (
        <span style={{ fontSize: "0.7rem", color: "var(--ink-muted)" }}>
          {failed ? "Sin vista previa" : "…"}
        </span>
      )}
    </div>
  );
}

/** Lista de imágenes del proyecto con sondeo mientras haya trabajo en curso. */
function useProjectImages(projectId: string) {
  const [images, setImages] = useState<ProjectImage[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const refresh = useCallback(async () => {
    try {
      const list = await api.listProjectImages(projectId);
      setImages(list);
      setError(null);
      return list;
    } catch (e) {
      setError(e instanceof Error ? e.message : "No se pudo cargar la cola.");
      return null;
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    let stopped = false;
    const tick = async () => {
      const list = await refresh();
      if (stopped) return;
      const active = !list || list.some((i) => ACTIVE_STATES.has(i.estado));
      timer.current = setTimeout(tick, active ? POLL_MS : POLL_MS * 4);
    };
    tick();
    return () => {
      stopped = true;
      if (timer.current) clearTimeout(timer.current);
    };
  }, [refresh]);

  return { images, loading, error, refresh };
}

export function FastColorizeStage({ onComplete }: { onComplete?: () => void }) {
  const { id: projectIdParam } = useParams<{ id: string }>();
  const projectId = projectIdParam ?? "";
  const { images, loading, error, refresh } = useProjectImages(projectId);
  const [models, setModels] = useState<any[]>([]);
  const [modelId, setModelId] = useState("");
  const [inferSize, setInferSize] = useState<number>(768);
  const [starting, setStarting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .listModels("colorizacion")
      .then((r) => {
        if (cancelled) return;
        setModels(r.items ?? []);
        const def = (r.items ?? []).find((m: any) => m.is_default) ?? (r.items ?? [])[0];
        if (def) setModelId(def.id);
      })
      .catch(() => !cancelled && setActionError("No se pudieron cargar los modelos."));
    return () => {
      cancelled = true;
    };
  }, []);

  const total = images.length;
  const done = images.filter((i) => i.estado === "done").length;
  const failed = images.filter((i) => i.estado === "failed").length;
  const active = images.some((i) => ACTIVE_STATES.has(i.estado));
  const finished = total > 0 && !active && images.every((i) => i.estado === "done" || i.estado === "failed");
  const toProcess = images.filter((i) => i.estado === "pending").length;
  const pct = total ? Math.round(((done + failed) / total) * 100) : 0;

  const start = async () => {
    if (!modelId || starting) return;
    setStarting(true);
    setActionError(null);
    try {
      await api.processProject(projectId, modelId, inferSize);
      await refresh();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "No se pudo iniciar la cola.");
    } finally {
      setStarting(false);
    }
  };

  const retry = async (image: ProjectImage) => {
    setActionError(null);
    try {
      await api.retryProjectImage(projectId, image.id);
      await refresh();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "No se pudo reintentar.");
    }
  };

  const retryAll = async () => {
    setActionError(null);
    try {
      await Promise.all(images.filter((i) => i.estado === "failed").map((i) => api.retryProjectImage(projectId, i.id)));
      await refresh();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "No se pudo reintentar.");
    }
  };

  const reprocessImage = async (image: ProjectImage) => {
    setActionError(null);
    try {
      await api.reprocessProjectImage(projectId, image.id);
      if (modelId) {
        await api.processProject(projectId, modelId, inferSize);
      }
      await refresh();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "No se pudo reprocesar.");
    }
  };

  const reprocessAll = async () => {
    setActionError(null);
    try {
      await Promise.all(images.map((i) => api.reprocessProjectImage(projectId, i.id)));
      if (modelId) {
        await api.processProject(projectId, modelId, inferSize);
      }
      await refresh();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "No se pudo reprocesar todo.");
    }
  };

  if (loading) return <p style={{ color: "var(--ink-muted)" }}>Cargando cola…</p>;

  return (
    <section aria-label="Cola de colorización" style={{ display: "grid", gap: 16 }}>
      <div style={{ border: "1px solid var(--border)", borderRadius: 10, padding: 16, background: "var(--surface)" }}>
        <h2 style={{ marginTop: 0 }}>Cola de colorización</h2>
        {total === 0 ? (
          <p style={{ color: "var(--ink-muted)" }}>No hay imágenes en este proyecto todavía.</p>
        ) : (
          <>
            <label htmlFor="fast-model" style={{ fontWeight: 600, display: "block", marginBottom: 6 }}>
              Modelo de colorización
            </label>
            {models.length > 0 ? (
              <select
                id="fast-model"
                value={modelId}
                onChange={(e) => setModelId(e.target.value)}
                disabled={active}
                style={{ width: "100%", maxWidth: 480, padding: 10 }}
              >
                {models.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.nombre} · {m.version}
                    {m.is_default ? " · predeterminado" : ""}
                  </option>
                ))}
              </select>
            ) : (
              <p style={{ color: "var(--ink-muted)" }}>No hay modelos de colorización activos.</p>
            )}

            <label htmlFor="fast-infer-size" style={{ fontWeight: 600, display: "block", marginBottom: 6 }}>
              Tamaño de inferencia (calidad del resultado)
            </label>
            <select
              id="fast-infer-size"
              value={inferSize}
              onChange={(e) => setInferSize(Number(e.target.value))}
              disabled={active}
              style={{ width: "100%", maxWidth: 320, padding: 10 }}
            >
              {INFER_SIZES.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label} — est. RAM {o.ramMb} MB · {o.desc}
                </option>
              ))}
            </select>

            <div style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "center", marginTop: 14 }}>
              <button
                type="button"
                className="btn-vermilion"
                onClick={start}
                disabled={!modelId || starting || active || toProcess === 0}
              >
                {starting ? "Encolando…" : active ? "Procesando…" : done > 0 || failed > 0 ? "Procesar pendientes" : "Iniciar cola"}
              </button>
              {failed > 0 && !active && (
                <button type="button" className="btn btn-outline" onClick={retryAll}>
                  Reintentar {failed} fallida{failed === 1 ? "" : "s"}
                </button>
              )}
              {done > 0 && !active && !starting && (
                <button type="button" className="btn btn-outline" onClick={reprocessAll}>
                  Reprocesar todo con {inferSize} px
                </button>
              )}
              {finished && done > 0 && (
                <button type="button" className="btn btn-outline" onClick={() => onComplete?.()}>
                  Continuar a Exportar
                </button>
              )}
            </div>

            <div style={{ marginTop: 14 }}>
              <div
                role="progressbar"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={pct}
                aria-label="Progreso de la cola"
                style={{ height: 8, background: "var(--border)", borderRadius: 4, overflow: "hidden" }}
              >
                <div style={{ width: `${pct}%`, height: "100%", background: "var(--vermilion, #e34234)", transition: "width .3s" }} />
              </div>
              <p style={{ margin: "6px 0 0", fontSize: "0.85rem", color: "var(--ink-muted)" }}>
                {done} de {total} listas{failed > 0 ? ` · ${failed} con error` : ""}
              </p>
            </div>
          </>
        )}
        {(error || actionError) && (
          <p role="alert" style={{ color: "#c0392b", marginBottom: 0 }}>
            {actionError ?? error}
          </p>
        )}
      </div>

      <ol
        style={{
          listStyle: "none",
          padding: 0,
          margin: 0,
          display: "grid",
          gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))",
          gap: 12,
        }}
      >
        {images.map((image) => (
          <li key={image.id} style={{ display: "grid", gap: 6 }}>
            <SecureThumb
              projectId={projectId}
              image={image}
              kind={image.tiene_resultado ? "result" : "original"}
            />
            <div style={{ display: "flex", justifyContent: "space-between", gap: 6, alignItems: "center" }}>
              <span
                title={image.nombre_archivo_original}
                style={{ fontSize: "0.75rem", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
              >
                {image.orden + 1}. {image.nombre_archivo_original}
              </span>
              <span className={STATE_CLASS[image.estado] ?? "badge"} style={{ fontSize: "0.65rem", whiteSpace: "nowrap" }}>
                {STATE_LABEL[image.estado] ?? image.estado}
              </span>
            </div>
            {image.estado === "failed" || image.estado === "done" && !active && (
              <>
                {image.error_info && (
                  <span style={{ fontSize: "0.7rem", color: "#c0392b" }}>{image.error_info}</span>
                )}
                {!active && (
                  <button type="button" className="btn btn-outline" onClick={() => reprocessImage(image)}>
                    Reprocesar con {inferSize} px
                  </button>
                )}
              </>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}

export function FastExportStage() {
  const { id: projectIdParam } = useParams<{ id: string }>();
  const projectId = projectIdParam ?? "";
  const { images, loading, error } = useProjectImages(projectId);
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  // `tiene_resultado` viene del backend (_public_image en projects.py:91).
  // Fallback defensivo: si el backend no lo serializa, derivarlo de estado/ruta.
  const results = images.filter(
    (i) =>
      i.tiene_resultado === true || i.estado === "done" || i.resultado_ruta != null,
  );

  const download = async () => {
    setDownloading(true);
    setDownloadError(null);
    try {
      const blob = await api.exportProjectBlob(projectId);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `proyecto_${projectId.slice(0, 8)}_colorizado.zip`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      setDownloadError(e instanceof Error ? e.message : "No se pudo descargar el ZIP.");
    } finally {
      setDownloading(false);
    }
  };

  if (loading) return <p style={{ color: "var(--ink-muted)" }}>Cargando resultados…</p>;

  // Si falló la carga (p. ej. sesión expirada / 401), mostrarlo claramente
  // en lugar de dejar la pantalla vacía.
  if (error && images.length === 0) {
    return (
      <section aria-label="Exportar resultados" style={{ display: "grid", gap: 16 }}>
        <div style={{ border: "1px solid var(--border)", borderRadius: 10, padding: 16, background: "var(--surface)" }}>
          <h2 style={{ marginTop: 0 }}>Exportar</h2>
          <p role="alert" style={{ color: "#c0392b" }}>
            No se pudo cargar las imágenes: {error}
          </p>
          <p style={{ color: "var(--ink-muted)", fontSize: "0.85rem", marginTop: 8 }}>
            Asegurate de estar logueado y que la API esté disponible en {API_BASE}.
          </p>
        </div>
      </section>
    );
  }

  return (
    <section aria-label="Exportar resultados" style={{ display: "grid", gap: 16 }}>
      <div style={{ border: "1px solid var(--border)", borderRadius: 10, padding: 16, background: "var(--surface)" }}>
        <h2 style={{ marginTop: 0 }}>Exportar</h2>
        <p style={{ color: "var(--ink-muted)" }}>
          {results.length} de {images.length} imágenes colorizadas. El ZIP las incluye en el orden de la cola.
        </p>
        <button type="button" className="btn-vermilion" onClick={download} disabled={downloading || results.length === 0}>
          {downloading ? "Preparando ZIP…" : "Descargar todo (.zip)"}
        </button>
        {(error || downloadError) && (
          <p role="alert" style={{ color: "#c0392b" }}>
            {downloadError ?? error}
          </p>
        )}
      </div>
      <ol
        style={{
          listStyle: "none",
          padding: 0,
          margin: 0,
          display: "grid",
          gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))",
          gap: 12,
        }}
      >
        {results.map((image) => (
          <li key={image.id} style={{ display: "grid", gap: 6 }}>
            <SecureThumb projectId={projectId} image={image} kind="result" />
            <span
              title={image.nombre_archivo_original}
              style={{ fontSize: "0.75rem", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}
            >
              {image.orden + 1}. {image.nombre_archivo_original}
            </span>
          </li>
        ))}
      </ol>
    </section>
  );
}
