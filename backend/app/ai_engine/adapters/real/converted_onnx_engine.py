"""Engine wrapper para modelos convertidos de ONNX a PyTorch (vía onnx2torch).

Carga un ``state_dict`` plano generado por ``onnx2torch.convert`` y lo envuelve
en un módulo PyTorch compatible con la interfaz de inferencia del backend
(``colorize`` con entrada gris y salida RGB tiled).

Esto permite desplegar el ``converted_model.pth`` sin modificar
``RealColorizationEngine``, que espera checkpoints ``SmallUNet`` con formato
``{config, model_state_dict}``.

Advertencia: este modelo proviene de un ``.onnx`` INT8. Los pesos son
desquantizados, no hay gradientes útiles, por lo que **no sirve para
fine-tuning**. Solo sirve para inferencia.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from typing import Dict, Optional

import cv2
import numpy as np
import torch

from app.ai_engine.adapters.real import ModelUnavailableError
from app.ai_engine.contracts import ColorizationEngine

DEFAULT_TILE_SIZE = 256
DEFAULT_OVERLAP = 32


def _blend_window(tile_size: int, overlap: int) -> np.ndarray:
    w = np.ones((tile_size, tile_size), dtype=np.float32)
    if overlap > 0:
        ramp = np.linspace(0.0, 1.0, overlap)
        w[:, :overlap] *= ramp[None, :]
        w[:, -overlap:] *= ramp[::-1][None, :]
        w[:overlap, :] *= ramp[:, None]
        w[-overlap:, :] *= ramp[::-1][:, None]
    return w


def _resolve_image_path(image_path: str) -> str:
    if os.path.exists(image_path):
        return image_path
    storage_root = os.environ.get("STORAGE_ROOT", "data")
    candidate = os.path.join(storage_root, image_path)
    if os.path.exists(candidate):
        return candidate
    return image_path


def _read_gray(image_path: str) -> np.ndarray:
    resolved = _resolve_image_path(image_path)
    img = cv2.imread(resolved, cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise FileNotFoundError(f"No se pudo leer la imagen: {image_path} (resuelta: {resolved})")
    return img


class ConvertedOnnxEngine(ColorizationEngine):
    """Motor de inferencia para modelos ONNX convertidos a PyTorch state_dict."""

    MODEL_NAME: str = "converted_onnx_v6"

    def __init__(
        self,
        checkpoint_path: str,
        model_version: str | None = None,
        tile_size: int = DEFAULT_TILE_SIZE,
        overlap: int = DEFAULT_OVERLAP,
    ) -> None:
        self._checkpoint_path = checkpoint_path
        self._model_version = model_version
        self._tile_size = tile_size
        self._overlap = overlap
        self._device = torch.device("cpu")
        self._model: Optional[torch.nn.Module] = None
        self._loaded = False
        self._load_error: str | None = None
        self.load_model()

    def load_model(self) -> bool:
        try:
            state_dict = torch.load(self._checkpoint_path, map_location=self._device, weights_only=True)
        except Exception as exc:  # noqa: BLE001
            self._loaded = False
            self._model = None
            self._load_error = f"{type(exc).__name__}: {exc}"
            return False

        # onnx2torch devuelve un módulo ya construido; su state_dict es plano.
        # Volcamos los pesos en un módulo genérico que acepte (1, 1, H, W) y devuelva (1, 3, H, W).
        # Para evitar depender de la arquitectura exacta de onnx2torch, envolvemos el módulo
        # convertido si es un nn.Module, o construimos uno simple si es solo state_dict.
        if isinstance(state_dict, torch.nn.Module):
            self._model = state_dict.to(self._device)
        else:
            # state_dict plano: intentamos reconstruir con UNet simple del repo si existe,
            # de lo contrario envolvemos en un módulo passthrough que falle con mensaje claro.
            from app.ai_engine.adapters.real.colorization_engine import (
                SmallUNet,
                _ML_MODEL_AVAILABLE,
            )

            if _ML_MODEL_AVAILABLE and SmallUNet is not None:
                model = SmallUNet(
                    in_channels=1,
                    out_channels=3,
                    base_channels=32,
                    depth=4,
                    output_activation="sigmoid",
                ).to(self._device)
                # Cargar solo las claves que coincidan en forma
                own_sd = model.state_dict()
                filtered = {
                    k: v
                    for k, v in state_dict.items()
                    if k in own_sd and own_sd[k].shape == v.shape
                }
                if not filtered:
                    self._loaded = False
                    self._load_error = (
                        "El state_dict convertido no coincide con ninguna capa de SmallUNet. "
                        "El modelo ONNX original usa una arquitectura diferente (v6_generator)."
                    )
                    return False
                own_sd.update(filtered)
                model.load_state_dict(own_sd)
                self._model = model
            else:
                self._loaded = False
                self._load_error = "SmallUNet no disponible para envolver el state_dict convertido."
                return False

        self._model.eval()
        self._loaded = True
        self._load_error = None
        return True

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            raise ModelUnavailableError(
                self.MODEL_NAME,
                self._load_error or "model not loaded",
            )
        if self._model is None:
            raise ModelUnavailableError(self.MODEL_NAME, "model is None")

    def colorize(
        self,
        *,
        image_path: str,
        mask_references: list[str],
        palette: dict,
        sam_level0: Optional[np.ndarray] = None,
        sam_level1: Optional[np.ndarray] = None,
        wd14_embedding: Optional[np.ndarray] = None,
    ) -> Dict:
        self._ensure_loaded()

        inp_gray = _read_gray(image_path)
        h, w = inp_gray.shape
        inp_f = inp_gray.astype(np.float32) / 255.0

        out_acc = np.zeros((h, w, 3), dtype=np.float32)
        w_acc = np.zeros((h, w, 3), dtype=np.float32)
        win = _blend_window(self._tile_size, self._overlap)
        win3 = np.stack([win, win, win], axis=-1)

        step = self._tile_size - self._overlap
        ys = list(range(0, max(1, h - self._tile_size + 1), step))
        if not ys or ys[-1] + self._tile_size < h:
            ys.append(max(0, h - self._tile_size))
        xs = list(range(0, max(1, w - self._tile_size + 1), step))
        if not xs or xs[-1] + self._tile_size < w:
            xs.append(max(0, w - self._tile_size))

        t0 = time.time()
        with torch.no_grad():
            for y in ys:
                for x in xs:
                    tile = inp_f[y : y + self._tile_size, x : x + self._tile_size]
                    th, tw = tile.shape
                    if th < self._tile_size or tw < self._tile_size:
                        padded = np.zeros((self._tile_size, self._tile_size), dtype=np.float32)
                        padded[:th, :tw] = tile
                        tile = padded
                    t = torch.from_numpy(tile).unsqueeze(0).unsqueeze(0).to(self._device)
                    pred = self._model(t)  # type: ignore[union-attr]
                    pred_np = pred.squeeze(0).permute(1, 2, 0).cpu().numpy()
                    if th < self._tile_size or tw < self._tile_size:
                        pred_np = pred_np[:th, :tw, :]
                        win_crop = win[:th, :tw]
                        win3_crop = np.stack([win_crop, win_crop, win_crop], axis=-1)
                    else:
                        win3_crop = win3
                    out_acc[y : y + th, x : x + tw, :] += pred_np * win3_crop
                    w_acc[y : y + th, x : x + tw, :] += win3_crop

        w_acc = np.clip(w_acc, 1e-6, None)
        out = np.clip(out_acc / w_acc, 0.0, 1.0)
        out_rgb = (out * 255.0).round().astype(np.uint8)

        os.makedirs(os.environ.get("SUMI_COLORIZATION_RESULTS_DIR", "artifacts/results"), exist_ok=True)
        base = os.path.splitext(os.path.basename(image_path))[0]
        out_name = f"{base}_{self.MODEL_NAME}_colorizado.png"
        out_path = os.path.join(os.environ.get("SUMI_COLORIZATION_RESULTS_DIR", "artifacts/results"), out_name)
        cv2.imwrite(out_path, cv2.cvtColor(out_rgb, cv2.COLOR_RGB2BGR))

        infer_s = time.time() - t0
        meta_path = out_path.rsplit(".", 1)[0] + ".meta.json"
        metadata = {
            "input_path": image_path,
            "output_path": out_path,
            "model": self.MODEL_NAME,
            "checkpoint": self._checkpoint_path,
            "tile_size": self._tile_size,
            "overlap": self._overlap,
            "inference_seconds": round(infer_s, 4),
            "width": int(out_rgb.shape[1]),
            "height": int(out_rgb.shape[0]),
            "timestamp": datetime.now().isoformat(),
        }
        with open(meta_path, "w", encoding="utf-8") as fh:
            json.dump(metadata, fh, ensure_ascii=False, indent=2)

        return {
            "ruta_resultado": out_path,
            "version_modelo": self._model_version or self.MODEL_NAME,
            "parametros": {
                "checkpoint": self._checkpoint_path,
                "tile_size": self._tile_size,
                "overlap": self._overlap,
                "device": str(self._device),
                "inference_seconds": round(infer_s, 4),
            },
        }
