"""RED/GREEN tests for fast-mode sequential colorization (Fase 5).

Pruebas de unidad para la lógica de colorización por imagen, transiciones
de estado y liberación de memoria. Sin base de datos ni Celery real.
"""

from __future__ import annotations

import pytest
from app.modules.images.models import (
    IMAGE_STATUS_DONE,
    IMAGE_STATUS_FAILED,
    IMAGE_STATUS_PENDING,
    IMAGE_STATUS_PROCESSING,
    IMAGE_STATUS_QUEUED,
    VALID_IMAGE_STATES,
)


class TestImageStatusValues:
    """Los estados de imagen deben coincidir con los definidos en el plan."""

    def test_valid_states_match_plan(self):
        assert VALID_IMAGE_STATES == {
            IMAGE_STATUS_PENDING,
            IMAGE_STATUS_QUEUED,
            IMAGE_STATUS_PROCESSING,
            IMAGE_STATUS_DONE,
            IMAGE_STATUS_FAILED,
        }

    def test_terminal_states_are_done_and_failed(self):
        """done y failed son los únicos estados terminales de imagen."""
        terminal = {IMAGE_STATUS_DONE, IMAGE_STATUS_FAILED}
        non_terminal = {IMAGE_STATUS_PENDING, IMAGE_STATUS_QUEUED, IMAGE_STATUS_PROCESSING}
        assert terminal.isdisjoint(non_terminal)
        assert VALID_IMAGE_STATES == terminal | non_terminal


class TestValidModes:
    """Los modos de procesamiento válidos son fast y complex."""

    def test_valid_processing_modes(self):
        from app.modules.images.models import VALID_PROCESSING_MODES

        assert VALID_PROCESSING_MODES == {"fast", "complex"}


class TestErrorDescription:
    """El fallo persistido en ``error_info`` debe conservar la causa real.

    ``AppError.__str__`` devuelve solo ``message``; la causa real de un
    ``InternalError`` vive en ``details["error"]``. Persistir solo el mensaje
    deja al usuario con "Colorization failed" y sin nada accionable.
    """

    def test_preserves_app_error_details(self):
        from app.core.exceptions import InternalError
        from app.workers.tasks.colorization_tasks import _describe_error

        exc = InternalError(
            message="Colorization failed",
            details={
                "image_id": "abc",
                "error": "Checkpoint ONNX no encontrado: /app/data/models/x.onnx",
            },
        )

        described = _describe_error(exc)

        assert "Colorization failed" in described
        assert "Checkpoint ONNX no encontrado: /app/data/models/x.onnx" in described

    def test_keeps_plain_exception_text(self):
        from app.workers.tasks.colorization_tasks import _describe_error

        assert _describe_error(RuntimeError("boom")) == "boom"

    def test_falls_back_to_class_name_for_empty_message(self):
        from app.workers.tasks.colorization_tasks import _describe_error

        assert _describe_error(RuntimeError()) == "RuntimeError"


class TestModelFileGuard:
    """El worker debe fallar con un mensaje accionable si el modelo no existe."""

    def test_raises_actionable_error_when_file_missing(self, tmp_path):
        from app.core.exceptions import InternalError
        from app.workers.tasks.colorization_tasks import _ensure_model_file_exists

        missing = tmp_path / "no-existe.onnx"

        with pytest.raises(InternalError) as info:
            _ensure_model_file_exists(str(missing))

        assert str(missing) in str(info.value)
        assert "volumen" in str(info.value)

    def test_accepts_existing_file(self, tmp_path):
        from app.workers.tasks.colorization_tasks import _ensure_model_file_exists

        existing = tmp_path / "modelo.onnx"
        existing.write_bytes(b"onnx")

        _ensure_model_file_exists(str(existing))
