"""API routes for colorization jobs (F08 integration).

Endpoints:
* POST   /api/v1/colorizations  — create a job and enqueue real inference
* GET    /api/v1/colorizations/{job_id} — fetch job status and result
* GET    /api/v1/colorizations/{job_id}/result — serve the colorized image
* POST   /api/v1/colorizations/{job_id}/cancel — cancel a running colorization job
* POST   /api/v1/colorizations/{job_id}/relaunch — relaunch a failed job with a different model
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

from app.api.deps import get_session_dep
from app.core.exceptions import AppError
from app.core.logging import get_logger
from app.modules.colorization.repositories import ColorizationJobRepository
from app.modules.colorization.reconciliation import cancel_job
from app.modules.colorization.states import is_terminal, is_valid_transition
from app.modules.model_registry.repositories import ModelManifestRepository
from app.modules.page_analysis.models import Analysis
from app.modules.page_analysis.repositories import PageRepository
from app.modules.projects.models import Project
from app.modules.projects.repositories import ProjectRepository
from app.workers.celery_app import celery_app
from fastapi import APIRouter, HTTPException, Path, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = get_logger(__name__)

router = APIRouter(prefix="/api/v1/colorizations", tags=["colorizations"])


_ALLOWED_INFER_SIZES = (512, 768, 1024)


def estimar_ram_mb(infer_size: int) -> int:
    """Estima el consumo de RAM (MB) para una inferencia con el tamaño dado.

    Base: modelo ONNX (~191 MB) + runtime Python + onnxruntime (~150 MB).
    Las activaciones intermedias crecen cuadraticamente con infer_size.
    """
    base_mb = 350
    factor = (infer_size / 512) ** 2
    activaciones_mb = int(150 * factor)
    return base_mb + activaciones_mb


@router.post("", status_code=status.HTTP_202_ACCEPTED)
async def create_colorization(
    analysis_id: UUID,
    model_id: UUID | None = None,
    infer_size: int | None = None,
    session: AsyncSession = get_session_dep,
) -> dict[str, Any]:
    """Create a colorization job for an approved analysis and enqueue inference.

    The analysis must be in ``APPROVED`` state. The job is created in
    ``pending`` state and the real inference task is dispatched to the
    Celery worker queue.

    ``infer_size`` controla la resolución interna de inferencia del modelo ONNX
    (512, 768 o 1024). Mayor tamaño = más nitidez pero más RAM y tiempo.
    """
    analysis_uuid = analysis_id  # validado como UUID por FastAPI (422 si no lo es)
    analysis_id = str(analysis_uuid)
    logger.info("Solicitud de colorización para análisis: %s", analysis_id)

    if infer_size is not None and infer_size not in _ALLOWED_INFER_SIZES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "invalid_infer_size",
                "message": f"infer_size debe ser uno de {_ALLOWED_INFER_SIZES}.",
                "details": {"allowed": list(_ALLOWED_INFER_SIZES)},
            },
        )

    infer_size = infer_size or 768
    ram_estimado_mb = estimar_ram_mb(infer_size)

    job_repo = ColorizationJobRepository(session)

    # Resolve analysis and verify approval.
    try:
        result = await session.execute(select(Analysis).where(Analysis.id == analysis_uuid))
        analysis = result.scalar_one_or_none()
        if analysis is None:
            logger.warning("Análisis no encontrado: %s", analysis_id)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Analysis not found.",
            )
        if str(getattr(analysis, "estado", "")).upper() != "APPROVED":
            logger.warning("Análisis no aprobado: %s (estado: %s)", analysis_id, analysis.estado)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Analysis is not approved. Approve identities, attributes and palettes first.",
            )

        # Proyectos fast no usan análisis: la colorización es por imagen, no por análisis.
        page_repo = PageRepository(session)
        page = await page_repo.get(analysis.page_id)
        if page is not None:
            project_repo = ProjectRepository(session)
            project = await project_repo.get(page.project_id)
            if project is not None and project.processing_mode == "fast":
                logger.warning("Colorización por análisis denegada para proyecto fast: %s", project.id)
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail={
                        "code": "fast_project_cannot_use_complex_feature",
                        "message": "Los proyectos en modo fast no pueden usar colorización basada en análisis. Se procesan imagen por imagen sin pasos de análisis.",
                    },
                )

        # Idempotency: return existing job if one already exists for this analysis.
        # Los trabajos fallidos/cancelados no se reutilizan: permiten reintentar.
        existing = [
            j
            for j in await job_repo.list(analysis_id=UUID(analysis_id))
            if j.estado not in ("failed", "cancelled")
        ]
        if existing:
            job = existing[-1]
            logger.info(
                "Trabajo de colorización existente encontrado: %s (estado: %s)",
                job.id,
                job.estado,
            )
            return {
                "job_id": str(job.id),
                "analysis_id": analysis_id,
                "estado": job.estado,
                "progreso": job.progreso,
                "mensaje": job.mensaje,
                "ruta_resultado": job.ruta_resultado,
                "version_modelo": job.version_modelo,
                "infer_size": job.infer_size,
                "ram_estimado_mb": estimar_ram_mb(job.infer_size or 768),
            }

        manifest_repo = ModelManifestRepository(session)
        manifests = await manifest_repo.list()
        active = [
            m
            for m in manifests
            if m.is_active
            and (m.familia or "").strip().lower()
            in {"colorizacion", "colorización", "colorization"}
        ]
        if not active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "no_active_colorization_model",
                    "message": "No hay modelos activos para colorización. Registra o activa uno en Model Registry.",
                },
            )
        selected = (
            next((m for m in active if m.id == model_id), None)
            if model_id
            else next((m for m in active if m.is_default), active[0])
        )
        if selected is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "model_not_active",
                    "message": "El modelo seleccionado no está activo o no pertenece a colorización.",
                },
            )
        if selected.formato not in {"pt", "onnx"} or not (selected.capacidades or {}).get(
            "ruta_archivo"
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "model_format_not_supported_by_pipeline",
                    "message": "El pipeline de inferencia admite modelos PyTorch (.pt) y ONNX (.onnx) registrados.",
                },
            )
        job = await job_repo.create(
            analysis_id=UUID(analysis_id),
            estado="pending",
            progreso=0,
            mensaje="Queued for colorization",
            version_modelo=selected.version,
            parametros={"model_id": str(selected.id)},
            infer_size=infer_size,
        )

        # Dispatch real inference task to the CPU worker queue.
        # send_task es síncrono (I/O con el broker): se ejecuta en un hilo para
        # no bloquear el event loop y, si el broker no responde, el trabajo se
        # marca como fallido en vez de quedar "pending" para siempre.
        try:
            await asyncio.wait_for(
                asyncio.to_thread(
                    celery_app.send_task,
                    "app.workers.tasks.colorize_page",
                    args=[str(job.id), analysis_id],
                    kwargs={"palette": {}, "model_id": str(selected.id)},
                    retry=False,
                ),
                timeout=5,
            )
        except Exception as exc:
            logger.exception("No se pudo encolar el trabajo %s: %s", job.id, exc)
            await job_repo.update(
                job.id,
                estado="failed",
                mensaje="No se pudo encolar el trabajo (broker no disponible).",
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "code": "queue_unavailable",
                    "message": "No se pudo encolar la colorización. Verifica que Redis/Celery estén activos.",
                },
            ) from exc

        logger.info("Trabajo de colorización creado: %s (análisis: %s)", job.id, analysis_id)
        return {
            "job_id": str(job.id),
            "analysis_id": analysis_id,
            "estado": job.estado,
            "progreso": job.progreso,
            "mensaje": job.mensaje,
            "infer_size": job.infer_size,
            "ram_estimado_mb": ram_estimado_mb,
        }
    except HTTPException:
        raise
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al crear trabajo de colorización: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create colorization job.",
        ) from exc


@router.get("")
async def list_colorizations(
    session: AsyncSession = get_session_dep,
) -> list[dict[str, Any]]:
    """List all colorization jobs."""
    logger.info("Listando trabajos de colorización")
    try:
        job_repo = ColorizationJobRepository(session)
        jobs = await job_repo.list()
        return [
            {
                "job_id": str(job.id),
                "analysis_id": str(job.analysis_id),
                "estado": job.estado,
                "progreso": job.progreso,
                "mensaje": job.mensaje,
                "ruta_resultado": job.ruta_resultado,
                "version_modelo": job.version_modelo,
                "created_at": job.created_at.isoformat() if job.created_at else None,
                "updated_at": job.updated_at.isoformat() if job.updated_at else None,
            }
            for job in jobs
        ]
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al listar trabajos de colorización: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc) or "Failed to list colorization jobs.",
        ) from exc


@router.get("/{job_id}")
async def get_colorization(
    job_id: str = Path(..., description="Colorization job identifier"),
    session: AsyncSession = get_session_dep,
) -> dict[str, Any]:
    """Fetch the status and result of a colorization job."""
    logger.info("Consultando trabajo de colorización: %s", job_id)
    try:
        job_repo = ColorizationJobRepository(session)
        job = await job_repo.get(UUID(job_id))
        if job is None:
            logger.warning("Trabajo de colorización no encontrado: %s", job_id)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Colorization job not found.",
            )
        return {
            "job_id": str(job.id),
            "analysis_id": str(job.analysis_id),
            "estado": job.estado,
            "progreso": job.progreso,
            "mensaje": job.mensaje,
            "ruta_resultado": job.ruta_resultado,
            "version_modelo": job.version_modelo,
            "parametros": job.parametros,
            "infer_size": job.infer_size,
            "ram_estimado_mb": estimar_ram_mb(job.infer_size or 768),
            "created_at": job.created_at.isoformat() if job.created_at else None,
            "updated_at": job.updated_at.isoformat() if job.updated_at else None,
        }
    except HTTPException:
        raise
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al consultar trabajo %s: %s", job_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc) or "Failed to read colorization job.",
        ) from exc


@router.get("/{job_id}/result")
async def get_colorization_result(
    job_id: str = Path(..., description="Colorization job identifier"),
    session: AsyncSession = get_session_dep,
):
    """Serve the colorized result image for a completed job."""
    logger.info("Solicitando resultado de colorización: %s", job_id)
    try:
        job_repo = ColorizationJobRepository(session)
        job = await job_repo.get(UUID(job_id))
        if job is None:
            logger.warning("Trabajo de colorización no encontrado: %s", job_id)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Colorization job not found.",
            )
        if not job.ruta_resultado:
            logger.warning("Resultado no disponible para trabajo: %s", job_id)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No result available for this job.",
            )
        return FileResponse(path=job.ruta_resultado, media_type="image/png")
    except HTTPException:
        raise
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al servir resultado %s: %s", job_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc) or "Failed to serve result.",
        ) from exc


@router.post("/{job_id}/cancel", status_code=status.HTTP_200_OK)
async def cancel_colorization(
    job_id: str = Path(..., description="Colorization job identifier"),
    session: AsyncSession = get_session_dep,
) -> dict[str, Any]:
    """Cancela explícitamente un trabajo de colorización en ejecución.

    Retorna el estado actualizado del trabajo. Solo puede cancelarse
    si no está en estado terminal (completed, failed, cancelled).
    """
    logger.info("Cancelando trabajo de colorización: %s", job_id)
    try:
        # cancel_job crea su propia sesión interna
        cancelled = await cancel_job(job_id)
        if not cancelled:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No se puede cancelar: el trabajo no existe o ya está en estado terminal.",
            )
        # Fetch the updated job state
        job_repo = ColorizationJobRepository(session)
        job = await job_repo.get(UUID(job_id))
        if job is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Trabajo de colorización no encontrado.",
            )
        return {
            "job_id": str(job.id),
            "analysis_id": str(job.analysis_id),
            "estado": job.estado,
            "progreso": job.progreso,
            "mensaje": job.mensaje,
            "ruta_resultado": job.ruta_resultado,
            "version_modelo": job.version_modelo,
        }
    except HTTPException:
        raise
    except AppError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al cancelar trabajo %s: %s", job_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to cancel colorization job.",
        ) from exc


@router.post("/{job_id}/relaunch", status_code=status.HTTP_202_ACCEPTED)
async def relaunch_colorization(
    job_id: str = Path(..., description="Colorization job identifier"),
    new_model_id: UUID | None = None,
    infer_size: int | None = None,
    session: AsyncSession = get_session_dep,
) -> dict[str, Any]:
    """Reintenta un trabajo de colorización con el mismo o un modelo distinto.

    Puede reintentar desde cualquier estado no terminal (``pending``,
    ``preprocessing``, ``colorizing``, ``refining`` o ``failed``). Los trabajos
    atascados en estados activos se marcan como ``failed`` antes de relanzar.
    Si ``new_model_id`` se proporciona, se usará ese modelo; de lo contrario,
    se seleccionará el modelo activo por defecto.

    La transición de estado es: estado_actual → failed → pending, y luego se
    encolará una nueva llamada a colorize_page con el modelo indicado.
    """
    logger.info("Reintentando trabajo de colorización: %s", job_id)
    try:
        job_repo = ColorizationJobRepository(session)
        job = await job_repo.get(UUID(job_id))
        if job is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Trabajo de colorización no encontrado.",
            )
        if job.estado != "failed":
            if is_terminal(job.estado):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"No se puede reintentar el trabajo: está en estado terminal '{job.estado}'.",
                )
            if not is_valid_transition(job.estado, "failed"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"No se puede transicionar de '{job.estado}' a 'failed'.",
                )
            await job_repo.update(
                job_id,
                estado="failed",
                progreso=0,
                mensaje="Trabajo reiniciado: se marcó como failed para relanzamiento.",
            )
        # Determinar el modelo a usar
        manifest_repo = ModelManifestRepository(session)
        manifests = [
            m
            for m in await manifest_repo.list()
            if m.is_active
            and (m.familia or "").strip().lower()
            in {"colorizacion", "colorización", "colorization"}
        ]
        if not manifests:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="No hay modelos activos para colorización. Registra o activa uno en Model Registry.",
            )
        selected_model = None
        if new_model_id:
            selected_model = next(
                (m for m in manifests if m.id == new_model_id), None
            )
            if selected_model is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="El modelo especificado no está activo o no pertenece a colorización.",
                )
        else:
            selected_model = next(
                (m for m in manifests if m.is_default), manifests[0]
            )
        # Validar infer_size si se proporciona
        if infer_size is not None and infer_size not in _ALLOWED_INFER_SIZES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "invalid_infer_size",
                    "message": f"infer_size debe ser uno de {_ALLOWED_INFER_SIZES}.",
                    "details": {"allowed": list(_ALLOWED_INFER_SIZES)},
                },
            )
        infer_size = infer_size or job.infer_size or 768
        # Transición failed → pending
        await job_repo.update(
            job_id,
            estado="pending",
            progreso=0,
            mensaje="Reintento de colorización pendiente",
            version_modelo=selected_model.version,
            parametros={"model_id": str(selected_model.id)},
            infer_size=infer_size,
        )
        # Dispatch real inference task to the CPU worker queue.
        try:
            await asyncio.wait_for(
                asyncio.to_thread(
                    celery_app.send_task,
                    "app.workers.tasks.colorize_page",
                    args=[str(job.id), str(job.analysis_id)],
                    kwargs={"palette": {}, "model_id": str(selected_model.id)},
                    retry=False,
                ),
                timeout=5,
            )
        except Exception as exc:
            logger.exception("No se pudo encolar el relanzamiento %s: %s", job_id, exc)
            await job_repo.update(
                job.id,
                estado="failed",
                mensaje="No se pudo encolar el relanzamiento (broker no disponible).",
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="No se pudo encolar el relanzamiento. Verifica que Redis/Celery estén activos.",
            ) from exc
        logger.info("Trabajo relanzado: %s con modelo %s", job_id, selected_model.id)
        return {
            "job_id": str(job.id),
            "analysis_id": str(job.analysis_id),
            "estado": job.estado,
            "progreso": job.progreso,
            "mensaje": job.mensaje,
            "ruta_resultado": job.ruta_resultado,
            "version_modelo": job.version_modelo,
            "infer_size": job.infer_size,
            "ram_estimado_mb": estimar_ram_mb(job.infer_size or 768),
        }
    except HTTPException:
        raise
    except AppError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except Exception as exc:  # pragma: no cover - infra failure path
        logger.exception("Error al relanzar trabajo %s: %s", job_id, exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to relaunch colorization job.",
        ) from exc
