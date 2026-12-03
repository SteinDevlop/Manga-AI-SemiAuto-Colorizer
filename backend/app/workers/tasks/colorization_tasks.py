"""Celery tasks for the colorization pipeline.

Two orchestration tasks are defined:

* :func:`analyze_page` — CPU-bound stage analysis. Simulates page analysis
  progressing 0 to 100 in stages, recording stage/message/timestamp via
  Celery ``update_state`` events.
* :func:`colorize_page` — GPU-bound colorization conditioned on an analysis.
  Simulates staged colorization, records simulated VRAM/duration, and
  returns result path and model version.

Both tasks accept only serializable identifiers (strings) and optional
parameter dicts -- never ORM objects or binary payloads. They are idempotent:
when a job is already in a terminal state the task returns without
regenerating artifacts. Heavy inference is intentionally not executed here
(a real GPU adapter is pending for P8).
"""

from __future__ import annotations

import asyncio
import gc
import os
import time
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from app.ai_engine.adapters.onnx.colorization_engine import OnnxColorizationEngine
from app.ai_engine.adapters.real.colorization_engine import (
    ModelUnavailableError,
    RealColorizationEngine,
)
from app.core.exceptions import AppError, ConflictError, InternalError, NotFoundError
from app.core.logging import get_logger
from app.infrastructure.database.session import async_session_factory as async_session
from app.infrastructure.storage.service import StorageService
from app.modules.colorization.repositories import ColorizationJobRepository
from app.modules.colorization.states import is_terminal, is_valid_transition
from app.modules.images.models import (
    IMAGE_STATUS_DONE,
    IMAGE_STATUS_FAILED,
    IMAGE_STATUS_PROCESSING,
)
from app.modules.images.repositories import ImageRepository
from app.modules.page_analysis.models import Analysis
from app.modules.projects.models import Page
from app.workers.celery_app import celery_app
from celery import Task
from sqlalchemy import select

logger = get_logger(__name__)

#: Simulated per-stage durations (seconds) for analyze_page.
ANALYZE_STAGES: list[tuple[str, int, str]] = [
    ("loading", 5, "Loading page metadata"),
    ("hashing", 10, "Computing page hash"),
    ("normalizing", 15, "Normalizing page image"),
    ("panels", 20, "Detecting panels"),
    ("finalizing", 10, "Finalizing analysis"),
]

#: Simulated per-stage durations (seconds) for colorize_page.
COLORIZE_STAGES: list[tuple[str, int, str]] = [
    ("segmentation", 15, "Running segmentation"),
    ("coloring", 30, "Applying model colorization"),
    ("refining", 20, "Refining color output"),
    ("finalizing", 10, "Finalizing result"),
]


def _run_async(coro) -> Any:
    """Ejecutar una corrutina de forma segura dentro de un worker de Celery.

    Celery ya puede tener un event loop activo, por lo que ``_run_async()``
    fallaría con "Future attached to a different loop". Esta helper obtiene
    el loop existente o crea uno nuevo y ejecuta la corrutina hasta completarla.
    """
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    return loop.run_until_complete(coro)


def _now_iso() -> str:
    """Return current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _progress_event(
    *,
    job_id: str,
    stage: str,
    progress: int,
    message: str,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Build a JSON-serializable progress event payload."""
    event: dict[str, Any] = {
        "job_id": job_id,
        "stage": stage,
        "progress": progress,
        "message": message,
        "timestamp": _now_iso(),
    }
    if task_id is not None:
        event["task_id"] = task_id
    return event


async def _fetch_job(job_id: str) -> Any:
    """Fetch the :class:`ColorizationJob` for ``job_id``.

    Returns ``None`` when the job does not exist. Uses a short-lived async
    session so the task does not hold a DB connection across sleeps.
    """
    async with async_session() as session:
        repo = ColorizationJobRepository(session)
        return await repo.get(job_id)


async def _fetch_colorization_model(model_id: str) -> Any:
    """Resolve an active colorization manifest selected when the job was created."""
    from app.modules.model_registry.repositories import ModelManifestRepository

    async with async_session() as session:
        manifest = await ModelManifestRepository(session).get(manifest_id=UUID(model_id))
        if manifest is None or not manifest.is_active:
            raise NotFoundError(message="El modelo seleccionado ya no existe o está inactivo.")
        if (manifest.familia or "").strip().lower() not in {
            "colorizacion",
            "colorización",
            "colorization",
        }:
            raise ConflictError(
                message="El modelo seleccionado no pertenece a la tarea de colorización."
            )
        if manifest.formato not in {"pt", "onnx"} or not (manifest.capacidades or {}).get(
            "ruta_archivo"
        ):
            raise ConflictError(
                message="El pipeline de colorización requiere un modelo local (.pt o .onnx) registrado."
            )
        return {
            "path": manifest.capacidades["ruta_archivo"],
            "version": manifest.version,
            "formato": manifest.formato,
        }


async def _update_job(
    job_id: str,
    *,
    estado: str | None = None,
    progreso: int | None = None,
    mensaje: str | None = None,
    ruta_resultado: str | None = None,
    version_modelo: str | None = None,
    parametros: dict[str, Any] | None = None,
) -> Any:
    """Persist progress/state to the job row and return the updated job."""
    async with async_session() as session:
        repo = ColorizationJobRepository(session)
        kwargs: dict[str, Any] = {}
        if estado is not None:
            kwargs["estado"] = estado
        if progreso is not None:
            kwargs["progreso"] = progreso
        if mensaje is not None:
            kwargs["mensaje"] = mensaje
        if ruta_resultado is not None:
            kwargs["ruta_resultado"] = ruta_resultado
        if version_modelo is not None:
            kwargs["version_modelo"] = version_modelo
        if parametros is not None:
            kwargs["parametros"] = parametros
        return await repo.update(job_id, **kwargs)


def _record_progress(
    self: Task,
    *,
    job_id: str,
    stage: str,
    progress: int,
    message: str,
) -> None:
    """Emit a Celery PROGRESS event with job_id, stage, progress, message."""
    self.update_state(
        state="PROGRESS",
        meta=_progress_event(
            job_id=job_id,
            stage=stage,
            progress=progress,
            message=message,
            task_id=self.request.id,
        ),
    )


def _simulate_stage(duration_seconds: int) -> None:
    """Sleep for a simulated stage duration without blocking the event loop."""
    time.sleep(duration_seconds)


async def _resolve_image_path(analysis_id: str) -> str:
    """Resolve the original page image path from the linked analysis."""
    async with async_session() as session:
        analysis_result = await session.execute(select(Analysis).where(Analysis.id == analysis_id))
        analysis_row = analysis_result.scalar_one_or_none()
        if analysis_row is None:
            raise NotFoundError(
                message=f"Analysis {analysis_id} not found",
                details={"analysis_id": analysis_id},
            )
        page_id = analysis_row.page_id

        page_result = await session.execute(select(Page).where(Page.id == page_id))
        page_row = page_result.scalar_one_or_none()
        if page_row is None:
            raise NotFoundError(
                message=f"Page {page_id} not found",
                details={"page_id": str(page_id)},
            )
        return page_row.ruta_archivo


class ColorizationTask(Task):
    """Base task class with idempotency guards shared by analyze/colorize."""

    abstract = True

    def _ensure_terminal_guard(self, job_id: str, current_state: str) -> None:
        """Raise :class:`ConflictError` if the job is already terminal.

        Idempotency: a completed/failed/cancelled job must not be reworked.
        """
        if is_terminal(current_state):
            raise ConflictError(
                message=f"Job {job_id} is already in terminal state '{current_state}'",
                details={"job_id": job_id, "state": current_state},
            )


@celery_app.task(
    bind=True,
    name="app.workers.tasks.analyze_page",
    base=ColorizationTask,
    queue="WORKER_CPU_QUEUES",
    acks_late=True,
    reject_on_worker_lost=True,
)
def analyze_page(self: Task, page_id: str, analysis_id: str) -> dict[str, Any]:
    """Analyze a page (CPU).

    Simulates staged analysis progressing 0 to 100. Emits Celery PROGRESS
    events carrying job_id, stage, progress, message, timestamp. Idempotent:
    when the job is already completed the task returns without duplicating
    work.

    Args:
        page_id: Serializable page identifier.
        analysis_id: Serializable analysis identifier (used as the job id).

    Returns:
        A JSON-serializable dict with analysis result metadata.
    """
    job_id = analysis_id
    task_id = self.request.id

    # Idempotency: check current job state before doing any work.
    try:
        job = _run_async(_fetch_job(job_id))
    except Exception as exc:  # pragma: no cover - infra failure path
        raise InternalError(
            message="Failed to read job state",
            details={"job_id": job_id, "error": str(exc)},
        ) from exc

    if job is None:
        raise NotFoundError(
            message=f"Job {job_id} not found",
            details={"job_id": job_id},
        )

    current_state = getattr(job, "estado", "pending")
    if is_terminal(current_state):
        return {
            "job_id": job_id,
            "status": "skipped",
            "reason": f"Job already in terminal state '{current_state}'",
            "state": current_state,
            "task_id": task_id,
        }

    if not is_valid_transition(current_state, "preprocessing"):
        raise ConflictError(
            message=f"Cannot analyze job {job_id} from state '{current_state}'",
            details={"job_id": job_id, "state": current_state},
        )

    # Mark the job as actively preprocessing.
    try:
        _run_async(
            _update_job(
                job_id,
                estado="preprocessing",
                progreso=0,
                mensaje="Starting analysis",
                parametros={"page_id": page_id, "analysis_id": analysis_id},
            )
        )
    except Exception as exc:  # pragma: no cover - infra failure path
        raise InternalError(
            message="Failed to initialize job progress",
            details={"job_id": job_id, "error": str(exc)},
        ) from exc

    progress = 0
    total_stages = len(ANALYZE_STAGES)
    stage_results: list[dict[str, Any]] = []

    try:
        for index, (stage, duration, message) in enumerate(ANALYZE_STAGES, start=1):
            _simulate_stage(duration)
            progress = int(round(index / total_stages * 100))
            _record_progress(
                self,
                job_id=job_id,
                stage=stage,
                progress=progress,
                message=message,
            )
            stage_results.append(
                {
                    "stage": stage,
                    "progress": progress,
                    "message": message,
                    "timestamp": _now_iso(),
                }
            )

            # Persist progress after each stage so workers can recover.
            try:
                _run_async(
                    _update_job(
                        job_id,
                        estado="preprocessing",
                        progreso=progress,
                        mensaje=message,
                    )
                )
            except Exception as exc:  # pragma: no cover - infra failure path
                raise InternalError(
                    message="Failed to persist progress",
                    details={"job_id": job_id, "stage": stage, "error": str(exc)},
                ) from exc

        # Transition to completed.
        try:
            _run_async(
                _update_job(
                    job_id,
                    estado="completed",
                    progreso=100,
                    mensaje="Analysis completed",
                )
            )
        except Exception as exc:  # pragma: no cover - infra failure path
            raise InternalError(
                message="Failed to mark job completed",
                details={"job_id": job_id, "error": str(exc)},
            ) from exc

        result: dict[str, Any] = {
            "job_id": job_id,
            "status": "completed",
            "state": "completed",
            "progress": 100,
            "page_id": page_id,
            "analysis_id": analysis_id,
            "stages": stage_results,
            "task_id": task_id,
            "finished_at": _now_iso(),
        }
        return result

    except ConflictError:
        raise
    except AppError:
        raise
    except Exception as exc:  # pragma: no cover - unexpected failure path
        try:
            _run_async(
                _update_job(
                    job_id,
                    estado="failed",
                    mensaje=f"Analysis failed: {exc}",
                )
            )
        except Exception:  # pragma: no cover - best-effort failure record
            pass
        raise InternalError(
            message="Analysis failed",
            details={"job_id": job_id, "error": str(exc)},
        ) from exc


@celery_app.task(
    bind=True,
    name="app.workers.tasks.colorize_page",
    base=ColorizationTask,
    queue="WORKER_CPU_QUEUES",
    acks_late=True,
    reject_on_worker_lost=True,
)
def colorize_page(
    self: Task,
    job_id: str,
    analysis_id: str,
    palette: dict[str, Any] | None = None,
    model_id: str | None = None,
) -> dict[str, Any]:
    """Colorize a page conditioned on an analysis (GPU).

    Simulates staged colorization progressing 0 to 100, records simulated
    VRAM/duration per stage, and returns result path and model version.
    Idempotent: when the job is already completed the task returns without
    regenerating artifacts.

    Args:
        job_id: Serializable colorization job identifier.
        analysis_id: Serializable analysis identifier the colorization is
            conditioned on.
        palette: Optional color palette parameters (JSON-serializable).

    Returns:
        A JSON-serializable dict with result path and model version.
    """
    task_id = self.request.id

    # Idempotency: check current job state before doing any work.
    try:
        job = _run_async(_fetch_job(job_id))
    except Exception as exc:  # pragma: no cover - infra failure path
        raise InternalError(
            message="Failed to read job state",
            details={"job_id": job_id, "error": str(exc)},
        ) from exc

    if job is None:
        raise NotFoundError(
            message=f"Job {job_id} not found",
            details={"job_id": job_id},
        )

    current_state = getattr(job, "estado", "pending")
    if is_terminal(current_state):
        return {
            "job_id": job_id,
            "status": "skipped",
            "reason": f"Job already in terminal state '{current_state}'",
            "state": current_state,
            "task_id": task_id,
        }

    if not is_valid_transition(current_state, "colorizing"):
        raise ConflictError(
            message=f"Cannot colorize job {job_id} from state '{current_state}'",
            details={"job_id": job_id, "state": current_state},
        )

    # Resolve the exact registry model chosen by the user; never silently fall back.
    if not model_id:
        raise ConflictError(
            message="No se indicó un modelo del Model Registry para esta colorización."
        )
    try:
        selected_model = _run_async(_fetch_colorization_model(model_id))
    except Exception as exc:
        _run_async(_update_job(job_id, estado="failed", mensaje=str(exc)))
        raise

    # Mark the job as actively colorizing.
    try:
        _run_async(
            _update_job(
                job_id,
                estado="colorizing",
                progreso=0,
                mensaje="Starting colorization",
                version_modelo=selected_model["version"],
                parametros={
                    "analysis_id": analysis_id,
                    "palette": palette or {},
                    "model_id": model_id,
                },
            )
        )
    except Exception as exc:  # pragma: no cover - infra failure path
        raise InternalError(
            message="Failed to initialize job progress",
            details={"job_id": job_id, "error": str(exc)},
        ) from exc

    # Resolve the original page image path from the linked analysis.
    try:
        image_path = _run_async(_resolve_image_path(analysis_id))
    except NotFoundError:
        raise
    except Exception as exc:  # pragma: no cover - infra failure path
        raise InternalError(
            message="Failed to resolve input image path",
            details={"job_id": job_id, "error": str(exc)},
        ) from exc

    # Run real inference with the local U-Net (CPU .pt) or ONNX model.
    # Para .onnx se usa OnnxColorizationEngine (inspirado en manga-light-colorizer).
    # infer_size se lee del trabajo (configurable desde el frontend; default 768).
    modelo_formato = selected_model.get("formato", "pt")
    infer_size = int(getattr(job, "infer_size", None) or 768)
    if modelo_formato == "onnx":
        engine = OnnxColorizationEngine(
            checkpoint_path=selected_model["path"],
            model_version=selected_model["version"],
            infer_size=infer_size,
            ort_device="cpu",
        )
    else:
        engine = RealColorizationEngine(
            checkpoint_path=selected_model["path"],
            model_version=selected_model["version"],
            model_format=modelo_formato,
        )
    try:
        # Pasar los inputs opcionales SAM y WD14 al engine
        # Estos se pondrán None por defecto y el engine los rellenará con ceros
        engine_result = engine.colorize(
            image_path=image_path,
            mask_references=[],
            palette=palette or {},
        )
    except ModelUnavailableError as exc:
        try:
            _run_async(
                _update_job(
                    job_id,
                    estado="failed",
                    mensaje=f"Model unavailable: {exc.reason}",
                )
            )
        except Exception:  # pragma: no cover - best-effort failure record
            pass
        raise InternalError(
            message="Colorization model unavailable",
            details={"job_id": job_id, "error": str(exc)},
        ) from exc
    except Exception as exc:  # pragma: no cover - inference failure path
        try:
            _run_async(
                _update_job(
                    job_id,
                    estado="failed",
                    mensaje=f"Colorization failed: {exc}",
                )
            )
        except Exception:  # pragma: no cover - best-effort failure record
            pass
        raise InternalError(
            message="Colorization failed",
            details={"job_id": job_id, "error": str(exc)},
        ) from exc

    # Persist result artifact via storage service and mark job completed.
    # OnnxColorizationEngine ya guarda el resultado vía StorageService
    # interno y retorna artifact_id; en ese caso no se guarda dos veces.
    engine_params = engine_result.get("parametros", {}) or {}
    already_stored = bool(engine_params.get("artifact_id"))
    if already_stored:
        saved = {
            "ruta_archivo": engine_result["ruta_resultado"],
            "artifact_id": engine_params["artifact_id"],
            "hash_sha256": engine_params.get("storage_hash"),
        }
    else:
        storage = StorageService()
        try:
            saved = storage.save(
                source_path=engine_result["ruta_resultado"],
                artifact_type="results",
                original_name=f"colorized_{job_id}.png",
            )
        except Exception as exc:  # pragma: no cover - storage failure path
            try:
                _run_async(
                    _update_job(
                        job_id,
                        estado="failed",
                        mensaje=f"Failed to store result: {exc}",
                    )
                )
            except Exception:  # pragma: no cover - best-effort failure record
                pass
            raise InternalError(
                message="Failed to store colorization result",
                details={"job_id": job_id, "error": str(exc)},
            ) from exc

    try:
        _run_async(
            _update_job(
                job_id,
                estado="completed",
                progreso=100,
                mensaje="Colorization completed",
                ruta_resultado=saved["ruta_archivo"],
                version_modelo=engine_result["version_modelo"],
                parametros={
                    **engine_result["parametros"],
                    "storage_artifact_id": saved["artifact_id"],
                    "storage_hash": saved["hash_sha256"],
                },
            )
        )
    except Exception as exc:  # pragma: no cover - infra failure path
        raise InternalError(
            message="Failed to mark job completed",
            details={"job_id": job_id, "error": str(exc)},
        ) from exc

    result: dict[str, Any] = {
        "job_id": job_id,
        "status": "completed",
        "state": "completed",
        "progress": 100,
        "analysis_id": analysis_id,
        "ruta_resultado": saved["ruta_archivo"],
        "version_modelo": engine_result["version_modelo"],
        "artifact_id": saved["artifact_id"],
        "storage_hash": saved["hash_sha256"],
        "palette": palette or {},
        "task_id": task_id,
        "finished_at": _now_iso(),
    }
    return result


async def _fetch_image(image_id: str) -> Any:
    """Fetch the :class:`Image` for ``image_id``."""
    async with async_session() as session:
        repo = ImageRepository(session)
        return await repo.get(UUID(image_id))


async def _update_image(
    image_id: str,
    *,
    estado: str | None = None,
    resultado_ruta: str | None = None,
    error_info: str | None = None,
) -> Any:
    """Persist status/result/error on an image row."""
    async with async_session() as session:
        repo = ImageRepository(session)
        kwargs: dict[str, Any] = {}
        if estado is not None:
            kwargs["estado"] = estado
        if resultado_ruta is not None:
            kwargs["resultado_ruta"] = resultado_ruta
        if error_info is not None:
            kwargs["error_info"] = error_info
        return await repo.update(UUID(image_id), **kwargs)


def _release_memory() -> None:
    """Libera memoria tras cada imagen: garbage collection y caché de frameworks."""
    gc.collect()
    try:
        import torch  # type: ignore

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _describe_error(exc: BaseException) -> str:
    """Devuelve la causa completa y accionable de un fallo.

    ``AppError.__str__`` devuelve únicamente ``message``; la causa real de un
    ``InternalError`` vive en ``details["error"]``. Persistir solo el mensaje
    deja al usuario con un "Colorization failed" sin nada que diagnosticar.
    """
    message = str(exc) or exc.__class__.__name__
    details = getattr(exc, "details", None)
    if isinstance(details, dict):
        cause = details.get("error")
        if cause and str(cause) not in message:
            return f"{message}: {cause}"
    return message


def _ensure_model_file_exists(model_path: str) -> None:
    """Falla con un mensaje accionable si el binario del modelo no está.

    El worker solo puede inferir si ve el mismo volumen de modelos que la API.
    Cuando la ruta del Model Registry apunta a un archivo que el worker no
    monta, el fallo nativo es un ``FileNotFoundError`` críptico.
    """
    if os.path.isfile(model_path):
        return
    raise InternalError(
        message=(
            f"El archivo del modelo no está disponible en el worker: {model_path}. "
            "Comprueba que la API y el worker comparten el volumen de modelos."
        ),
        details={"model_path": model_path},
    )


def _resolve_colorization_model(model_id: str) -> dict[str, Any]:
    """Resolve an active colorization manifest from the Model Registry."""
    from app.modules.model_registry.repositories import ModelManifestRepository

    try:
        from app.core.exceptions import ConflictError, NotFoundError

        async def _resolve() -> dict[str, Any]:
            async with async_session() as session:
                manifest = await ModelManifestRepository(session).get(manifest_id=UUID(model_id))
                if manifest is None or not manifest.is_active:
                    raise NotFoundError(
                        message="El modelo seleccionado ya no existe o está inactivo."
                    )
                if (manifest.familia or "").strip().lower() not in {
                    "colorizacion",
                    "colorización",
                    "colorization",
                }:
                    raise ConflictError(
                        message="El modelo seleccionado no pertenece a la tarea de colorización."
                    )
                if manifest.formato not in {"pt", "onnx"} or not (manifest.capacidades or {}).get(
                    "ruta_archivo"
                ):
                    raise ConflictError(
                        message="El pipeline de colorización requiere un modelo local (.pt o .onnx) registrado."
                    )
                return {
                    "path": manifest.capacidades["ruta_archivo"],
                    "version": manifest.version,
                    "formato": manifest.formato,
                }

        return _run_async(_resolve())
    except (NotFoundError, ConflictError):
        raise
    except Exception as exc:  # pragma: no cover - infra failure
        raise InternalError(
            message="Failed to resolve colorization model",
            details={"error": str(exc)},
        ) from exc


def _run_single_colorization(
    image_id: str,
    image_path: str,
    model_id: str,
    infer_size: int,
) -> dict[str, Any]:
    """Ejecuta la colorización de una única imagen (lógica compartida).

    No usa Celery: puede llamarse directamente desde ``process_fast_project``
    sin riesgo de deadlock. Actualiza el estado de la imagen y libera memoria
    antes de retornar.
    """
    # Mark as processing.
    _run_async(
        _update_image(
            image_id,
            estado=IMAGE_STATUS_PROCESSING,
        )
    )

    selected_model = _resolve_colorization_model(model_id)
    try:
        _ensure_model_file_exists(selected_model["path"])
    except InternalError as exc:
        _run_async(_update_image(image_id, estado=IMAGE_STATUS_FAILED, error_info=str(exc)))
        raise

    modelo_formato = selected_model.get("formato", "pt")
    if modelo_formato == "onnx":
        engine = OnnxColorizationEngine(
            checkpoint_path=selected_model["path"],
            model_version=selected_model["version"],
            infer_size=int(infer_size),
            ort_device="cpu",
        )
    else:
        engine = RealColorizationEngine(
            checkpoint_path=selected_model["path"],
            model_version=selected_model["version"],
            model_format=modelo_formato,
        )

    try:
        engine_result = engine.colorize(
            image_path=image_path,
            mask_references=[],
            palette={},
        )
    except ModelUnavailableError as exc:
        _run_async(
            _update_image(
                image_id, estado=IMAGE_STATUS_FAILED, error_info=f"Model unavailable: {exc.reason}"
            )
        )
        raise InternalError(
            message="Colorization model unavailable",
            details={"image_id": image_id, "error": str(exc)},
        ) from exc
    except Exception as exc:
        logger.exception(
            "Colorization failed for image %s (model=%s): %s",
            image_id,
            selected_model.get("path"),
            exc,
        )
        _run_async(
            _update_image(
                image_id, estado=IMAGE_STATUS_FAILED, error_info=f"Colorization failed: {exc}"
            )
        )
        raise InternalError(
            message="Colorization failed",
            details={"image_id": image_id, "error": str(exc)},
        ) from exc

    # Persist result via storage service.
    engine_params = engine_result.get("parametros", {}) or {}
    already_stored = bool(engine_params.get("artifact_id"))
    if already_stored:
        saved = {
            "ruta_archivo": engine_result["ruta_resultado"],
            "artifact_id": engine_params["artifact_id"],
            "hash_sha256": engine_params.get("storage_hash"),
        }
    else:
        storage = StorageService()
        try:
            saved = storage.save(
                source_path=engine_result["ruta_resultado"],
                artifact_type="results",
                original_name=f"colorized_{image_id}.png",
            )
        except Exception as exc:
            _run_async(
                _update_image(
                    image_id,
                    estado=IMAGE_STATUS_FAILED,
                    error_info=f"Failed to store result: {exc}",
                )
            )
            raise InternalError(
                message="Failed to store colorization result",
                details={"image_id": image_id, "error": str(exc)},
            ) from exc

    # Mark image done and release memory.
    _run_async(
        _update_image(
            image_id,
            estado=IMAGE_STATUS_DONE,
            resultado_ruta=saved["ruta_archivo"],
            error_info=None,
        )
    )
    _release_memory()

    return {
        "image_id": image_id,
        "status": "completed",
        "state": IMAGE_STATUS_DONE,
        "progress": 100,
        "ruta_resultado": saved["ruta_archivo"],
        "version_modelo": engine_result["version_modelo"],
        "artifact_id": saved["artifact_id"],
        "storage_hash": saved["hash_sha256"],
    }


@celery_app.task(
    bind=True,
    name="app.workers.tasks.colorize_image",
    base=ColorizationTask,
    queue="WORKER_CPU_QUEUES",
    acks_late=True,
    reject_on_worker_lost=True,
)
def colorize_image(
    self: Task,
    image_id: str,
    model_id: str,
    infer_size: int = 768,
) -> dict[str, Any]:
    """Colorize a single image (fast mode), skipping all analysis steps.

    Runs only the colorization model. Updates the image row:
    pending -> queued -> processing -> done | failed.

    Heavy inference runs here; memory is released before returning so the
    next image (in the same or another project) starts with a clean budget.
    """
    task_id = self.request.id

    # Idempotency: fetch current image state.
    try:
        image = _run_async(_fetch_image(image_id))
    except Exception as exc:  # pragma: no cover - infra failure path
        raise InternalError(
            message="Failed to read image state",
            details={"image_id": image_id, "error": str(exc)},
        ) from exc

    if image is None:
        raise NotFoundError(
            message=f"Image {image_id} not found",
            details={"image_id": image_id},
        )

    current_state = getattr(image, "estado", "pending")
    if current_state in {IMAGE_STATUS_DONE, IMAGE_STATUS_FAILED}:
        return {
            "image_id": image_id,
            "status": "skipped",
            "reason": f"Image already in terminal state '{current_state}'",
            "state": current_state,
            "task_id": task_id,
        }

    if not model_id:
        _run_async(
            _update_image(
                image_id,
                estado=IMAGE_STATUS_FAILED,
                error_info="No se indicó un modelo del Model Registry.",
            )
        )
        raise ConflictError(
            message="No se indicó un modelo del Model Registry para esta colorización."
        )

    try:
        return _run_single_colorization(
            image_id=image_id,
            image_path=image.ruta_archivo,
            model_id=model_id,
            infer_size=infer_size,
        )
    except (ConflictError, InternalError, NotFoundError):
        raise
    except Exception as exc:  # pragma: no cover - unexpected failure
        raise InternalError(
            message="Colorization failed",
            details={"image_id": image_id, "error": str(exc)},
        ) from exc


@celery_app.task(
    bind=True,
    name="app.workers.tasks.process_fast_project",
    base=ColorizationTask,
    queue="WORKER_CPU_QUEUES",
    acks_late=True,
    reject_on_worker_lost=True,
)
def process_fast_project(
    self: Task,
    project_id: str,
    model_id: str,
    infer_size: int = 768,
) -> dict[str, Any]:
    """Process all images of a fast project sequentially.

    Runs one colorization per image in persisted ``orden`` order, calling the
    colorization logic directly (no Celery subtask, avoiding deadlock on the
    concurrency=1 worker). Only one image is in memory at any time; memory is
    released after each. A failed image is marked ``failed`` and the batch
    continues with the next.

    This task runs on the GPU worker (concurrency=1), so images from different
    projects never run in parallel.
    """
    task_id = self.request.id

    # Fetch the project and its images in orden order.
    try:
        from app.modules.projects.repositories import ProjectRepository

        async def _load() -> list:
            async with async_session() as session:
                project = await ProjectRepository(session).get(UUID(project_id))
                if project is None:
                    raise NotFoundError(message=f"Project {project_id} not found.")
                if project.processing_mode != "fast":
                    raise ConflictError(
                        message=f"Project {project_id} is not a fast project.",
                        details={"project_id": project_id, "mode": project.processing_mode},
                    )
                image_repo = ImageRepository(session)
                images = await image_repo.list_by_project(UUID(project_id))
                return images

        images = _run_async(_load())
    except Exception as exc:  # pragma: no cover - infra failure
        raise InternalError(
            message="Failed to load project images",
            details={"project_id": project_id, "error": str(exc)},
        ) from exc

    # Las imágenes ya colorizadas no se reprocesan (reintentos y subidas incrementales).
    images_sorted = sorted(
        (img for img in images if img.estado != IMAGE_STATUS_DONE), key=lambda img: img.orden
    )
    total = len(images_sorted)
    done_count = 0
    failed_count = 0
    results: list[dict[str, Any]] = []

    for index, image in enumerate(images_sorted, start=1):
        image_id = str(image.id)

        # Mark as queued.
        try:
            _run_async(_update_image(image_id, estado="queued"))
        except Exception:  # pragma: no cover - infra failure
            pass

        # Emit progress event.
        self.update_state(
            state="PROGRESS",
            meta=_progress_event(
                job_id=project_id,
                stage="colorizing",
                progress=int(round((index - 1) / total * 100)) if total else 100,
                message=f"Processing image {index}/{total}: {image.nombre_archivo_original}",
                task_id=task_id,
            ),
        )

        # Run colorization directly (no Celery subtask -> no deadlock).
        try:
            color_result = _run_single_colorization(
                image_id=image_id,
                image_path=image.ruta_archivo,
                model_id=model_id,
                infer_size=int(infer_size),
            )
        except Exception as exc:
            # Mark this image as failed and continue with the next.
            error_msg = _describe_error(exc)
            logger.exception(
                "Image %s failed during fast colorization (model=%s): %s",
                image_id,
                model_id,
                error_msg,
            )
            try:
                _run_async(
                    _update_image(
                        image_id,
                        estado=IMAGE_STATUS_FAILED,
                        error_info=error_msg,
                    )
                )
            except Exception:  # pragma: no cover - best effort
                pass
            failed_count += 1
            results.append(
                {
                    "image_id": image_id,
                    "nombre_archivo_original": image.nombre_archivo_original,
                    "orden": image.orden,
                    "status": "failed",
                    "error": error_msg,
                },
            )
            continue

        done_count += 1
        results.append(
            {
                "image_id": image_id,
                "nombre_archivo_original": image.nombre_archivo_original,
                "orden": image.orden,
                "status": "done",
                "ruta_resultado": color_result.get("ruta_resultado"),
                "version_modelo": color_result.get("version_modelo"),
            },
        )

    # Final progress.
    self.update_state(
        state="PROGRESS",
        meta=_progress_event(
            job_id=project_id,
            stage="completed",
            progress=100,
            message=f"Processed {total} images: {done_count} done, {failed_count} failed.",
            task_id=task_id,
        ),
    )

    return {
        "project_id": project_id,
        "status": "completed",
        "total": total,
        "done": done_count,
        "failed": failed_count,
        "results": results,
        "task_id": task_id,
        "finished_at": _now_iso(),
    }
