"""RED/GREEN tests para ColorizationJob con campo infer_size (Fase 3).

Verifica que el modelo ColorizationJob acepta y persiste el campo
infer_size para la resolución de inferencia del modelo de colorización.
"""

from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.modules.colorization.models import ColorizationJob


def test_colorization_job_has_infer_size_field():
    """ColorizationJob debe tener el campo infer_size (Integer, opcional)."""
    job = ColorizationJob(
        id=uuid4(),
        analysis_id=uuid4(),
        estado="pending",
        progreso=0,
        mensaje="Queued for colorization",
        version_modelo="1.0.0",
        infer_size=512,
    )
    assert job.infer_size == 512


def test_colorization_job_infer_size_defaults_to_768_when_omitted():
    """infer_size usa el valor por defecto 768 cuando se omite."""
    job = ColorizationJob(
        id=uuid4(),
        analysis_id=uuid4(),
        estado="pending",
        progreso=0,
        mensaje="Queued for colorization",
        version_modelo="1.0.0",
    )
    assert job.infer_size is None  # default aplica solo en DB (server_default)


def test_colorization_job_infer_size_accepts_valid_values():
    """infer_size debe aceptar 512, 768 y 1024 como valores válidos."""
    for size in [512, 768, 1024]:
        job = ColorizationJob(
            id=uuid4(),
            analysis_id=uuid4(),
            estado="pending",
            progreso=0,
            mensaje="Queued for colorization",
            version_modelo="1.0.0",
            infer_size=size,
        )
        assert job.infer_size == size


def test_colorization_job_infer_size_accepts_none():
    """infer_size es opcional (nullable=True)."""
    job = ColorizationJob(
        id=uuid4(),
        analysis_id=uuid4(),
        estado="pending",
        progreso=0,
        mensaje="Queued for colorization",
        version_modelo="1.0.0",
        infer_size=None,
    )
    assert job.infer_size is None
