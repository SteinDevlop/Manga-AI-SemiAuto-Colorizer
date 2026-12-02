"""Orden de etapas por modo de procesamiento.

* ``complex``: pipeline completo con análisis, personajes, máscaras y aprobación.
* ``fast``: salta todo el análisis (subida -> colorización -> exportación).

Funciones puras, sin dependencias de base de datos, para poder probarlas sin
infraestructura.
"""

from __future__ import annotations

from collections.abc import Iterable

STAGE_ORDER_COMPLEX: tuple[str, ...] = (
    "upload",
    "analysis",
    "character",
    "mask",
    "approve",
    "colorize",
    "export",
)
STAGE_ORDER_FAST: tuple[str, ...] = ("upload", "colorize", "export")

#: Etapas que solo existen en el modo ``complex``.
COMPLEX_ONLY_STAGES: frozenset[str] = frozenset({"analysis", "character", "mask", "approve"})


def stage_order_for(processing_mode: str | None) -> list[str]:
    """Devuelve el orden de etapas del modo indicado (``complex`` por defecto)."""
    if processing_mode == "fast":
        return list(STAGE_ORDER_FAST)
    return list(STAGE_ORDER_COMPLEX)


def progress_percentage(stage_progress: Iterable[str] | None, processing_mode: str | None) -> int:
    """Porcentaje de avance según las etapas del modo del proyecto."""
    order = stage_order_for(processing_mode)
    done = len({s for s in (stage_progress or []) if s in order})
    return int(round(done / len(order) * 100))


def effective_current_stage(
    current_stage: str | None,
    stage_progress: Iterable[str] | None,
    processing_mode: str | None,
) -> str:
    """Etapa actual válida para el modo.

    Si la etapa guardada no pertenece al orden del modo (proyectos fast
    creados antes de existir un orden propio quedaron en ``analysis``), se
    devuelve la primera etapa pendiente del modo.
    """
    order = stage_order_for(processing_mode)
    if current_stage in order:
        return str(current_stage)
    done = set(stage_progress or [])
    for stage in order:
        if stage not in done:
            return stage
    return order[-1]
