/* Formulario de nombre/descripción + modal de tipo de análisis. Compartido por Dashboard y Projects. */
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api/client";
import NewProjectModal from "./NewProjectModal";
import type { ProjectCard, ProjectMode } from "../utils/projectUi";

export const NEW_PROJECT_INPUT_ID = "nuevo-proyecto-nombre";

export function focusNewProjectName() {
  const el = document.getElementById(NEW_PROJECT_INPUT_ID) as HTMLInputElement | null;
  el?.scrollIntoView?.({ behavior: "smooth", block: "center" });
  el?.focus();
}

type Props = {
  onCreated?: (project: ProjectCard) => void;
};

export default function NewProjectFlow({ onCreated }: Props) {
  const navigate = useNavigate();
  const [nombre, setNombre] = useState("");
  const [descripcion, setDescripcion] = useState("");
  const [modalOpen, setModalOpen] = useState(false);
  const [creating, setCreating] = useState(false);
  const [modalError, setModalError] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!nombre.trim()) {
      setFormError("Escribe un nombre para el proyecto.");
      return;
    }
    setFormError(null);
    setModalError(null);
    setModalOpen(true);
  };

  const handleConfirm = async (mode: ProjectMode) => {
    setCreating(true);
    setModalError(null);
    try {
      const created = (await api.createProject(nombre.trim(), descripcion.trim() || undefined, mode)) as unknown as ProjectCard;
      onCreated?.(created);
      setNombre("");
      setDescripcion("");
      setModalOpen(false);
      navigate(`/projects/${created.id}`);
    } catch (err) {
      const code = (err as { cause?: { code?: string } })?.cause?.code;
      if (code === "conflict") {
        // El nombre repetido se corrige en el formulario, no en el modal.
        setModalOpen(false);
        setFormError("Ya existe un proyecto con ese nombre. Elige otro nombre.");
        setTimeout(focusNewProjectName, 0);
      } else {
        setModalError(err instanceof Error ? err.message : "Error creando proyecto");
      }
    } finally {
      setCreating(false);
    }
  };

  return (
    <>
      <form onSubmit={handleSubmit} noValidate style={{ marginBottom: 28 }}>
        <div style={{ display: "flex", gap: 10, flexWrap: "wrap", alignItems: "flex-start" }}>
          <input
            type="text"
            id={NEW_PROJECT_INPUT_ID}
            aria-label="Nombre del proyecto"
            placeholder="Nombre del proyecto"
            value={nombre}
            onChange={(e) => {
              setNombre(e.target.value);
              if (formError) setFormError(null);
            }}
            style={{ padding: "9px 18px", fontSize: "0.82rem", border: "1px solid var(--border)", background: "var(--surface)", flex: 1, minWidth: 220 }}
          />
          <input
            type="text"
            aria-label="Descripción"
            placeholder="Descripción (opcional)"
            value={descripcion}
            onChange={(e) => setDescripcion(e.target.value)}
            style={{ padding: "9px 18px", fontSize: "0.82rem", border: "1px solid var(--border)", background: "var(--surface)", flex: 1, minWidth: 220 }}
          />
          <button type="submit" className="btn btn-vermilion">
            Crear proyecto
          </button>
        </div>
        {formError && (
          <p role="alert" style={{ color: "#c0392b", fontSize: "0.82rem", margin: "8px 0 0" }}>{formError}</p>
        )}
      </form>

      {modalOpen && (
        <NewProjectModal
          projectName={nombre.trim()}
          creating={creating}
          error={modalError}
          onCancel={() => setModalOpen(false)}
          onConfirm={handleConfirm}
        />
      )}
    </>
  );
}
