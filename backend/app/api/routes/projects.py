"""API routes for projects (F08 integration).

Endpoints:
* GET    /api/v1/projects  — list projects
* POST   /api/v1/projects  — create a new project
* POST   /api/v1/projects/{project_id}/images  — upload one or more images
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, List, Optional
from uuid import UUID

from app.api.deps import get_current_admin, get_session_dep
from app.application.use_cases.create_project import (
    CreateProjectInput,
    CreateProjectUseCase,
)
from app.core.config import get_settings
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.core.logging import get_logger
from app.infrastructure.storage.service import StorageService, public_preview_url
from app.modules.images.models import IMAGE_STATUS_PENDING, Image
from app.modules.images.repositories import ImageRepository, compute_orden_positions
from app.modules.page_analysis.models import Analysis
from app.modules.page_analysis.repositories import PageRepository
from app.modules.projects.models import Project
from app.modules.projects.repositories import ProjectRepository
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, status
from fastapi import Path as PathParam
from fastapi import UploadFile
from PIL import Image as PILImage
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["projects"])

_STAGE_ORDER = ["upload", "analysis", "character", "mask", "approve", "colorize", "export"]


def _progress_percentage(stage_progress: Optional[list]) -> int:
    if not stage_progress:
        return 0
    done = len([s for s in stage_progress if s in _STAGE_ORDER])
    return int(round(done / len(_STAGE_ORDER) * 100))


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
                "current_stage": p.current_stage,
                "status": p.status,
                "progreso": _progress_percentage(p.stage_progress),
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
    project_id: UUID = PathParam(...),
    files: List[UploadFile] = File(...),
    session: AsyncSession = get_session_dep,
) -> dict[str, Any]:
    """Upload one or more images for a project.

    Each file is validated independently (MIME type, size). Invalid files
    are reported per-file without discarding valid ones. Valid images are
    stored, assigned a persisted natural-sort ``orden`` position, and
    registered as ``Image`` records in ``pending`` state.

    No ``.zip`` / archive support: each entry in ``files`` must be a single
    image file.
    """
    logger.info("Subiendo %d imagen(es) para el proyecto: %s", len(files), project_id)

    # Verify project exists.
    project_repo = ProjectRepository(session)
    if not await project_repo.exists(project_id):
        logger.warning("Proyecto no encontrado: %s", project_id)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )

    settings = get_settings()
    ACCEPTED_MIME_TYPES = ["image/png", "image/jpeg", "image/webp"]

    stored: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    tmp_paths: list[Path] = []

    try:
        # --- Fase 1: validar y guardar cada archivo en disco temporal ---
        valid_items: list[tuple[str, str, str, str, int | None, int | None, int | None, Path]] = []
        for file in files:
            fname = file.filename or "upload"
            # Validate MIME type.
            if file.content_type not in ACCEPTED_MIME_TYPES:
                errors.append(
                    {
                        "filename": fname,
                        "code": "invalid_file_type",
                        "message": "Tipo de archivo no permitido. Use PNG, JPEG o WebP.",
                    },
                )
                continue

            # Read to temp file for hashing + size validation.
            try:
                tmp = tempfile.NamedTemporaryFile(
                    delete=False, suffix=Path(fname).suffix
                )
                tmp.write(await file.read())
                tmp_path = Path(tmp.name)
                tmp.close()
                tmp_paths.append(tmp_path)
            except Exception as exc:  # pragma: no cover - infra failure
                errors.append(
                    {
                        "filename": fname,
                        "code": "read_error",
                        "message": str(exc) or "No se pudo leer el archivo.",
                    },
                )
                continue

            size_bytes = tmp_path.stat().st_size
            if size_bytes > settings.MAX_UPLOAD_BYTES:
                errors.append(
                    {
                        "filename": fname,
                        "code": "file_too_large",
                        "message": f"El archivo excede {settings.MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
                    },
                )
                continue

            # Compute hash.
            storage = StorageService()
            hash_sha256 = storage.sha256_of_file(tmp_path)

            # Check duplicate hash among images for this project.
            image_repo = ImageRepository(session)
            existing = await image_repo.get_by_hash(hash_sha256)
            if existing is not None and str(existing.project_id) == project_id:
                errors.append(
                    {
                        "filename": fname,
                        "code": "duplicate_hash",
                        "message": "La imagen ya existe en este proyecto.",
                    },
                )
                continue

            valid_items.append(
                (
                    fname,
                    hash_sha256,
                    file.content_type,
                    str(tmp_path),
                    None,  # ancho
                    None,  # alto
                    size_bytes,
                    tmp_path,
                )
            )

        # --- Fase 2: calcular orden por numeración natural y crear registros ---
        if valid_items:
            # Orden natural por nombre de archivo, orden de subida como desempate.
            items_for_orden = [
                (fname, str(tmp_path.stat().st_mtime)) for fname, *_rest, tmp_path in valid_items
            ]
            orden_map = dict(compute_orden_positions(items_for_orden))

            # Get current max orden for the project to append after existing images.
            image_repo = ImageRepository(session)
            existing_images = await image_repo.list_by_project(project_id)
            base_orden = max((img.orden for img in existing_images), default=-1) + 1

            storage = StorageService()
            for idx, (
                fname,
                hash_sha256,
                content_type,
                _tmp_str,
                _ancho,
                _alto,
                size_bytes,
                tmp_path,
            ) in enumerate(valid_items):
                # Store the original image.
                saved = storage.save(
                    source_path=tmp_path,
                    artifact_type="originals",
                    original_name=fname,
                )

                orden = base_orden + orden_map[fname]

                image = await image_repo.create(
                    project_id=project_id,
                    nombre_archivo_original=saved["nombre_original"],
                    hash_sha256=hash_sha256,
                    ruta_archivo=saved["ruta_archivo"],
                    mime_type=content_type,
                    ancho=None,
                    alto=None,
                    tamano_bytes=saved["tamano_bytes"],
                    orden=orden,
                    estado=IMAGE_STATUS_PENDING,
                )

                stored.append(
                    {
                        "id": str(image.id),
                        "project_id": str(image.project_id),
                        "nombre_archivo_original": image.nombre_archivo_original,
                        "hash_sha256": image.hash_sha256,
                        "ruta_archivo": image.ruta_archivo,
                        "mime_type": image.mime_type,
                        "ancho": image.ancho,
                        "alto": image.alto,
                        "tamano_bytes": image.tamano_bytes,
                        "orden": image.orden,
                        "estado": image.estado,
                        "created_at": image.created_at.isoformat()
                        if image.created_at
                        else None,
                    }
                )

        # --- Fase 3: portada del proyecto = primera imagen por orden natural ---
        # Se genera una miniatura solo para la imagen en posición 0 (regla 4.3).
        # Las restantes no se preprocesan aquí.
        if stored:
            first = min(stored, key=lambda s: s["orden"])
            try:
                with PILImage.open(first["ruta_archivo"]) as img:
                    img = img.convert("RGB")
                    img.thumbnail((400, 400))
                    thumb_tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg")
                    img.save(thumb_tmp, format="JPEG", quality=85)
                    thumb_tmp.close()
                    storage = StorageService()
                    preview = storage.save(
                        thumb_tmp.name,
                        artifact_type="previews",
                        original_name=f"thumb_{first['nombre_archivo_original']}",
                    )
                    try:
                        Path(thumb_tmp.name).unlink(missing_ok=True)
                    except Exception:
                        pass
                    await project_repo.update(
                        project_id,
                        cover_image=preview["ruta_archivo"],
                    )
            except Exception as exc:  # pragma: no cover - portada es best effort
                logger.warning("No se pudo generar la miniatura de portada: %s", exc)

        return {
            "project_id": project_id,
            "stored": stored,
            "errors": errors,
            "stored_count": len(stored),
            "error_count": len(errors),
        }

    except HTTPException:
        raise
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al subir imágenes para proyecto %s: %s", project_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc) or "Failed to upload images.",
        ) from exc
    finally:
        for tmp_path in tmp_paths:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:  # pragma: no cover - cleanup best effort
                pass


@router.get("/{project_id}/images", response_model=List[dict[str, Any]])
async def list_project_images(
    project_id: UUID = PathParam(...),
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
        return [
            {
                "id": str(img.id),
                "project_id": str(img.project_id),
                "nombre_archivo_original": img.nombre_archivo_original,
                "hash_sha256": img.hash_sha256,
                "ruta_archivo": img.ruta_archivo,
                "mime_type": img.mime_type,
                "ancho": img.ancho,
                "alto": img.alto,
                "tamano_bytes": img.tamano_bytes,
                "orden": img.orden,
                "estado": img.estado,
                "resultado_ruta": img.resultado_ruta,
                "error_info": img.error_info,
                "created_at": img.created_at.isoformat() if img.created_at else None,
                "updated_at": img.updated_at.isoformat() if img.updated_at else None,
            }
            for img in images
        ]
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
    project_id: UUID = PathParam(...),
    model_id: UUID | None = Query(None, description="ID del modelo del Model Registry para la colorización."),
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
        images_out = [
            {
                "id": str(img.id),
                "nombre_archivo_original": img.nombre_archivo_original,
                "hash_sha256": img.hash_sha256,
                "ruta_archivo": img.ruta_archivo,
                "mime_type": img.mime_type,
                "ancho": img.ancho,
                "alto": img.alto,
                "tamano_bytes": img.tamano_bytes,
                "orden": img.orden,
                "estado": img.estado,
                "resultado_ruta": img.resultado_ruta,
                "error_info": img.error_info,
                "created_at": img.created_at.isoformat() if img.created_at else None,
            }
            for img in images
        ]

        return {
            "id": str(project.id),
            "nombre": project.nombre,
            "descripcion": project.descripcion,
            "processing_mode": project.processing_mode,
            "tipo": None,
            "portada": public_preview_url(project.cover_image),
            "current_stage": project.current_stage,
            "status": project.status,
            "stage_progress": project.stage_progress or [],
            "progreso": _progress_percentage(project.stage_progress),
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


_COMPLEX_ONLY_STAGES: frozenset[str] = frozenset({"analysis", "character", "mask", "approve"})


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
        if not isinstance(stage, str) or stage not in _STAGE_ORDER:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "invalid_stage",
                    "message": f"Etapa inválida: {stage}. Debe ser una de {_STAGE_ORDER}.",
                },
            )

        progress = list(project.stage_progress or [])
        current_idx = _STAGE_ORDER.index(project.current_stage)
        target_idx = _STAGE_ORDER.index(stage)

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
            required_previous = _STAGE_ORDER[:target_idx]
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
            new_current = project.current_stage
            if stage == project.current_stage:
                following = [s for s in _STAGE_ORDER[current_idx + 1 :] if s not in progress]
                new_current = following[0] if following else project.current_stage
            # Si se completó todo, marcar como completado.
            if all(s in progress for s in _STAGE_ORDER):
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
            if project.current_stage == "upload":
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
            "progreso": _progress_percentage(updated.stage_progress),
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
