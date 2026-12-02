# Processing Modes — Complex vs Fast

## Overview

A project's `processing_mode` is chosen once at creation and is **immutable**
(server-side enforced). It selects which pipeline processes the project's
images.

| Aspect | `complex` (default) | `fast` |
|--------|---------------------|--------|
| Analysis steps | Full step-by-step (panels, masks, approval) | Skipped entirely |
| Colorization | Conditioned on approved analysis | Direct model inference per image |
| Quality control | Manual/refinement steps | No step-based refinement |
| Speed | Slower | Faster |
| Mode switch | Not possible after creation | Not possible after creation |
| Images per project | 1+ (legacy Page model) | 1+ (Image model, ordered) |

## Complex mode

Preserves the current behavior exactly. Flow:

```
create project (mode=complex)
  → upload page(s)
  → complete upload stage
  → analysis (CPU, staged)
  → approve analysis
  → create colorization job (analysis-based)
  → download result
```

Complex mode continues to use the `Page` → `Analysis` → `ColorizationJob`
chain. It does **not** use the `Image` model. Existing single-manga projects
are migrated to `processing_mode="complex"` with their pages preserved.

## Fast mode

Skips all analysis steps and applies only the colorization model, one image
at a time, in persisted natural-sort order. Flow:

```
create project (mode=fast)
  → upload one or more images (POST /projects/{id}/images)
  → complete upload stage (cover = thumbnail of first image by orden)
  → submit processing (POST /projects/{id}/process, requires model_id)
  → process_fast_project task:
      for each image in orden order:
        → colorize_image (model inference only)
        → release memory (gc + torch cache)
        → mark image done | failed
      → failed images do not stop the batch
  → results per image (Image.resultado_ruta)
```

### Constraints (hard)

- **C1**: Each colorization run consumes ~3 GB RAM per image.
- **C2**: Colorization runs strictly sequentially — finish image N completely
  and release memory before starting image N+1. Global across all projects.
- **C3**: Mode is immutable after creation.
- **C4**: Fast mode skips all analysis steps; only the colorization model runs.
- **C5**: Preview = image at position 0 (natural-sort order).
- **C6**: Existing single-manga projects keep working with no data loss.

## Server-side enforcement

- `POST /projects` rejects creation without a valid `processing_mode`.
- `PATCH /projects/{id}/stage` returns HTTP 403 if a fast project attempts
  complex-only stages (analysis/character/mask/approve).
- `POST /colorizations` returns HTTP 403 if the linked analysis belongs to a
  fast project.
- `processing_mode` cannot be updated via `PATCH /projects/{id}` (repository
  rejects with `ValidationError`).

## Extension point (future work)

**Do not implement now.** A future plan will extend complex mode so that:

> `complex = fast colorization step + extra steps (masks, character analysis, approval, etc.)`

When that work begins:

1. Complex mode should also operate on the `Image` model (unify `Page` and
   `Image` into a single image entity).
2. Complex mode can reuse `colorize_image` as its colorization step, then add
   extra steps (masks, etc.) per image.
3. The `processing_mode` field and immutability already exist; no schema
   change needed for the mode field itself.
4. Keep `fast` mode unchanged: it remains "colorization only".

Document any deviation from this plan in `docs/plan_deviations.md`.

## Creación y flujo (actualización)

Al crear un proyecto, tras escribir el nombre se abre un modal para elegir **Rápido** (subir → colorizar → exportar; muchas imágenes o ZIP, cola automática) o **Completo** (7 etapas, una página). El modo no puede cambiarse después.
