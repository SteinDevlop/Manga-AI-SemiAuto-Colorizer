/* Projects — listado de proyectos con portada real, etapa y estado. */
import { useState, useEffect } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../context/AuthContext";
import Modal from "../components/Modal";
import NewProjectFlow, { focusNewProjectName } from "../components/NewProjectFlow";
import { type ProjectCard, STAGE_ORDER, modeLabel, projectCover, stageLabel, statusConf } from "../utils/projectUi";

export default function Projects() {
  const navigate = useNavigate();
  const { user, loading } = useAuth();
  // Si aún cargando, no mostremos botón de borrar
  const isAdmin = !loading && user?.is_admin === true;
  const [projects, setProjects] = useState<ProjectCard[]>([]);
  const location = useLocation();
  const [toDelete, setToDelete] = useState<{ id: string; nombre: string } | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  // Filtros
  const [filtroEstado, setFiltroEstado] = useState("");
  const [filtroEtapa, setFiltroEtapa] = useState("");
  const [busqueda, setBusqueda] = useState("");

  useEffect(() => {
    let cancelled = false;
    setLoaded(false);
    api.listProjects()
      .then((data) => {
        if (!cancelled) setProjects(data);
      })
      .catch(() => {
        if (!cancelled) setError("No se pudo cargar la lista de proyectos.");
      })
      .finally(() => {
        if (!cancelled) setLoaded(true);
      });
    return () => { cancelled = true; };
  }, []);

  // Los botones "+ Nuevo proyecto" de otras pantallas navegan aquí pidiendo foco en el nombre.
  useEffect(() => {
    if ((location.state as { focusNew?: boolean } | null)?.focusNew) {
      setTimeout(focusNewProjectName, 0);
    }
  }, [location.state]);

  const confirmDelete = async () => {
    if (!toDelete) return;
    setDeleting(true);
    setDeleteError(null);
    try {
      await api.deleteProject(toDelete.id);
      setProjects((prev) => prev.filter((pr) => pr.id !== toDelete.id));
      setToDelete(null);
    } catch (err) {
      const code = (err as { cause?: { code?: string } })?.cause?.code;
      setDeleteError(
        code === "invalid_source_type" || code === "http_error"
          ? "No tienes permisos de administrador para borrar este proyecto."
          : "Error al borrar el proyecto: " + (err instanceof Error ? err.message : String(err)),
      );
    } finally {
      setDeleting(false);
    }
  };

  const filtered = projects.filter((p) => {
    const matchEstado = filtroEstado ? p.status === filtroEstado : true;
    const matchEtapa = filtroEtapa ? p.current_stage === filtroEtapa : true;
    const matchBusq = busqueda ? p.nombre.toLowerCase().includes(busqueda.toLowerCase()) : true;
    return matchEstado && matchEtapa && matchBusq;
  });

  const estados = Array.from(new Set(projects.map((p) => p.status))).sort();
  const etapas = Array.from(new Set(projects.map((p) => p.current_stage)))
    .sort((a, b) => STAGE_ORDER.indexOf(a) - STAGE_ORDER.indexOf(b));

  return (
    <section className="screen is-active" id="screen-projects">
      <div className="page-head">
        <div>
          <span className="eyebrow">Projects</span>
          <h1 className="h1">Projects</h1>
          <p style={{ color: "var(--ink-muted)", marginTop: 4 }}>
            Todos tus proyectos de colorización con su portada, etapa y estado.
          </p>
        </div>
        <button type="button" className="btn-vermilion" onClick={focusNewProjectName}>
          + Nuevo proyecto
        </button>
      </div>

      {error && (
        <p style={{ color: "#c0392b", fontSize: "0.85rem", margin: "8px 0" }}>
          Error: {error}
        </p>
      )}

      {/* Filtros y búsqueda */}
      <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "center", marginBottom: 20 }}>
        <input
          type="text"
          placeholder="Buscar por nombre…"
          value={busqueda}
          onChange={(e) => setBusqueda(e.target.value)}
          style={{ padding: "8px 12px", fontSize: "0.82rem", border: "1px solid var(--border)", background: "var(--surface)", flex: 1, minWidth: 220 }}
        />
        <select
          value={filtroEstado}
          onChange={(e) => setFiltroEstado(e.target.value)}
          style={{ padding: "8px 12px", fontSize: "0.82rem", border: "1px solid var(--border)", background: "var(--surface)" }}
        >
          <option key="filtro-estado-todos" value="">Todos los estados</option>
          {estados.map((s) => (
            <option key={`filtro-estado-${s}`} value={s}>
              {s}
            </option>
          ))}
        </select>
        <select
          value={filtroEtapa}
          onChange={(e) => setFiltroEtapa(e.target.value)}
          style={{ padding: "8px 12px", fontSize: "0.82rem", border: "1px solid var(--border)", background: "var(--surface)" }}
        >
          <option key="filtro-etapa-todas" value="">Todas las etapas</option>
          {etapas.map((s) => (
            <option key={`filtro-etapa-${s}`} value={s}>
              {stageLabel(s)}
            </option>
          ))}
        </select>
      </div>

      <NewProjectFlow onCreated={(created) => setProjects((prev) => [created, ...prev])} />

      {!loaded ? (
        <p style={{ color: "var(--ink-muted)" }}>Cargando proyectos…</p>
      ) : filtered.length === 0 ? (
        <div className="panel-box" style={{ textAlign: "center", padding: "64px 24px", border: "1px solid var(--border)", borderRadius: 12, background: "var(--surface)" }}>
          <span className="eyebrow">Sin proyectos</span>
          <h2 className="h1" style={{ marginBottom: 12 }}>
            {projects.length === 0 ? "Crea tu primer proyecto" : "No coincide con los filtros"}
          </h2>
          <p style={{ color: "var(--ink-muted)", maxWidth: 440, margin: "0 auto 24px" }}>
            {projects.length === 0
              ? "Una vez creado, importa páginas y comienza el flujo de colorización."
              : "Ajusta los filtros o busca por nombre."}
          </p>
          <button type="button" className="btn-vermilion" onClick={focusNewProjectName}>
            Crear proyecto
          </button>
        </div>
      ) : (
        <div className="grid-3" style={{ marginBottom: 32 }}>
          {filtered.map((p) => (
            <article key={p.id} className="project-card" onClick={() => navigate(`/projects/${p.id}`)} style={{ cursor: "pointer", border: "1px solid var(--border)", borderRadius: 12, overflow: "hidden", background: "var(--surface)", transition: "box-shadow .2s" }}>
              <div className="project-thumb" style={{ width: "100%", height: 200, overflow: "hidden", background: "var(--surface)" }}>
                <img src={projectCover(p)} alt={`Portada de ${p.nombre}`} style={{ width: "100%", height: "100%", objectFit: "contain", display: "block" }} />
              </div>
              <div style={{ padding: 14 }}>
                <strong style={{ display: "block", fontSize: "1rem" }}>{p.nombre}</strong>
                <div style={{ display: "flex", gap: 8, alignItems: "center", fontFamily: "var(--font-mono)", fontSize: "0.72rem", color: "var(--ink-muted)", marginTop: 6 }}>
                  <span style={{ fontSize: "0.68rem", textTransform: "uppercase", letterSpacing: "0.5px", color: p.processing_mode === "fast" ? "#c0392b" : "var(--ink-muted)" }}>{modeLabel(p.processing_mode)}</span>
                  <span className={statusConf[p.status]?.className || "badge"} style={{ fontSize: "0.68rem" }}>{statusConf[p.status]?.text || p.status}</span>
                  <span>{stageLabel(p.current_stage)}</span>
                  <span>{p.progreso}%</span>
                </div>
                {p.descripcion && (
                  <p style={{ fontSize: "0.78rem", color: "var(--ink-muted)", marginTop: 6, display: "-webkit-box", WebkitLineClamp: 2, WebkitBoxOrient: "vertical", overflow: "hidden" }}>{p.descripcion}</p>
                )}
                <div style={{ marginTop: 10, fontFamily: "var(--font-mono)", fontSize: "0.7rem", color: "var(--ink-muted)" }}>
                  Actualizado {new Date(p.updated_at || p.created_at || "").toLocaleDateString()}
                </div>
              </div>
              {isAdmin && (
                <div style={{ marginTop: 8, paddingTop: 8, borderTop: "1px solid var(--border)" }}>
                  <button
                    className="btn btn-vermilion small"
                    onClick={(e) => {
                      e.stopPropagation();
                      setDeleteError(null);
                      setToDelete({ id: p.id, nombre: p.nombre });
                    }}
                    style={{ fontSize: "0.65rem", padding: "4px 8px" }}
                    title="Borrar proyecto (solo admin)"
                  >
                    Borrar
                  </button>
                </div>
              )}
            </article>
          ))}
        </div>
      )}
      {toDelete && (
        <Modal
          title="Confirmar borrado"
          description={`¿Seguro que quieres borrar el proyecto “${toDelete.nombre}”? Esta acción no se puede deshacer.`}
          locked={deleting}
          onClose={() => setToDelete(null)}
          footer={
            <>
              {deleteError && <p role="alert" className="np-error">{deleteError}</p>}
              <button type="button" className="btn" onClick={() => setToDelete(null)} disabled={deleting}>Cancelar</button>
              <button type="button" className="btn btn-vermilion" onClick={confirmDelete} disabled={deleting}>
                {deleting ? "Borrando…" : "Borrar"}
              </button>
            </>
          }
        />
      )}
    </section>
  );
}