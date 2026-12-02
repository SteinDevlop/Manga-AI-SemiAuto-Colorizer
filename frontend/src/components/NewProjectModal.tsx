/* Modal para elegir el tipo de análisis (Rápido / Completo) antes de crear el proyecto. */
import { useState } from "react";
import Modal from "./Modal";
import type { ProjectMode } from "../utils/projectUi";

type Option = {
  mode: ProjectMode;
  title: string;
  tagline: string;
  steps: string[];
  bullets: string[];
};

const OPTIONS: Option[] = [
  {
    mode: "fast",
    title: "Rápido",
    tagline: "Sencillo · muchas páginas",
    steps: ["Subir", "Colorizar", "Exportar"],
    bullets: [
      "Sin análisis: aplica solo el modelo de colorización.",
      "Acepta muchas imágenes o un ZIP con el capítulo completo.",
      "Cola automática, reintento por imagen y descarga en ZIP.",
    ],
  },
  {
    mode: "complex",
    title: "Completo",
    tagline: "Paso a paso · una página",
    steps: ["Subir", "Análisis", "Personajes", "Máscara", "Aprobar", "Colorizar", "Exportar"],
    bullets: [
      "Detecta paneles, personajes y máscaras que puedes revisar.",
      "Aprobación manual antes de colorizar: más control de calidad.",
      "Más lento; trabaja página por página.",
    ],
  },
];

type Props = {
  projectName: string;
  creating: boolean;
  error?: string | null;
  onCancel: () => void;
  onConfirm: (mode: ProjectMode) => void;
};

function FlowStrip({ steps, accent }: { steps: string[]; accent: boolean }) {
  return (
    <ol className={`np-flow${accent ? " np-flow--accent" : ""}`} aria-label="Etapas del flujo">
      {steps.map((s, i) => (
        <li key={s} style={{ animationDelay: `${i * 45}ms` }}>
          <span className="np-dot" aria-hidden="true" />
          {s}
        </li>
      ))}
    </ol>
  );
}

export default function NewProjectModal({ projectName, creating, error, onCancel, onConfirm }: Props) {
  const [mode, setMode] = useState<ProjectMode | null>(null);

  return (
    <Modal
      wide
      locked={creating}
      title="¿Cómo quieres analizar este proyecto?"
      description={`“${projectName}” — elige el tipo de análisis. No se puede cambiar después de crear el proyecto.`}
      onClose={onCancel}
      footer={
        <>
          {error && <p role="alert" className="np-error">{error}</p>}
          <button type="button" className="btn" onClick={onCancel} disabled={creating}>
            Cancelar
          </button>
          <button
            type="button"
            className="btn btn-vermilion"
            disabled={!mode || creating}
            onClick={() => mode && onConfirm(mode)}
          >
            {creating ? "Creando…" : "Crear proyecto"}
          </button>
        </>
      }
    >
      <div className="np-grid" role="radiogroup" aria-label="Tipo de análisis">
        {OPTIONS.map((o, idx) => {
          const selected = mode === o.mode;
          return (
            <button
              key={o.mode}
              type="button"
              role="radio"
              aria-checked={selected}
              data-autofocus={idx === 0 ? "" : undefined}
              className={`np-card${selected ? " is-selected" : ""}`}
              disabled={creating}
              onClick={() => setMode(o.mode)}
            >
              <span className="np-card-head">
                <span className="np-radio" aria-hidden="true" />
                <span>
                  <strong className="np-card-title">{o.title}</strong>
                  <span className="np-card-tag">{o.tagline}</span>
                </span>
              </span>
              <FlowStrip steps={o.steps} accent={o.mode === "fast"} />
              <ul className="np-list">
                {o.bullets.map((b) => (
                  <li key={b}>{b}</li>
                ))}
              </ul>
            </button>
          );
        })}
      </div>
    </Modal>
  );
}
