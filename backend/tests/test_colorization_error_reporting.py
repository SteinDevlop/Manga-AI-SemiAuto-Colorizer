"""Regresión ODD: un fallo de colorización debe persistir su causa real.

Cubre: ``process_fast_project`` sobrescribía el error detallado con
``str(InternalError)`` ("Colorization failed") y el worker fallaba con un
``FileNotFoundError`` críptico cuando el modelo no estaba montado.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import ExitStack
from unittest.mock import patch

import pytest
from app.core.exceptions import InternalError


class _FakeCM:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, *args):
        return False


def _patched(module, **kwargs):
    stack = ExitStack()
    for name, value in kwargs.items():
        stack.enter_context(patch.object(module, name, value))
    return stack


class TestDescribeError:
    def test_keeps_message_and_cause(self):
        from app.workers.tasks.colorization_tasks import _describe_error

        detail = "Checkpoint ONNX no encontrado: /app/data/models/x.onnx"
        exc = InternalError(message="Colorization failed", details={"error": detail})

        assert _describe_error(exc) == f"Colorization failed: {detail}"

    def test_does_not_duplicate_cause(self):
        from app.workers.tasks.colorization_tasks import _describe_error

        exc = InternalError(message="fail: cause", details={"error": "cause"})

        assert _describe_error(exc) == "fail: cause"

    @pytest.mark.parametrize(
        ("exc", "expected"),
        [
            (InternalError(message="solo mensaje"), "solo mensaje"),
            (InternalError(message="m", details={"model_path": "/x"}), "m"),
            (RuntimeError("boom"), "boom"),
            (RuntimeError(), "RuntimeError"),
        ],
    )
    def test_fallbacks(self, exc, expected):
        from app.workers.tasks.colorization_tasks import _describe_error

        assert _describe_error(exc) == expected


class TestModelFileGuard:
    def test_missing_file_raises_actionable_error(self, tmp_path):
        from app.workers.tasks.colorization_tasks import _ensure_model_file_exists

        missing = tmp_path / "no-existe.onnx"

        with pytest.raises(InternalError) as info:
            _ensure_model_file_exists(str(missing))

        assert str(missing) in str(info.value)
        assert info.value.details == {"model_path": str(missing)}

    def test_directory_is_rejected(self, tmp_path):
        from app.workers.tasks.colorization_tasks import _ensure_model_file_exists

        with pytest.raises(InternalError):
            _ensure_model_file_exists(str(tmp_path))

    def test_existing_file_is_accepted(self, tmp_path):
        from app.workers.tasks.colorization_tasks import _ensure_model_file_exists

        model = tmp_path / "modelo.onnx"
        model.write_bytes(b"onnx")

        _ensure_model_file_exists(str(model))


class TestFastProjectErrorPersistence:
    """El ``error_info`` final debe contener la causa, no solo el mensaje."""

    def test_persists_described_error(self):
        import app.workers.tasks.colorization_tasks as ct

        detail = "Checkpoint ONNX no encontrado: /app/data/models/x.onnx"
        image = type(
            "Img",
            (),
            {
                "id": uuid.uuid4(),
                "orden": 1,
                "nombre_archivo_original": "p.png",
                "ruta_archivo": "/tmp/p.png",
                "estado": "pending",
            },
        )()
        recorded: list[dict] = []

        async def fake_update_image(image_id, estado=None, resultado_ruta=None, error_info=None):
            recorded.append({"estado": estado, "error_info": error_info})
            return object()

        class FakeProject:
            processing_mode = "fast"

        class FakeProjectRepo:
            def __init__(self, session):
                pass

            async def get(self, pid):
                return FakeProject()

        class FakeImageRepo:
            def __init__(self, session):
                pass

            async def list_by_project(self, pid):
                return [image]

        error = InternalError(message="Colorization failed", details={"error": detail})

        with (
            _patched(
                ct,
                _run_async=lambda coro: asyncio.run(coro),
                _update_image=fake_update_image,
                async_session=lambda: _FakeCM(),
                ImageRepository=FakeImageRepo,
                _run_single_colorization=lambda **kw: (_ for _ in ()).throw(error),
            ),
            patch("app.modules.projects.repositories.ProjectRepository", FakeProjectRepo),
        ):
            result = ct.process_fast_project.apply(
                kwargs={"project_id": str(uuid.uuid4()), "model_id": str(uuid.uuid4())}
            )

        assert result.state == "SUCCESS"
        assert result.result["failed"] == 1
        assert recorded[-1] == {
            "estado": "failed",
            "error_info": f"Colorization failed: {detail}",
        }


class TestSingleImageFlow:
    def test_colorize_image_reports_missing_model(self, tmp_path):
        import app.workers.tasks.colorization_tasks as ct

        recorded: list[dict] = []
        missing = str(tmp_path / "no-montado.onnx")

        async def fake_update_image(image_id, estado=None, resultado_ruta=None, error_info=None):
            recorded.append({"estado": estado, "error_info": error_info})
            return object()

        fake_image = type("Img", (), {"estado": "pending", "ruta_archivo": "/tmp/p.png"})()

        async def fake_fetch(image_id):
            return fake_image

        with _patched(
            ct,
            _run_async=lambda coro: asyncio.run(coro),
            _update_image=fake_update_image,
            async_session=lambda: _FakeCM(),
            _fetch_image=fake_fetch,
            _resolve_colorization_model=lambda model_id: {
                "path": missing,
                "version": "v1",
                "formato": "onnx",
            },
        ):
            result = ct.colorize_image.apply(
                kwargs={"image_id": str(uuid.uuid4()), "model_id": str(uuid.uuid4())}
            )

        assert result.state == "FAILURE"
        assert recorded[-1]["estado"] == "failed"
        assert missing in recorded[-1]["error_info"]
        assert "volumen" in recorded[-1]["error_info"]

    def test_storage_failure_still_writes_error_info(self, tmp_path):
        import app.workers.tasks.colorization_tasks as ct
        from app.ai_engine.adapters.real.colorization_engine import ModelUnavailableError

        model = tmp_path / "ok.onnx"
        model.write_bytes(b"onnx")
        recorded: list[dict] = []

        async def fake_update_image(image_id, estado=None, resultado_ruta=None, error_info=None):
            recorded.append({"estado": estado, "error_info": error_info})
            return object()

        class OkEngine:
            def __init__(self, **kw):
                pass

            def colorize(self, **kw):
                return {"ruta_resultado": "/tmp/out.png", "version_modelo": "v1", "parametros": {}}

        class DownEngine(OkEngine):
            def colorize(self, **kw):
                raise ModelUnavailableError("model", "checkpoint ausente")

        class BadStorage:
            def __init__(self, *a, **kw):
                pass

            def save(self, **kw):
                raise OSError("disco lleno")

        common = dict(
            _run_async=lambda coro: asyncio.run(coro),
            _update_image=fake_update_image,
            async_session=lambda: _FakeCM(),
            _resolve_colorization_model=lambda model_id: {
                "path": str(model),
                "version": "v1",
                "formato": "onnx",
            },
        )

        with _patched(ct, OnnxColorizationEngine=OkEngine, StorageService=BadStorage, **common):
            with pytest.raises(InternalError):
                ct._run_single_colorization(
                    image_id=str(uuid.uuid4()),
                    image_path="/tmp/p.png",
                    model_id=str(uuid.uuid4()),
                    infer_size=768,
                )
        assert recorded[-1]["error_info"] == "Failed to store result: disco lleno"

        recorded.clear()
        with _patched(ct, OnnxColorizationEngine=DownEngine, **common):
            with pytest.raises(InternalError):
                ct._run_single_colorization(
                    image_id=str(uuid.uuid4()),
                    image_path="/tmp/p.png",
                    model_id=str(uuid.uuid4()),
                    infer_size=768,
                )
        assert recorded[-1]["error_info"] == "Model unavailable: checkpoint ausente"
