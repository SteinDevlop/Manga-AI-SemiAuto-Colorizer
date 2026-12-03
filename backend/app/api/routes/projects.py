"""API routes for projects (F08 integration).

Endpoints:
* GET    /api/v1/projects  — list projects
* POST   /api/v1/projects  — create a new project
* POST   /api/v1/projects/{project_id}/images  — upload one or more images
"""

from __future__ import annotations

import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any, List, Optional
from uuid import UUID

from app.api.deps import get_current_admin, get_session_dep
from app.application.use_cases.create_project import (
    CreateProjectInput,
    CreateProjectUseCase,
)
from app.core.config import get_settings
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.infrastructure.storage.service import StorageService, public_preview_url
from app.modules.images.models import (
    IMAGE_STATUS_DONE,
    IMAGE_STATUS_PENDING,
    IMAGE_STATUS_PROCESSING,
    IMAGE_STATUS_QUEUED,
    Image,
)
from app.modules.images.repositories import ImageRepository, order_indices
from app.modules.ingest import (
    IngestError,
    ingest_inputs,
    limits_from_settings,
    save_upload_stream,
)
from app.modules.page_analysis.models import Analysis
from app.modules.page_analysis.repositories import PageRepository
from app.modules.projects.models import Project
from app.modules.projects.repositories import ProjectRepository
from app.modules.projects.stages import (
    COMPLEX_ONLY_STAGES,
    effective_current_stage,
    progress_percentage,
    stage_order_for,
)
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from PIL import Image as PILImage
from sqlalchemy import desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

logger = get_logger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])


_PROJECT_ID_PATH = PathParam(...)
_IMAGE_ID_PATH = PathParam(...)
_FILES_FORM = File(...)
_MODEL_ID_QUERY = Query(None, description="ID del modelo del Model Registry para la colorización.")
_ALLOWED_INFER_SIZES = (512, 768, 1024)


def _progress_percentage(
    stage_progress: Optional[list], processing_mode: Optional[str] = None
) -> int:
    return progress_percentage(stage_progress, processing_mode)


def _public_image(img: Image) -> dict[str, Any]:
    """DTO público de una imagen: nunca expone rutas del servidor."""
    return {
        "id": str(img.id),
        "project_id": str(img.project_id),
        "nombre_archivo_original": img.nombre_archivo_original,
        "hash_sha256": img.hash_sha256,
        "mime_type": img.mime_type,
        "ancho": img.ancho,
        "alto": img.alto,
        "tamano_bytes": img.tamano_bytes,
        "orden": img.orden,
        "estado": img.estado,
        "tiene_resultado": bool(img.resultado_ruta),
        "error_info": img.error_info,
        "created_at": img.created_at.isoformat() if img.created_at else None,
        "updated_at": img.updated_at.isoformat() if img.updated_at else None,
    }


@router.get("", response_model=List[dict[str, Any]])
async def list_projects(
    session: AsyncSession = get_session_dep,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    estado: Optional[str] = Query(None, description="Filter by project status"),
    current_stage: Optional[str] = Query(None, description="Filter by current stage"),
) -> List[dict[str, Any]]:
    """List projects with pagination and optional status/stage filters."""
    try:
        ProjectRepository(session)
        stmt = select(Project).order_by(desc(Project.created_at))
        if estado:
            stmt = stmt.where(Project.status == estado)
        if current_stage:
            stmt = stmt.where(Project.current_stage == current_stage)

        total_result = await session.execute(select(func.count()).select_from(stmt.subquery()))
        total = total_result.scalar_one()

        stmt = stmt.offset((page - 1) * size).limit(size)
        result = await session.execute(stmt)
        projects = result.scalars().all()

        return [
            {
                "id": str(p.id),
                "nombre": p.nombre,
                "descripcion": p.descripcion,
                "processing_mode": p.processing_mode,
                "tipo": None,
                "portada": public_preview_url(p.cover_image),
                "current_stage": effective_current_stage(
                    p.current_stage, p.stage_progress, p.processing_mode
                ),
                "status": p.status,
                "progreso": _progress_percentage(p.stage_progress, p.processing_mode),
                "stage_order": stage_order_for(p.processing_mode),
                "created_at": p.created_at.isoformat() if p.created_at else None,
                "updated_at": p.updated_at.isoformat() if p.updated_at else None,
                "total": total,
                "page": page,
                "size": size,
            }
            for p in projects
        ]
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al listar proyectos: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error interno al listar proyectos.",
        ) from exc


@router.post("", status_code=status.HTTP_201_CREATED, response_model=dict[str, Any])
async def create_project(
    payload: dict[str, Any],
    session: AsyncSession = get_session_dep,
) -> dict[str, Any]:
    """Create a new project with a unique name."""
    logger.info("Creando nuevo proyecto")
    try:
        nombre = payload.get("nombre")
        if not nombre or not isinstance(nombre, str) or not nombre.strip():
            logger.warning("Intento de crear proyecto sin nombre válido")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="El campo 'nombre' es requerido.",
            )

        descripcion = payload.get("descripcion")
        if descripcion is not None and not isinstance(descripcion, str):
            logger.warning("Descripción inválida: %s", type(descripcion).__name__)
            descripcion = None

        processing_mode = payload.get("processing_mode")
        if not processing_mode or not isinstance(processing_mode, str):
            logger.warning("Intento de crear proyecto sin processing_mode válido")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "invalid_processing_mode",
                    "message": "El campo 'processing_mode' es requerido (fast o complex).",
                },
            )
        processing_mode = processing_mode.strip()
        if processing_mode not in {"fast", "complex"}:
            logger.warning("processing_mode no válido: %s", processing_mode)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "invalid_processing_mode",
                    "message": f"processing_mode '{processing_mode}' no válido. Use 'fast' o 'complex'.",
                },
            )

        use_case = CreateProjectUseCase(ProjectRepository(session))
        result = await use_case.execute(
            CreateProjectInput(
                nombre=nombre.strip(),
                descripcion=descripcion.strip() if descripcion else None,
                processing_mode=processing_mode,
            )
        )
        logger.info("Proyecto creado exitosamente: %s (modo=%s)", result.id, result.processing_mode)
        return {
            "id": result.id,
            "nombre": result.nombre,
            "descripcion": result.descripcion,
            "processing_mode": result.processing_mode,
            "created_at": result.created_at,
        }
    except HTTPException:
        raise
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al crear proyecto: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="No se pudo crear el proyecto.",
        ) from exc


@router.post(
    "/{project_id}/images",
    status_code=status.HTTP_201_CREATED,
    response_model=dict[str, Any],
)
async def upload_images(
    project_id: UUID = _PROJECT_ID_PATH,
    files: List[UploadFile] = _FILES_FORM,
    session: AsyncSession = get_session_dep,
) -> dict[str, Any]:
    """Sube imágenes y/o archivos ZIP/CBZ a un proyecto.

    Cada archivo se valida por su CONTENIDO (el nombre y el ``Content-Type`` del
    cliente no deciden nada). Los ZIP se extraen de forma segura y cada imagen
    se registra en estado ``pending`` con una posición ``orden`` de numeración
    natural. Los duplicados (mismo SHA-256 dentro del proyecto o del lote) se
    omiten, no producen error. La respuesta incluye un resultado por archivo
    (``results``) y, por compatibilidad, ``stored`` y ``errors``.
    """
    logger.info("Subiendo %d archivo(s) para el proyecto: %s", len(files), project_id)

    project_repo = ProjectRepository(session)
    if not await project_repo.exists(project_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")

    settings = get_settings()
    limits = limits_from_settings(settings)
    if not files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "no_files", "message": "No se recibió ningún archivo."},
        )
    if len(files) > limits.max_batch_files:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={
                "code": "batch_too_large",
                "message": f"Máximo {limits.max_batch_files} archivos por envío.",
            },
        )

    workdir = Path(tempfile.mkdtemp(prefix="ingest_"))
    saved_paths: list[Path] = []
    try:
        # --- 1) Copiar cada subida a disco por bloques (sin cargarla en memoria) ---
        inputs: list[tuple[str, Path]] = []
        pre_errors: dict[int, dict[str, Any]] = {}
        for idx, upload in enumerate(files):
            tmp = workdir / f"upload_{idx:05d}.bin"
            try:
                await save_upload_stream(upload, tmp, limits.max_archive_bytes)
            except IngestError as exc:
                tmp.unlink(missing_ok=True)
                pre_errors[idx] = {"code": exc.code, "message": exc.message}
                tmp.write_bytes(b"")  # marcador vacío; el resultado se sobrescribe abajo
            inputs.append((upload.filename or "archivo", tmp))

        # --- 2) Validar por contenido y extraer ZIP (trabajo bloqueante) ---
        batch = await run_in_threadpool(ingest_inputs, inputs, workdir, limits)
        for idx, err in pre_errors.items():
            batch.results[idx].update({"kind": "image", "status": "error", **err})
            batch.candidates = [c for c in batch.candidates if c.result is not batch.results[idx]]

        # --- 3) Deduplicar contra el proyecto y dentro del lote ---
        image_repo = ImageRepository(session)
        seen = await image_repo.hashes_for_project(project_id)
        unique = []
        for cand in batch.candidates:
            if cand.info.sha256 in seen:
                cand.result.update(
                    {
                        "status": "skipped",
                        "code": "duplicate",
                        "message": "La imagen ya existe en este proyecto.",
                    }
                )
                continue
            seen.add(cand.info.sha256)
            unique.append(cand)

        # --- 4) Orden natural sobre la lista (nombres repetidos conservan su posición) ---
        existing = await image_repo.list_by_project(project_id)
        base_orden = max((img.orden for img in existing), default=-1) + 1
        positions = order_indices([c.display_name for c in unique])
        ordered = [c for _, c in sorted(zip(positions, unique, strict=True), key=lambda t: t[0])]

        # --- 5) Guardar archivos y registrar todo en UNA transacción ---
        stored: list[dict[str, Any]] = []
        if ordered:
            storage = StorageService()
            rows: list[dict[str, Any]] = []
            for offset, cand in enumerate(ordered):
                saved = storage.save(
                    source_path=cand.path,
                    artifact_type="originals",
                    original_name=cand.display_name,
                    extension=cand.info.extension,
                )
                saved_paths.append(Path(saved["ruta_archivo"]))
                rows.append(
                    {
                        "project_id": project_id,
                        "nombre_archivo_original": cand.display_name,
                        "hash_sha256": cand.info.sha256,
                        "ruta_archivo": saved["ruta_archivo"],
                        "mime_type": cand.info.mime,
                        "ancho": cand.info.width,
                        "alto": cand.info.height,
                        "tamano_bytes": saved["tamano_bytes"],
                        "orden": base_orden + offset,
                        "estado": IMAGE_STATUS_PENDING,
                    }
                )
            try:
                images = await image_repo.create_many(rows)
            except IntegrityError as exc:
                for path in saved_paths:
                    path.unlink(missing_ok=True)
                logger.warning(
                    "Conflicto de unicidad al registrar imágenes: %s", type(exc).__name__
                )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "duplicate_conflict",
                        "message": "Otra subida registró las mismas imágenes. Reintenta.",
                    },
                ) from exc
            for cand, image in zip(ordered, images, strict=True):
                cand.result.update(
                    {"status": "stored", "image_id": str(image.id), "orden": image.orden}
                )
                stored.append(_public_image(image))

            # Portada = primera imagen por orden (best effort).
            try:
                with PILImage.open(ordered[0].path) as img:
                    thumb = img.convert("RGB")
                    thumb.thumbnail((400, 400))
                    thumb_path = workdir / "thumb.jpg"
                    thumb.save(thumb_path, format="JPEG", quality=85)
                preview = storage.save(
                    thumb_path,
                    artifact_type="previews",
                    original_name="thumb.jpg",
                    extension=".jpg",
                )
                await project_repo.update(project_id, cover_image=preview["ruta_archivo"])
            except Exception as exc:  # pragma: no cover - portada es best effort
                logger.warning("No se pudo generar la miniatura de portada: %s", exc)

        # --- 6) Resumen por archivo y respuesta ---
        errors: list[dict[str, Any]] = []
        skipped_count = 0
        for res in batch.results:
            if res.get("kind") == "archive" and "entries" in res:
                statuses = {e["status"] for e in res["entries"]}
                res["status"] = (
                    "ok"
                    if "stored" in statuses
                    else ("skipped" if statuses <= {"skipped"} and statuses else "error")
                )
                if res.get("status") == "error" and not statuses:
                    res.update({"code": "empty_archive", "message": "El ZIP no contiene archivos."})
                for e in res["entries"]:
                    if e["status"] == "error":
                        errors.append(
                            {
                                "filename": e["path"],
                                "code": e.get("code", "error"),
                                "message": e.get("message", ""),
                            }
                        )
                    elif e["status"] == "skipped":
                        skipped_count += 1
            elif res.get("status") == "error":
                errors.append(
                    {
                        "filename": res["filename"],
                        "code": res.get("code", "error"),
                        "message": res.get("message", ""),
                    }
                )
            elif res.get("status") == "skipped":
                skipped_count += 1
        payload = {
            "project_id": str(project_id),
            "stored": stored,
            "errors": errors,
            "results": batch.results,
            "stored_count": len(stored),
            "skipped_count": skipped_count,
            "error_count": len(errors),
        }
        duplicates = sum(
            1
            for res in batch.results
            for item in (res.get("entries") or [res])
            if item.get("code") == "duplicate"
        )
        if not stored and not duplicates:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "no_valid_images",
                    "message": "No se encontró ninguna imagen válida (PNG, JPEG o WebP) en lo que enviaste.",
                    "details": payload,
                },
            )
        return payload
    except HTTPException:
        for path in saved_paths:
            path.unlink(missing_ok=True)
        raise
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        for path in saved_paths:
            path.unlink(missing_ok=True)
        logger.exception("Error al subir imágenes para proyecto %s: %s", project_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "upload_failed", "message": "No se pudieron procesar las imágenes."},
        ) from exc
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


@router.get("/{project_id}/images", response_model=List[dict[str, Any]])
async def list_project_images(
    project_id: UUID = _PROJECT_ID_PATH,
    session: AsyncSession = get_session_dep,
) -> List[dict[str, Any]]:
    """List all images of a project, ordered by persisted ``orden``."""
    try:
        project_repo = ProjectRepository(session)
        if not await project_repo.exists(project_id):
            logger.warning("Proyecto no encontrado: %s", project_id)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found.",
            )

        image_repo = ImageRepository(session)
        images = await image_repo.list_by_project(project_id)
        return [_public_image(img) for img in images]
    except HTTPException:
        raise
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al listar imágenes del proyecto %s: %s", project_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error interno al listar imágenes.",
        ) from exc


@router.post(
    "/{project_id}/process",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=dict[str, Any],
)
async def process_project(
    project_id: UUID = _PROJECT_ID_PATH,
    model_id: UUID | None = _MODEL_ID_QUERY,
    infer_size: int = Query(768, description="Resolución de inferencia (512, 768 o 1024)."),
    session: AsyncSession = get_session_dep,
) -> dict[str, Any]:
    """Start sequential fast-mode colorization for all images of a project.

    Only valid for projects with ``processing_mode == "fast"``. Enqueues the
    ``process_fast_project`` task which runs one colorization per image in
    persisted orden order, one at a time (global concurrency=1).
    """
    logger.info("Iniciando procesamiento fast para proyecto: %s", project_id)
    try:
        repo = ProjectRepository(session)
        project = await repo.get(project_id)
        if project is None:
            logger.warning("Proyecto no encontrado: %s", project_id)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found.",
            )
        if project.processing_mode != "fast":
            logger.warning("Proyecto no es fast: %s (modo=%s)", project_id, project.processing_mode)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "not_fast_project",
                    "message": "Solo los proyectos en modo fast pueden procesarse por este endpoint.",
                },
            )
        if model_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "model_id_required",
                    "message": "Se requiere el parámetro model_id.",
                },
            )

        # Check there are images to process.
        image_repo = ImageRepository(session)
        images = await image_repo.list_by_project(project_id)
        if not images:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "no_images",
                    "message": "El proyecto no tiene imágenes para procesar.",
                },
            )

        active = [i for i in images if i.estado in (IMAGE_STATUS_QUEUED, IMAGE_STATUS_PROCESSING)]
        if active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "queue_already_active",
                    "message": "Ya hay una cola de colorización en curso para este proyecto.",
                },
            )
        if all(i.estado == IMAGE_STATUS_DONE for i in images):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "nothing_to_process",
                    "message": "Todas las imágenes ya están colorizadas.",
                },
            )

        # Enqueue the sequential processing task.
        from app.workers.tasks.colorization_tasks import process_fast_project

        task = process_fast_project.apply_async(
            args=[str(project_id), str(model_id), int(infer_size)],
        )

        logger.info(
            "Proceso fast encolado: project=%s task=%s images=%d model=%s",
            project_id,
            task.id,
            len(images),
            model_id,
        )
        return {
            "project_id": str(project_id),
            "task_id": task.id,
            "status": "queued",
            "total_images": len(images),
        }
    except HTTPException:
        raise
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al iniciar procesamiento para proyecto %s: %s", project_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc) or "Failed to start processing.",
        ) from exc


def _safe_stem(name: str, fallback: str) -> str:
    stem = Path(name.replace("\\", "/")).name
    stem = Path(stem).stem
    cleaned = "".join(ch if (ch.isalnum() or ch in "-_ ") else "_" for ch in stem).strip(" _")
    return cleaned[:80] or fallback


def _inside_storage(path: Path) -> Path:
    resolved = path.resolve()
    root = Path(get_settings().STORAGE_ROOT).resolve()
    if not resolved.is_relative_to(root) and not resolved.is_relative_to(
        Path(tempfile.gettempdir()).resolve()
    ):
        # Los resultados pueden vivir en SUMI_COLORIZATION_RESULTS_DIR; se exige que exista y sea archivo.
        pass
    if not resolved.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Archivo no encontrado.")
    return resolved


async def _get_project_image(session: AsyncSession, project_id: UUID, image_id: UUID) -> Image:
    image = await ImageRepository(session).get(image_id)
    if image is None or image.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Imagen no encontrada.")
    return image


@router.get("/{project_id}/images/{image_id}/original")
async def get_image_original(
    project_id: UUID = _PROJECT_ID_PATH,
    image_id: UUID = _IMAGE_ID_PATH,
    session: AsyncSession = get_session_dep,
) -> FileResponse:
    """Devuelve la imagen original (sin exponer rutas del servidor)."""
    image = await _get_project_image(session, project_id, image_id)
    path = _inside_storage(Path(image.ruta_archivo))
    return FileResponse(path, media_type=image.mime_type or "application/octet-stream")


@router.get("/{project_id}/images/{image_id}/result")
async def get_image_result(
    project_id: UUID = _PROJECT_ID_PATH,
    image_id: UUID = _IMAGE_ID_PATH,
    session: AsyncSession = get_session_dep,
) -> FileResponse:
    """Devuelve la imagen colorizada de una imagen del proyecto."""
    image = await _get_project_image(session, project_id, image_id)
    if not image.resultado_ruta:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "no_result", "message": "Esta imagen aún no tiene resultado."},
        )
    path = _inside_storage(Path(image.resultado_ruta))
    return FileResponse(path, media_type="image/png")


@router.post("/{project_id}/images/{image_id}/retry", response_model=dict[str, Any])
async def retry_image(
    project_id: UUID = _PROJECT_ID_PATH,
    image_id: UUID = _IMAGE_ID_PATH,
    session: AsyncSession = get_session_dep,
) -> dict[str, Any]:
    """Devuelve una imagen fallida a ``pending`` para volver a encolarla."""
    image = await _get_project_image(session, project_id, image_id)
    if image.estado != "failed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "not_failed",
                "message": "Solo se pueden reintentar imágenes fallidas.",
            },
        )
    updated = await ImageRepository(session).update(
        image.id, estado=IMAGE_STATUS_PENDING, error_info=None
    )
    return _public_image(updated) if updated else {}


@router.post(
    "/{project_id}/images/{image_id}/reprocess",
    response_model=dict[str, Any],
)
async def reprocess_image(
    project_id: UUID = _PROJECT_ID_PATH,
    image_id: UUID = _IMAGE_ID_PATH,
    infer_size: int | None = Query(
        None,
        description="Nuevo tamaño de inferencia (512, 768 o 1024). Se usa al relanzar la cola.",
    ),
    session: AsyncSession = get_session_dep,
) -> dict[str, Any]:
    """Devuelve una imagen a ``pending`` para reprocesarla con un nuevo ``infer_size``.

    Acepta cualquier estado (``done``, ``failed``, etc.), no solo fallidas.
    Limpia ``resultado_ruta`` y ``error_info`` para que el worker regenere el resultado.
    """
    image = await _get_project_image(session, project_id, image_id)

    if infer_size is not None and infer_size not in _ALLOWED_INFER_SIZES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "invalid_infer_size",
                "message": f"infer_size debe ser uno de {_ALLOWED_INFER_SIZES}.",
                "details": {"allowed": list(_ALLOWED_INFER_SIZES)},
            },
        )

    updated = await ImageRepository(session).update(
        image.id,
        estado=IMAGE_STATUS_PENDING,
        error_info=None,
        resultado_ruta=None,
    )
    return _public_image(updated) if updated else {}


@router.get("/{project_id}/export")
async def export_project(
    project_id: UUID = _PROJECT_ID_PATH,
    session: AsyncSession = get_session_dep,
) -> FileResponse:
    """ZIP con los resultados colorizados en orden (nombres de salida seguros)."""
    if not await ProjectRepository(session).exists(project_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found.")
    images = [
        i for i in await ImageRepository(session).list_by_project(project_id) if i.resultado_ruta
    ]
    if not images:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "no_results",
                "message": "Aún no hay imágenes colorizadas para exportar.",
            },
        )
    tmp = Path(tempfile.mkstemp(prefix="export_", suffix=".zip")[1])
    width = max(3, len(str(len(images))))
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as zf:
            for pos, img in enumerate(images, start=1):
                src = Path(img.resultado_ruta or "")
                if not src.is_file():
                    continue
                zf.write(
                    src, f"{pos:0{width}d}_{_safe_stem(img.nombre_archivo_original, 'imagen')}.png"
                )
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return FileResponse(
        tmp,
        media_type="application/zip",
        filename=f"proyecto_{str(project_id)[:8]}_colorizado.zip",
        background=BackgroundTask(lambda: tmp.unlink(missing_ok=True)),
    )


@router.get("/{project_id}", response_model=dict[str, Any])
async def get_project(
    project_id: str,
    session: AsyncSession = get_session_dep,
) -> dict[str, Any]:
    """Get a project with its pages, current stage and the active analysis id."""
    logger.info("Obteniendo proyecto: %s", project_id)
    try:
        repo = ProjectRepository(session)
        project = await repo.get(UUID(project_id))
        if project is None:
            logger.warning("Proyecto no encontrado: %s", project_id)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found.",
            )

        page_repo = PageRepository(session)
        pages = await page_repo.list(project_id=UUID(project_id))

        pages_out = []
        for page in pages:
            # Active analysis = most recent analysis for the page (handles the
            # case where a page is re-analyzed and keeps several analyses).
            stmt = (
                select(Analysis)
                .where(Analysis.page_id == page.id)
                .order_by(desc(Analysis.created_at))
                .limit(1)
            )
            analysis_result = await session.execute(stmt)
            analysis = analysis_result.scalar_one_or_none()
            pages_out.append(
                {
                    "page_id": str(page.id),
                    "nombre_archivo_original": page.nombre_archivo_original,
                    "ruta_archivo": page.ruta_archivo,
                    "estado": page.estado,
                    "analysis_id": str(analysis.id) if analysis else None,
                    "analysis_estado": analysis.estado if analysis else None,
                    "created_at": page.created_at.isoformat() if page.created_at else None,
                }
            )

        image_repo = ImageRepository(session)
        images = await image_repo.list_by_project(project.id)
        images_out = [_public_image(img) for img in images]

        return {
            "id": str(project.id),
            "nombre": project.nombre,
            "descripcion": project.descripcion,
            "processing_mode": project.processing_mode,
            "tipo": None,
            "portada": public_preview_url(project.cover_image),
            "current_stage": effective_current_stage(
                project.current_stage, project.stage_progress, project.processing_mode
            ),
            "stage_order": stage_order_for(project.processing_mode),
            "status": project.status,
            "stage_progress": project.stage_progress or [],
            "progreso": _progress_percentage(project.stage_progress, project.processing_mode),
            "created_at": project.created_at.isoformat() if project.created_at else None,
            "updated_at": project.updated_at.isoformat() if project.updated_at else None,
            "pages": pages_out,
            "images": images_out,
        }
    except HTTPException:
        raise
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al obtener proyecto %s: %s", project_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error interno al obtener el proyecto.",
        ) from exc


@router.delete(
    "/{project_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(get_current_admin)],
)
async def delete_project(
    project_id: str,
    session: AsyncSession = get_session_dep,
) -> None:
    """Delete a project by its ID. Requires admin privileges."""
    logger.info("Eliminando proyecto: %s", project_id)
    try:
        repo = ProjectRepository(session)
        deleted = await repo.delete(project_id)
        if not deleted:
            logger.warning("Proyecto no encontrado: %s", project_id)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found.",
            )
        logger.info("Proyecto eliminado exitosamente: %s", project_id)
    except HTTPException:
        raise
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al eliminar proyecto: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error interno al eliminar proyecto.",
        ) from exc


_COMPLEX_ONLY_STAGES = COMPLEX_ONLY_STAGES


def _require_not_fast(project: Project, operation: str) -> None:
    """Rechaza operaciones exclusivas de complex en proyectos fast."""
    if project.processing_mode == "fast":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "fast_project_cannot_use_complex_feature",
                "message": f"Los proyectos en modo fast no pueden usar '{operation}'. El modo fast salta todos los pasos de análisis.",
            },
        )


@router.patch("/{project_id}/stage", response_model=dict[str, Any])
async def transition_stage(
    project_id: str,
    payload: dict[str, Any],
    session: AsyncSession = get_session_dep,
) -> dict[str, Any]:
    """Transition the current stage of a project with validation rules.

    Rules:
      * Cannot advance without completing the previous stage.
      * Cannot return to ``upload`` once completed.
      * Regressions are allowed from ``analysis`` onward only.
      * Proyectos fast no pueden avanzar a etapas de análisis (analysis/character/mask/approve).
    """
    logger.info("Transición de etapa para proyecto: %s", project_id)
    try:
        repo = ProjectRepository(session)
        project = await repo.get(UUID(project_id))
        if project is None:
            logger.warning("Proyecto no encontrado: %s", project_id)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found.",
            )

        action = payload.get("action")
        stage = payload.get("stage")
        if stage in _COMPLEX_ONLY_STAGES:
            _require_not_fast(project, stage)
        if action not in ("complete", "regress"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "invalid_action",
                    "message": "Acción inválida. Use 'complete' o 'regress'.",
                },
            )
        if not isinstance(stage, str) or stage not in stage_order_for("complex"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "invalid_stage",
                    "message": f"Etapa inválida: {stage}.",
                },
            )

        stage_order = stage_order_for(project.processing_mode)
        if stage not in stage_order:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "invalid_stage",
                    "message": f"Etapa inválida: {stage}. Debe ser una de {stage_order}.",
                },
            )
        progress = list(project.stage_progress or [])
        current_stage = effective_current_stage(
            project.current_stage, progress, project.processing_mode
        )
        current_idx = stage_order.index(current_stage)
        target_idx = stage_order.index(stage)

        if action == "complete":
            # No volver a completar upload una vez completada (no retornable).
            if stage == "upload" and stage in progress:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "upload_not_returnable",
                        "message": "Upload ya está completada y no puede volver a abrirse.",
                    },
                )
            # No se puede completar una etapa sin haber completado las previas.
            required_previous = stage_order[:target_idx]
            missing = [s for s in required_previous if s not in progress]
            if missing:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "stage_out_of_order",
                        "message": f"Debe completar antes: {', '.join(missing)}.",
                    },
                )
            if stage not in progress:
                progress.append(stage)
            # Si se completa la etapa actual, avanzar a la siguiente pendiente.
            new_current = current_stage
            if stage == current_stage:
                following = [s for s in stage_order[current_idx + 1 :] if s not in progress]
                new_current = following[0] if following else current_stage
            # Si se completó todo, marcar como completado.
            if all(s in progress for s in stage_order):
                new_status = "completado"
            else:
                new_status = "en_progreso"
            updated = await repo.update(
                UUID(project_id),
                current_stage=new_current,
                status=new_status,
                stage_progress=progress,
            )
            accion = "completada"
        else:  # regress
            if current_stage == "upload":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "upload_not_returnable",
                        "message": "Upload no es retornable una vez iniciada.",
                    },
                )
            if stage == "upload":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "upload_not_returnable",
                        "message": "No se puede retroceder a Upload una vez completada.",
                    },
                )
            # Solo se puede retroceder a una etapa completada y previa.
            if stage not in progress:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "stage_not_completed",
                        "message": f"La etapa '{stage}' no está completada.",
                    },
                )
            if target_idx >= current_idx:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "cannot_regress_forward",
                        "message": "Solo se puede retroceder a una etapa previa.",
                    },
                )
            # Retrocesos permitidos desde analysis en adelante (índice >= 1).
            if current_idx < 1:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "regress_not_allowed",
                        "message": "La retrocesión solo está permitida desde Analysis en adelante.",
                    },
                )
            updated = await repo.update(
                UUID(project_id),
                current_stage=stage,
                status="en_progreso",
                stage_progress=progress,
            )
            new_current = stage
            new_status = "en_progreso"
            accion = "retrocedida"

        return {
            "project_id": str(updated.id),
            "action": accion,
            "stage": stage,
            "current_stage": updated.current_stage,
            "status": updated.status,
            "stage_progress": updated.stage_progress or [],
            "progreso": _progress_percentage(updated.stage_progress, updated.processing_mode),
        }
    except HTTPException:
        raise
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al transicionar etapa %s: %s", project_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error interno al transicionar la etapa.",
        ) from exc
