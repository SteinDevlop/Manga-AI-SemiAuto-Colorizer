"""Adaptador de colorización ONNX (Fase 3 - Orgánico Driven Development).

Motor de inferencia ligero basado en onnxruntime, inspirado en
manga-light-colorizer. Carga la sesión ONNX una vez y la reutiliza
(caché por ruta de checkpoint), soporta resolución de inferencia
configurable (512/768/1024) y SAM opcional.

No depende de torch; solo onnxruntime + numpy + cv2.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np

try:
    import onnxruntime as ort
except ImportError:  # pragma: no cover - optional heavy dep
    ort = None  # type: ignore[assignment]

from app.ai_engine.contracts import ColorizationEngine
from app.core.logging import get_logger
from app.infrastructure.storage.service import StorageService

logger = get_logger(__name__)

# Extensiones admitidas para el generador ONNX
_ONNX_EXTENSIONS = frozenset({".onnx"})


def _resolve_providers(ort_device: str = "cpu") -> list[str]:
    """Resolver proveedores de ONNX Runtime según el dispositivo."""
    if ort is None:
        return ["CPUExecutionProvider"]
    if ort_device == "cuda":
        try:
            available = ort.get_available_providers()
            if "CUDAExecutionProvider" in available:
                return ["CUDAExecutionProvider", "CPUExecutionProvider"]
        except Exception:  # pragma: no cover - depende del entorno
            pass
    return ["CPUExecutionProvider"]


class OnnxColorizationEngine(ColorizationEngine):
    """Motor de colorización basado en ONNX Runtime.

    Carga la sesión ONNX una vez por ruta de checkpoint y la reutiliza
    (caché en memoria), evitando recargar el modelo en cada tarea Celery.

    Pipeline: grayscale → resize a infer_size → SAM(opcional) →
    Generator ONNX → resize a resolución original.
    """

    # Caché de sesiones ONNX: clave = f"{checkpoint_path}:{providers}"
    _session_cache: dict[str, Any] = {}

    def __init__(
        self,
        *,
        checkpoint_path: str,
        model_version: str | None = None,
        infer_size: int = 768,
        sam_session: Any | None = None,
        wd14_embedding: np.ndarray | None = None,
        ort_device: str = "cpu",
    ) -> None:
        self._checkpoint_path = str(checkpoint_path)
        self._model_version = model_version
        self._infer_size = int(infer_size)
        self._sam_session = sam_session
        self._wd14_embedding = wd14_embedding
        self._ort_device = ort_device
        self._session: Any = None
        self._loaded = False

    @property
    def model_version(self) -> str | None:
        return self._model_version

    @property
    def infer_size(self) -> int:
        return self._infer_size

    @property
    def has_sam(self) -> bool:
        return self._sam_session is not None

    def _get_session(self) -> Any:
        """Obtener o crear la sesión ONNX (caché por checkpoint)."""
        if ort is None:
            raise RuntimeError(
                "onnxruntime no está instalado; no se puede usar OnnxColorizationEngine. "
                "Instale con: pip install onnxruntime"
            )

        # Primero verificar que el archivo exista
        checkpoint_path = Path(self._checkpoint_path)
        if not checkpoint_path.is_file():
            raise FileNotFoundError(
                f"Checkpoint ONNX no encontrado: {checkpoint_path}"
            )
        if checkpoint_path.suffix.lower() != ".onnx":
            raise ValueError(
                f"Extensión no admitida para ONNX: {checkpoint_path.suffix}. "
                f"Use .onnx"
            )

        providers = _resolve_providers(self._ort_device)
        cache_key = f"{self._checkpoint_path}:{','.join(providers)}"

        cls_cache = OnnxColorizationEngine._session_cache
        if cache_key not in cls_cache:
            session = ort.InferenceSession(
                str(checkpoint_path), providers=providers
            )
            cls_cache[cache_key] = session
            logger.info(
                "Modelo ONNX de colorización cargado: %s (provider: %s)",
                checkpoint_path,
                session.get_providers()[0] if session.get_providers() else "desconocido",
            )

        self._session = cls_cache[cache_key]
        self._loaded = True
        # Guardar nombres de entrada esperados por el modelo para filtrar inputs
        self._input_names = [inp.name for inp in self._session.get_inputs()]
        return self._session

    async def load(self) -> None:
        """Cargar la sesión ONNX (una vez por checkpoint)."""
        self._get_session()

    async def unload(self) -> None:
        """Descargar la sesión ONNX de la instancia actual (no del caché global)."""
        self._session = None
        self._loaded = False

    async def health_check(self) -> dict[str, Any]:
        """Verificar que el modelo ONNX sea cargable."""
        checkpoint_path = Path(self._checkpoint_path)
        if not checkpoint_path.is_file():
            return {"ok": False, "detail": f"Archivo no encontrado: {checkpoint_path}"}
        if checkpoint_path.suffix.lower() != ".onnx":
            return {
                "ok": False,
                "detail": f"Extensión no admitida: {checkpoint_path.suffix}. Use .onnx",
            }
        try:
            self._get_session()
            return {
                "ok": True,
                "detail": "modelo ONNX cargable con onnxruntime",
                "infer_size": self._infer_size,
                "has_sam": self.has_sam,
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "detail": str(exc)}

    def _extract_sam_features(
        self, L_bw_norm: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Extraer features SAM o devolver zeros si no hay sesión SAM.

        Args:
            L_bw_norm: imagen en escala de grises normalizada a [-1, 1], shape (H, W).

        Returns:
            (sam_level0, sam_level1, wd14_embedding)
        """
        H, W = L_bw_norm.shape

        if self._sam_session is not None:
            # SAM espera (B, 3, 1024, 1024) RGB en [0, 1]
            L_01 = (L_bw_norm + 1.0) / 2.0
            L_1024 = cv2.resize(L_01, (1024, 1024), interpolation=cv2.INTER_LINEAR)
            rgb_sam = np.stack([L_1024, L_1024, L_1024], axis=0)[np.newaxis].astype(
                np.float32
            )
            sam_out = self._sam_session.run(None, {"rgb_input": rgb_sam})
            sam_level0 = sam_out[0]  # (1, 256, 64, 64)
            sam_level1 = sam_out[1]  # (1, 256, 32, 32)
        else:
            # SAM deshabilitado: usar zeros (como en manga-light-colorizer)
            sam_level0 = np.zeros((1, 256, H // 16, W // 16), dtype=np.float32)
            sam_level1 = np.zeros((1, 256, H // 32, W // 32), dtype=np.float32)

        if self._wd14_embedding is not None:
            wd14_embedding = self._wd14_embedding
        else:
            wd14_embedding = np.zeros((1, 1024), dtype=np.float32)

        return sam_level0, sam_level1, wd14_embedding

    def colorize(
        self,
        *,
        image_path: str,
        mask_references: list[str],
        palette: dict,
    ) -> dict:
        """Ejecutar inferencia de colorización.

        Pipeline: grayscale → resize a infer_size → SAM(opcional) →
        Generator ONNX → resize a resolución original.

        Args:
            image_path: Ruta de la imagen en escala de grises.
            mask_references: Lista de rutas de máscaras (no usadas en esta versión).
            palette: Parámetros de paleta (no usados en esta versión).

        Returns:
            {"ruta_resultado", "version_modelo", "parametros"}
        """
        self._get_session()  # Asegurar que la sesión esté cargada

        # Cargar imagen original en escala de grises
        img_original = cv2.imread(image_path, cv2.IMREAD_GRAYSCALE)
        if img_original is None:
            raise FileNotFoundError(f"No se pudo leer la imagen: {image_path}")

        orig_W, orig_H = img_original.shape[1], img_original.shape[0]

        # Siempre redimensionar la entrada a infer_size para la inferencia
        L_bw = cv2.resize(
            img_original, (self._infer_size, self._infer_size),
            interpolation=cv2.INTER_AREA,
        )
        H_in, W_in = L_bw.shape

        # Normalizar a [-1, 1]
        L_norm = (L_bw.astype(np.float32) / 127.5) - 1.0

        # Extraer features SAM (o usar zeros si no hay sesión SAM)
        sam_level0, sam_level1, wd14_embedding = self._extract_sam_features(L_norm)

        # Ejecutar inferencia con el generador ONNX
        # Solo pasar las entradas que el modelo espera (permite modelos con
        # o sin SAM/WD14)
        ort_inputs: dict[str, Any] = {
            "L_bw": L_norm[np.newaxis, np.newaxis, :, :],  # (1, 1, H, W)
        }
        for name in self._input_names:
            if name == "sam_level0":
                ort_inputs[name] = sam_level0
            elif name == "sam_level1":
                ort_inputs[name] = sam_level1
            elif name == "wd14_embedding":
                ort_inputs[name] = wd14_embedding
            # L_bw ya está agregado arriba

        rgb_pred = self._session.run(None, ort_inputs)[0]  # (1, 3, H, W)

        # Convertir a (H, W, 3) uint8
        rgb_pred = rgb_pred[0].transpose(1, 2, 0)  # (H, W, 3)
        rgb_output = np.clip((rgb_pred + 1.0) * 127.5, 0, 255).astype(np.uint8)

        # Siempre redimensionar de vuelta a la resolución original
        rgb_output = cv2.resize(
            rgb_output, (orig_W, orig_H), interpolation=cv2.INTER_LANCZOS4
        )

        # Guardar el resultado usando StorageService
        storage = StorageService()
        # Necesitamos guardar el array como imagen temporal primero
        import tempfile
        import uuid

        tmp_dir = Path(tempfile.mkdtemp(prefix="sumi_colorization_"))
        tmp_path = tmp_dir / f"colorized_{self._model_version or 'model'}.png"
        cv2.imwrite(str(tmp_path), cv2.cvtColor(rgb_output, cv2.COLOR_RGB2BGR))

        saved = storage.save(
            source_path=str(tmp_path),
            artifact_type="results",
            original_name=f"colorized_{self._model_version or 'model'}.png",
        )

        # Limpiar archivo temporal
        try:
            tmp_path.unlink()
            tmp_dir.rmdir()
        except OSError:  # pragma: no cover - limpieza best-effort
            pass

        return {
            "ruta_resultado": saved["ruta_archivo"],
            "version_modelo": self._model_version or "onnx_v1",
            "parametros": {
                "infer_size": self._infer_size,
                "has_sam": self.has_sam,
                "model_id": self._checkpoint_path,
                "artifact_id": saved.get("artifact_id"),
                "storage_hash": saved.get("hash_sha256"),
            },
        }
