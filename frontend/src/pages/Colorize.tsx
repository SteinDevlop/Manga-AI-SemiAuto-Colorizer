/* SUMI Colorize Center — real inference via local U-Net (F08). */
import { useState, useEffect } from "react";
import { api } from "../api/client";
import type { ColorizationJob } from "../types";

const stages = [
  { pct: 10, msg: "Stage: queued — job created" },
  { pct: 30, msg: "Stage: preprocessing — resolving input image" },
  { pct: 60, msg: "Stage: colorizing — U-Net inference (CPU)" },
  { pct: 90, msg: "Stage: refining — saving result artifact" },
  { pct: 100, msg: "Stage: completed — result ready" },
];

const INFER_SIZES = [
  { value: 512, label: "512 px", ramMb: 500, desc: "Rápido, menos detalle" },
  { value: 768, label: "768 px", ramMb: 700, desc: "Equilibrio calidad/velocidad" },
  { value: 1024, label: "1024 px", ramMb: 950, desc: "Máximo detalle, más lento" },
];

export default function Colorize() {
  const [analysisId, setAnalysisId] = useState("");
  const [inferSize, setInferSize] = useState<number>(768);
  const [running, setRunning] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const [idx, setIdx] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [resultUrl, setResultUrl] = useState<string | null>(null);
  const [jobStatus, setJobStatus] = useState<string | null>(null);
  const [ramEstimado, setRamEstimado] = useState<number | null>(null);

  const selectedOption = INFER_SIZES.find((o) => o.value === inferSize) ?? INFER_SIZES[1];

  const startColorization = async () => {
    setError(null);
    setResultUrl(null);
    setJobStatus(null);
    setIdx(0);
    setRamEstimado(selectedOption.ramMb);
    setRunning(true);

    try {
      const data = await api.createColorization(analysisId, undefined, inferSize);
      setJobId(data.job_id);
      setJobStatus(data.estado);
      if (data.infer_size) setInferSize(data.infer_size);
      if (data.ram_estimado_mb) setRamEstimado(data.ram_estimado_mb);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setRunning(false);
    }
  };

  useEffect(() => () => { if (resultUrl) URL.revokeObjectURL(resultUrl); }, [resultUrl]);

  // Poll job status while running.
  useEffect(() => {
    if (!running || !jobId) return;
    const timer = setInterval(async () => {
      try {
        const data = await api.getColorization(jobId);
        setJobStatus(data.estado);

        // Map estado to progress index.
        const estado = data.estado;
        let nextIdx = idx;
        if (estado === "pending") nextIdx = 1;
        else if (estado === "preprocessing") nextIdx = 2;
        else if (estado === "colorizing") nextIdx = 3;
        else if (estado === "refining") nextIdx = 4;
        else if (estado === "completed") nextIdx = 5;
        else if (estado === "failed") nextIdx = 5;

        setIdx(nextIdx);
        if (data.infer_size) setInferSize(data.infer_size);
        if (data.ram_estimado_mb) setRamEstimado(data.ram_estimado_mb);

        if (estado === "completed") {
          const blob = await api.downloadColorization(jobId);
          setResultUrl(URL.createObjectURL(blob));
          clearInterval(timer);
          setRunning(false);
        } else if (estado === "failed") {
          clearInterval(timer);
          setRunning(false);
          setError("Colorization job failed.");
        }
      } catch (err) {
        clearInterval(timer);
        setRunning(false);
        setError(err instanceof Error ? err.message : String(err));
      }
    }, 2000);
    return () => clearInterval(timer);
  }, [running, jobId, idx]);

  return (
    <section className="screen is-active" id="screen-colorize">
      <div className="page-head">
        <div>
          <span className="eyebrow">07 // Asynchronous Execution</span>
          <h1 className="h1">Colorization <em>Center</em></h1>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          <input
            type="text"
            placeholder="Analysis ID"
            value={analysisId}
            onChange={(e) => setAnalysisId(e.target.value)}
            disabled={running}
            style={{ padding: "6px 10px", fontSize: "0.85rem", minWidth: "200px" }}
          />
          <label style={{ fontSize: "0.8rem", color: "var(--ink-muted)", whiteSpace: "nowrap" }}>
            Infer size:
          </label>
          <select
            value={inferSize}
            onChange={(e) => setInferSize(Number(e.target.value))}
            disabled={running}
            style={{ padding: "4px 8px", fontSize: "0.85rem" }}
          >
            {INFER_SIZES.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label} — est. RAM {o.ramMb} MB
              </option>
            ))}
          </select>
          <button
            type="button"
            className="btn btn-vermilion"
            onClick={startColorization}
            disabled={running || !analysisId}
          >
            Start Colorization Job
          </button>
        </div>
      </div>

      {error && (
        <p style={{ color: "#c0392b", fontSize: "0.85rem", margin: "8px 0" }}>
          Error: {error}
        </p>
      )}

      <div className="panel-box">
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12 }}>
          <div>
            <span className="eyebrow">POST /api/v1/colorizations</span>
            <strong id="jobIdLabel">
              Job: {jobId ? jobId.slice(0, 8) + "…" : "—"}
            </strong>
          </div>
          <div style={{ display: "flex", gap: 16, alignItems: "center", flexWrap: "wrap" }}>
            <span style={{ fontSize: "0.8rem", color: "var(--ink-muted)" }}>
              Estimado RAM: <strong>{ramEstimado ?? selectedOption.ramMb} MB</strong>
            </span>
            <span className={`badge ${running ? "badge-running" : "badge-approved"}`}>
              {jobStatus || (running ? "Colorizing" : "Idle")}
            </span>
          </div>
        </div>

        <div className="progress-track">
          <div
            className="progress-fill"
            id="jobProgressBar"
            style={{
              width: idx > 0 ? stages[idx - 1]?.pct ?? 0 : 0,
              transition: "width 0.3s ease",
            }}
          />
        </div>

        <div style={{ display: "flex", justifyContent: "space-between", fontFamily: "var(--font-mono)", fontSize: "0.75rem", color: "var(--ink-muted)" }}>
          <span id="jobStageMsg">
            {idx > 0 ? stages[idx - 1]?.msg : "Stage: Waiting for execution"}
          </span>
          <span id="jobPctLabel">
            {idx > 0 ? stages[idx - 1]?.pct : 0}%
          </span>
        </div>

        {resultUrl && (
          <div style={{ marginTop: 16, textAlign: "center" }}>
            <img
              src={resultUrl}
              alt="Colorized result"
              style={{ maxWidth: "100%", height: "auto", border: "1px solid var(--border)" }}
            />
            <p style={{ marginTop: 8, fontSize: "0.8rem", color: "var(--ink-muted)" }}>
              Result: <button type="button" className="btn btn-outline btn-sm" onClick={() => resultUrl && window.open(resultUrl, "_blank", "noopener,noreferrer")}>Open image</button>
            </p>
          </div>
        )}
      </div>

      <p style={{ fontSize: "0.8rem", color: "var(--ink-muted)", marginTop: 16, paddingTop: 12, borderTop: "1px solid var(--border)" }}>
        Connected to real local U-Net inference via Celery worker. Result served from backend.
      </p>
    </section>
  );
}