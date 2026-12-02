/* Helpers de presentación de proyectos compartidos por Dashboard y Projects. */
import { API_BASE } from "../api/client";

export type ProjectMode = "fast" | "complex";

export type ProjectCard = {
  id: string;
  nombre: string;
  descripcion: string | null;
  processing_mode: string;
  created_at: string | null;
  updated_at: string | null;
  tipo: string | null;
  portada: string | null;
  current_stage: string;
  status: string;
  progreso: number;
};

export const modeLabel = (m: string) => (m === "fast" ? "Rápido" : "Completo");

const STAGE_LABELS: Record<string, string> = {
  upload: "Subida",
  analysis: "Análisis",
  character: "Personajes",
  mask: "Máscara",
  approve: "Aprobación",
  colorize: "Colorización",
  export: "Exportar",
};

export const STAGE_ORDER = Object.keys(STAGE_LABELS);

export const stageLabel = (s: string) => STAGE_LABELS[s] || s;

export const statusConf: Record<string, { className: string; text: string }> = {
  en_progreso: { className: "badge badge-running", text: "En progreso" },
  completado: { className: "badge badge-done", text: "Completado" },
  con_error: { className: "badge badge-failed", text: "Con error" },
  procesando: { className: "badge badge-running", text: "Procesando" },
};

const PLACEHOLDER_COVER =
  "data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='300' height='400'><rect width='300' height='400' fill='%23efece4'/><rect x='16' y='16' width='268' height='120' fill='%23fff' stroke='%23111' stroke-width='2'/><rect x='16' y='148' width='268' height='236' fill='%23fff' stroke='%23111' stroke-width='2'/></svg>";

/** URL de portada; las rutas `/files/...` llevan el host de la API como prefijo. */
export const projectCover = (p: { portada: string | null }) => {
  if (!p.portada) return PLACEHOLDER_COVER;
  return p.portada.startsWith("/files/") ? API_BASE.replace(/\/api\/v1\/?$/, "") + p.portada : p.portada;
};
