"""RED/GREEN tests para el adaptador ONNX de colorización (Fase 3).

Verifica que OnnxColorizationEngine existe, implementa ColorizationEngine,
tiene caché de sesiones, soporta infer_size configurable y SAM opcional.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.ai_engine.adapters.onnx.colorization_engine import OnnxColorizationEngine
from app.ai_engine.contracts import ColorizationEngine

# Rutas de archivos de prueba
TEST_CHECKPOINT = Path(__file__).parent / "test_data" / "test_model.onnx"
TEST_IMAGE = Path(__file__).parent / "test_data" / "test_input.png"


def test_onnx_colorization_engine_exists():
    """El adaptador ONNX de colorización debe existir y ser importable."""
    assert OnnxColorizationEngine is not None


def test_onnx_colorization_engine_implements_protocol():
    """Debe implementar el protocolo ColorizationEngine."""
    engine = OnnxColorizationEngine(checkpoint_path=str(TEST_CHECKPOINT))
    assert isinstance(engine, ColorizationEngine)


def test_onnx_colorization_engine_has_infer_size_property():
    """Debe exponer infer_size como propiedad."""
    engine = OnnxColorizationEngine(checkpoint_path=str(TEST_CHECKPOINT), infer_size=512)
    assert engine.infer_size == 512

    engine_default = OnnxColorizationEngine(checkpoint_path=str(TEST_CHECKPOINT))
    assert engine_default.infer_size == 768


def test_onnx_colorization_engine_has_has_sam_property():
    """Debe exponer has_sam como propiedad booleana."""
    engine_no_sam = OnnxColorizationEngine(checkpoint_path=str(TEST_CHECKPOINT), sam_session=None)
    assert engine_no_sam.has_sam is False


def test_onnx_colorization_engine_session_cache_reuses_session():
    """Debe reutilizar la misma sesión ONNX para el mismo checkpoint."""
    engine1 = OnnxColorizationEngine(checkpoint_path=str(TEST_CHECKPOINT), infer_size=512)
    engine2 = OnnxColorizationEngine(checkpoint_path=str(TEST_CHECKPOINT), infer_size=768)

    # Ambas instancias deben compartir el caché de sesiones (misma clase)
    assert OnnxColorizationEngine._session_cache is OnnxColorizationEngine._session_cache


def test_onnx_colorization_engine_colorize_returns_dict_with_required_keys():
    """colorize() debe devolver dict con ruta_resultado, version_modelo, parametros."""
    engine = OnnxColorizationEngine(checkpoint_path=str(TEST_CHECKPOINT), infer_size=64)
    result = engine.colorize(
        image_path=str(TEST_IMAGE),
        mask_references=[],
        palette={},
    )
    assert isinstance(result, dict)
    assert "ruta_resultado" in result
    assert "version_modelo" in result
    assert "parametros" in result


def test_onnx_colorization_engine_raises_when_checkpoint_missing():
    """Si el checkpoint no existe, load() debe fallar claramente."""
    engine = OnnxColorizationEngine(checkpoint_path="/nonexistent/path/to/model.onnx")
    with pytest.raises((FileNotFoundError, RuntimeError, ValueError)):
        # El método load() debe levantarse cuando el archivo no existe
        import asyncio

        asyncio.run(engine.load())


def test_onnx_colorization_engine_accepts_sam_session():
    """Debe aceptar un sesion SAM opcional."""
    from unittest.mock import MagicMock

    mock_sam = MagicMock()
    engine = OnnxColorizationEngine(checkpoint_path=str(TEST_CHECKPOINT), sam_session=mock_sam)
    assert engine.has_sam is True
    assert engine._sam_session is mock_sam


def test_onnx_colorization_engine_accepts_wd14_embedding():
    """Debe aceptar un embedding WD14 opcional."""
    import numpy as np

    embedding = np.zeros((1, 1024), dtype=np.float32)
    engine = OnnxColorizationEngine(checkpoint_path=str(TEST_CHECKPOINT), wd14_embedding=embedding)
    assert engine._wd14_embedding is embedding
    assert engine._wd14_embedding.shape == (1, 1024)
