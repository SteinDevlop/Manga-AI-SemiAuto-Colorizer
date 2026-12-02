# Current Architecture — Manga AI SemiAuto Colorizer

## Summary

Local manga semi-automatic colorization application. Backend: FastAPI + SQLAlchemy 2 + Alembic + Celery (PostgreSQL + Redis). Frontend: React + TypeScript + Vite. Inference: local U-Net (checkpoint `.pt`) via ONNX / real engine. AI adapters replaceable (mocks in tests).

Two processing modes selected at project creation: `complex` (current behavior) and `fast` (skip analysis, colorize only, sequential per image). Multi-image support: one project can contain many images ordered by natural-sort filename.

## Domain models (backend)

| Entity | Table | Key fields | Relationships |
|--------|-------|------------|---------------|
| `Project` | `projects` | id, nombre, descripcion, **processing_mode** (fast\|complex, default complex, immutable), current_stage, status, stage_progress (JSON), cover_image | 1:N pages, 1:N images |
| `Page` | `pages` | id, project_id FK, nombre_archivo_original, hash_sha256 (unique), ruta_archivo, mime_type, ancho, alto, tamano_bytes, estado | N:1 project, 1:N panels, 1:N analyses |
| `Image` | `images` | id, project_id FK, nombre_archivo_original, hash_sha256 (unique), ruta_archivo, mime_type, ancho, alto, tamano_bytes, **orden** (natural-sort position), **estado** (pending\|queued\|processing\|done\|failed), **resultado_ruta**, **error_info** | N:1 project |
| `Panel` | `panels` | id, page_id FK, numero_orden, x, y, ancho, alto, confianza_deteccion | N:1 page |
| `Analysis` | `analyses` | id, page_id FK (unique), estado, confianza_global, version_modelo | N:1 page |
| `ColorizationJob` | `colorization_jobs` | id, analysis_id FK, estado, progreso, mensaje, ruta_resultado, version_modelo, parametros (JSON), infer_size | N:1 analysis |
| `MaskArtifact` | `mask_artifacts` | id, appearance_id FK, tipo_mascara, ruta_archivo, hash_sha256, ... | N:1 character appearance |

`Page` serves complex mode (legacy, unchanged). `Image` serves fast mode and is the canonical multi-image record. Migration `0007` backfills existing pages into images with `processing_mode="complex"`.

## API routes (`/api/v1`)

- `GET/POST /projects` — list/create project. Create requires `processing_mode` (fast\|complex), validated server-side.
- `GET /projects/{id}` — project detail with pages and images (includes `processing_mode`).
- `PATCH /projects/{id}/stage` — stage transition. Complex-only stages (analysis/character/mask/approve) return HTTP 403 for fast projects.
- `DELETE /projects/{id}` — admin delete.
- `POST /pages/upload` — single image upload (legacy, creates `Page`). Backward compatible.
- `POST /projects/{project_id}/images` — multi-image upload (creates `Image` records with `orden`, `estado="pending"`). Per-file validation; invalid files reported individually.
- `GET /projects/{project_id}/images` — list images ordered by `orden`.
- `POST /projects/{project_id}/process` — start fast-mode sequential colorization (requires `model_id`). Enqueues `process_fast_project` Celery task.
- `POST /colorizations` — create colorization job for an approved `analysis_id` (complex mode only; HTTP 403 for fast projects).
- `GET /colorizations/{job_id}` — job status/progress.
- `GET /colorizations/{job_id}/result` — serve colorized image file.
- `POST /colorizations/{job_id}/cancel`, `/relaunch`.

## Flows

### Complex mode (unchanged, backward compatible)

1. Create project with `processing_mode="complex"`.
2. Upload page(s) via `POST /pages/upload` (single file).
3. Complete `upload` stage → advance to `analysis`.
4. Run analysis (`analyze_page`, CPU queue).
5. Approve analysis.
6. Create colorization job (`POST /colorizations`), enqueue `colorize_page`.
7. Download result.

### Fast mode

1. Create project with `processing_mode="fast"`.
2. Upload one or more images via `POST /projects/{id}/images` (multi-file).
3. Complete `upload` stage.
4. Submit processing via `POST /projects/{id}/process` (requires `model_id`).
5. `process_fast_project` Celery task runs one colorization per image in `orden` order, sequentially, one image in memory at a time. Skips all analysis steps.
6. Per-image status: pending → queued → processing → done | failed. Failed images don't stop the batch.
7. Results delivered per image via `resultado_ruta` on each `Image`.

## Job queue and concurrency

- Celery with Redis broker, PostgreSQL backend.
- `worker_cpu`: concurrency = CPU count. Queue `WORKER_CPU_QUEUES`.
- `worker_gpu`: concurrency fixed at 1 (ADR-006). Queue `WORKER_GPU_QUEUES`.
- Fast-mode colorization tasks (`colorize_image`, `process_fast_project`) run on the GPU queue. Global concurrency=1: at most one colorization active across the whole system, even across multiple projects.
- `_release_memory()` (gc + torch.cuda.empty_cache) runs after each image.

## Storage

- `StorageService` stores binaries under `STORAGE_ROOT/<artifact_type>/<uuid><ext>`. DB keeps metadata + paths only.
- `public_preview_url` maps `<STORAGE_ROOT>/previews/...` → `/files/previews/...`.
- Project cover_image (preview) = thumbnail of the first image by `orden` (position 0). Generated once during multi-image upload; remaining images are not preprocessed.

## Frontend

- `src/pages/Projects.tsx` — project list + creation form with mode selection (Complex/Fast, with descriptions).
- `src/pages/Upload.tsx` — multi-file input (`multiple`), per-file validation, per-file status, batch upload.
- `src/pages/Colorize.tsx` — start colorization for an `analysisId` (complex mode).
- `src/api/client.ts` — `createProject`, `uploadFile`, `uploadImages`, `listProjectImages`, `createColorization`, etc.

## Tests baseline (before any change)

- `pytest` (excluding `test_auth.py`, pre-existing FastAPI 204+body collection error): **187 passed, 2 failed**.
- The 2 failures are pre-existing dependency-consistency tests (`test_dependencies.py`). Not related to this plan.

## Extension point (future)

A future plan extends complex mode so that `complex = fast colorization step + extra steps (masks, etc.)`. At that point, complex mode should also operate on the `Image` model (unifying Page and Image). Do not implement this now; see `docs/` for the TODO extension point.
