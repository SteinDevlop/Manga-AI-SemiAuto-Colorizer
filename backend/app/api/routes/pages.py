"""API routes for pages (F08 integration).

Endpoints:
* POST   /api/v1/pages  — upload a monochrome manga page for a project
* GET    /api/v1/pages/{project_id} — list pages of a project
"""

from __future__ import annotations

import mimetypes
import shutil
import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID

from app.api.deps import file_dep, get_session_dep
from app.application.use_cases.create_page import CreatePageInput, CreatePageUseCase
from app.core.config import get_settings
from app.core.exceptions import AppError, ForbiddenError, NotFoundError
from app.core.logging import get_logger
from app.infrastructure.storage.service import StorageService
from app.modules.ingest import IngestError, ingest_inputs, limits_from_settings, save_upload_stream
from app.modules.page_analysis.repositories import PageRepository
from app.modules.projects.repositories import ProjectRepository
from fastapi import APIRouter, Form, HTTPException, UploadFile, status
from fastapi import Path as PathParam
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

router = APIRouter(prefix="/api/v1/pages", tags=["pages"])

ACCEPTED_MIME_TYPES = ["image/png", "image/jpeg", "image/webp"]
MAX_THUMB_SIZE = (400, 400)


@router.post("", status_code=status.HTTP_201_CREATED)
async def upload_page(
    project_id: str = Form(...),
    file: UploadFile = file_dep,
    session: AsyncSession = get_session_dep,
) -> dict[str, Any]:
    """Upload a monochrome manga page and register it under a project.

    The file is validated, stored through the storage service, and a
    ``Page`` record is created. Returns the page metadata.
    """
    logger.info("Subiendo página para el proyecto: %s", project_id)
    # Verify project exists.
    project_repo = ProjectRepository(session)
    if not await project_repo.exists(UUID(project_id)):
        logger.warning("Proyecto no encontrado: %s", project_id)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )

    settings = get_settings()
    limits = limits_from_settings(settings)

    # Copia en streaming a disco y valida por CONTENIDO (el nombre y el
    # Content-Type que declara el cliente no deciden nada).
    workdir = Path(tempfile.mkdtemp(prefix="page_ingest_"))
    try:
        raw = workdir / "upload.bin"
        try:
            await save_upload_stream(file, raw, limits.max_archive_bytes)
        except IngestError as exc:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail={
                    "code": exc.code,
                    "message": exc.message,
                    "max_bytes": limits.max_file_bytes,
                },
            ) from exc
        batch = await run_in_threadpool(
            ingest_inputs, [(file.filename or "pagina", raw)], workdir, limits
        )
        if len(batch.candidates) != 1:
            result = batch.results[0]
            if result.get("kind") == "archive" and len(batch.candidates) > 1:
                code = "single_image_required"
                message = (
                    f"El modo Completo admite una imagen. Este ZIP trae {len(batch.candidates)}; "
                    "usa el modo Rápido o crea un proyecto por imagen."
                )
            else:
                code = str(result.get("code") or "invalid_image")
                message = str(
                    result.get("message")
                    or "No se encontró ninguna imagen válida (PNG, JPEG o WebP)."
                )
                if result.get("kind") == "archive" and not result.get("code"):
                    code, message = "no_valid_images", "El ZIP no contiene ninguna imagen válida."
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": code, "message": message, "details": {"results": batch.results}},
            )
        cand = batch.candidates[0]
        tmp_path = cand.path
        upload_name = cand.display_name
        upload_mime = cand.info.mime
        upload_ext = cand.info.extension
        upload_w, upload_h = cand.info.width, cand.info.height
    except BaseException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise

    try:
        storage = StorageService()
        page_repo = PageRepository(session)

        # Compute hash BEFORE storing to disk.
        hash_sha256 = cand.info.sha256

        # La unicidad es por proyecto: la misma imagen puede existir en otros proyectos.
        existing = await page_repo.get_by_project_hash(UUID(project_id), hash_sha256)
        if existing:
            # Misma imagen, mismo proyecto: devolver la existente (sin duplicar).
            logger.warning(
                "Hash duplicado en el mismo proyecto: %s; se reutiliza la página existente",
                hash_sha256,
            )
            return {
                "id": existing.id,
                "project_id": existing.project_id,
                "nombre_archivo_original": existing.nombre_archivo_original,
                "hash_sha256": existing.hash_sha256,
                "ruta_archivo": existing.ruta_archivo,
                "mime_type": existing.mime_type,
                "ancho": existing.ancho,
                "alto": existing.alto,
                "tamano_bytes": existing.tamano_bytes,
                "estado": existing.estado,
                "created_at": existing.created_at,
            }

        # Store the original page image (only if hash is new).
        saved = storage.save(
            source_path=tmp_path,
            artifact_type="originals",
            original_name=upload_name,
            extension=upload_ext,
        )

        # Create the page record.
        use_case = CreatePageUseCase(project_repo, page_repo)
        page = await use_case.execute(
            CreatePageInput(
                project_id=UUID(project_id),
                nombre_archivo_original=saved["nombre_original"],
                hash_sha256=hash_sha256,
                ruta_archivo=saved["ruta_archivo"],
                mime_type=upload_mime,
                ancho=upload_w,
                alto=upload_h,
                tamano_bytes=saved["tamano_bytes"],
                allow_duplicate_hash=True,
            )
        )

        logger.info("Página subida exitosamente: %s (proyecto: %s)", page.id, project_id)

        # Generar y almacenar una miniatura para usar como portada del proyecto (S2).
        thumbnail_url = None
        try:
            with Image.open(saved["ruta_archivo"]) as img:
                img = img.convert("RGB")
                img.thumbnail(MAX_THUMB_SIZE)
                thumb_tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg")
                img.save(thumb_tmp, format="JPEG", quality=85)
                thumb_tmp.close()
                preview = storage.save(
                    thumb_tmp.name,
                    artifact_type="previews",
                    original_name="thumb.jpg",
                    extension=".jpg",
                )
                try:
                    Path(thumb_tmp.name).unlink(missing_ok=True)
                except Exception:
                    pass
                thumbnail_url = preview["ruta_archivo"]
                await project_repo.update(UUID(project_id), cover_image=thumbnail_url)
        except AppError:
            raise
        except Exception as exc:  # pragma: no cover - thumbnail is best effort
            logger.warning("No se pudo generar la miniatura: %s", exc)

        return {
            "id": page.id,
            "project_id": page.project_id,
            "nombre_archivo_original": page.nombre_archivo_original,
            "hash_sha256": page.hash_sha256,
            "ruta_archivo": page.ruta_archivo,
            "mime_type": page.mime_type,
            "ancho": page.ancho,
            "alto": page.alto,
            "tamano_bytes": page.tamano_bytes,
            "estado": page.estado,
            "created_at": page.created_at,
            "cover_image": thumbnail_url,
        }
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=exc.message,
        ) from exc
    except (AppError, HTTPException):
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al subir página: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to upload page.",
        ) from exc
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


@router.get("/{project_id}")
async def list_pages(
    project_id: str = PathParam(..., description="Project identifier"),
    session: AsyncSession = get_session_dep,
) -> list[dict[str, Any]]:
    """List all pages of a project."""
    try:
        project_repo = ProjectRepository(session)
        if not await project_repo.exists(UUID(project_id)):
            logger.warning("Proyecto no encontrado: %s", project_id)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found.",
            )

        page_repo = PageRepository(session)
        pages = await page_repo.list(project_id=UUID(project_id))
        return [
            {
                "id": str(p.id),
                "project_id": str(p.project_id),
                "nombre_archivo_original": p.nombre_archivo_original,
                "hash_sha256": p.hash_sha256,
                "ruta_archivo": p.ruta_archivo,
                "mime_type": p.mime_type,
                "ancho": p.ancho,
                "alto": p.alto,
                "tamano_bytes": p.tamano_bytes,
                "estado": p.estado,
                "created_at": p.created_at.isoformat() if p.created_at else None,
            }
            for p in pages
        ]
    except HTTPException:
        raise
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al listar páginas del proyecto %s: %s", project_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Error interno al listar páginas.",
        ) from exc  # noqa: B904


@router.get("/{page_id}/content")
async def get_page_content(
    page_id: UUID,
    session: AsyncSession = get_session_dep,
) -> FileResponse:
    """Serve the original page image to authenticated clients for character previews."""
    page = await PageRepository(session).get(page_id)
    if page is None:
        raise NotFoundError("Page not found.")
    path = Path(page.ruta_archivo).resolve()
    storage_root = Path(get_settings().STORAGE_ROOT).resolve()
    if not path.is_relative_to(storage_root):
        raise ForbiddenError("Page path is outside the configured storage directory.")
    if not path.is_file():
        raise NotFoundError("Page image not found.")
    media_type = mimetypes.guess_type(path.name)[0] or page.mime_type or "application/octet-stream"
    return FileResponse(path, media_type=media_type, filename=path.name)
