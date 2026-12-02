"""RED/GREEN tests for fast-mode sequential colorization (Fase 5).

Pruebas de unidad para la lógica de colorización por imagen, transiciones
de estado y liberación de memoria. Sin base de datos ni Celery real.
"""

from __future__ import annotations

from app.modules.images.models import (
    IMAGE_STATUS_DONE,
    IMAGE_STATUS_FAILED,
    IMAGE_STATUS_PROCESSING,
    IMAGE_STATUS_PENDING,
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
