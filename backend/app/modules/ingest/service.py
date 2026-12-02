"""Servicio de ingesta: detecta por CONTENIDO (no por nombre) y extrae ZIP.

Reglas clave:

* El nombre del cliente nunca decide si un archivo es válido: se abre con
  Pillow y el formato real determina el MIME y la extensión guardada.
* Los nombres de entradas de un ZIP nunca se usan como rutas del disco
  (previene *zip-slip*); cada miembro se escribe con un nombre interno propio.
* Los topes de tamaño se aplican MIENTRAS se lee, porque las cabeceras de un
  ZIP pueden mentir.

El módulo es puro (sin base de datos), por lo que se prueba con archivos
temporales.
"""

from __future__ import annotations

import hashlib
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from PIL import Image as PILImage

_CHUNK = 1024 * 1024

#: Formato real de Pillow -> (mime, extensión en disco).
ALLOWED_FORMATS: dict[str, tuple[str, str]] = {
    "PNG": ("image/png", ".png"),
    "JPEG": ("image/jpeg", ".jpg"),
    "WEBP": ("image/webp", ".webp"),
}

_IGNORED_BASENAMES = frozenset({".ds_store", "thumbs.db", "desktop.ini"})
_ARCHIVE_EXTENSIONS = frozenset({".zip", ".cbz"})
_UNSUPPORTED_ARCHIVE_EXTENSIONS = frozenset({".rar", ".cbr", ".7z", ".cb7", ".tar", ".gz"})
#: Tope de ratio de compresión sospechoso (solo en entradas > 1 MiB).
_MAX_RATIO = 500


class IngestError(Exception):
    """Error de ingesta con código estable (``code``) y mensaje legible."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class IngestLimits:
    """Límites configurables de la ingesta."""

    max_file_bytes: int
    max_batch_files: int
    max_archive_bytes: int
    max_archive_entries: int
    max_archive_uncompressed_bytes: int
    max_image_pixels: int


def limits_from_settings(settings: Any) -> IngestLimits:
    """Construye ``IngestLimits`` desde ``Settings``."""
    return IngestLimits(
        max_file_bytes=settings.MAX_UPLOAD_BYTES,
        max_batch_files=settings.MAX_BATCH_FILES,
        max_archive_bytes=settings.MAX_ARCHIVE_BYTES,
        max_archive_entries=settings.MAX_ARCHIVE_ENTRIES,
        max_archive_uncompressed_bytes=settings.MAX_ARCHIVE_UNCOMPRESSED_BYTES,
        max_image_pixels=settings.MAX_IMAGE_PIXELS,
    )


@dataclass(frozen=True)
class ImageInfo:
    """Metadatos reales de una imagen validada."""

    fmt: str
    mime: str
    extension: str
    width: int
    height: int
    size_bytes: int
    sha256: str


@dataclass
class Candidate:
    """Imagen válida lista para deduplicar, ordenar y guardar."""

    arrival: int
    display_name: str
    path: Path
    info: ImageInfo
    result: dict[str, Any]  # entrada de ``results`` que se actualiza al final


@dataclass
class IngestBatch:
    """Resultado de procesar los archivos recibidos."""

    candidates: list[Candidate] = field(default_factory=list)
    results: list[dict[str, Any]] = field(default_factory=list)


class _AsyncReader(Protocol):
    async def read(self, size: int = -1) -> bytes: ...


async def save_upload_stream(upload: _AsyncReader, dest: Path, max_bytes: int) -> int:
    """Copia la subida a ``dest`` por bloques, abortando al superar ``max_bytes``."""
    total = 0
    with open(dest, "wb") as out:
        while True:
            chunk = await upload.read(_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise IngestError(
                    "file_too_large",
                    f"El archivo excede el máximo permitido ({max_bytes // (1024 * 1024)} MB).",
                )
            out.write(chunk)
    return total


def sniff_kind(path: Path) -> str:
    """Clasifica por contenido: ``zip``, ``unsupported_archive`` o ``other``."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(8)
    except OSError:
        return "other"
    if head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return "zip"
    if head.startswith((b"Rar!", b"7z\xbc\xaf\x27\x1c", b"\x1f\x8b")):
        return "unsupported_archive"
    return "other"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inspect_image(path: Path, max_pixels: int, max_bytes: int | None = None) -> ImageInfo:
    """Valida que ``path`` sea una imagen PNG/JPEG/WebP real y lee sus metadatos."""
    size = path.stat().st_size
    if size == 0:
        raise IngestError("invalid_image", "El archivo está vacío.")
    if max_bytes is not None and size > max_bytes:
        raise IngestError(
            "file_too_large",
            f"El archivo excede el máximo permitido ({max_bytes // (1024 * 1024)} MB).",
        )
    try:
        with PILImage.open(path) as img:
            fmt = (img.format or "").upper()
            width, height = img.size
            if fmt not in ALLOWED_FORMATS:
                raise IngestError(
                    "unsupported_format",
                    f"Formato no permitido ({fmt or 'desconocido'}). Use PNG, JPEG o WebP.",
                )
            if width <= 0 or height <= 0 or width * height > max_pixels:
                raise IngestError(
                    "image_too_many_pixels",
                    f"La imagen ({width}x{height}) supera el máximo de píxeles permitido.",
                )
            img.verify()
        # ``verify`` invalida el objeto: se reabre para confirmar que decodifica.
        with PILImage.open(path) as img2:
            img2.load()
    except IngestError:
        raise
    except PILImage.DecompressionBombError as exc:
        raise IngestError("image_too_many_pixels", "La imagen es demasiado grande.") from exc
    except Exception as exc:
        raise IngestError("invalid_image", "El archivo no es una imagen válida.") from exc

    mime, ext = ALLOWED_FORMATS[fmt]
    return ImageInfo(
        fmt=fmt,
        mime=mime,
        extension=ext,
        width=width,
        height=height,
        size_bytes=size,
        sha256=_sha256(path),
    )


def sanitize_entry_name(name: str) -> str:
    """Nombre de presentación seguro: sin ``..``, sin separadores raros, acotado."""
    text = unicodedata.normalize("NFC", (name or "").replace("\\", "/"))
    parts: list[str] = []
    for raw in text.split("/"):
        part = "".join(ch for ch in raw if ch.isprintable()).strip()
        if part in {"", ".", ".."}:
            continue
        parts.append(part)
    cleaned = "/".join(parts)
    if len(cleaned) > 255:
        cleaned = cleaned[-255:]
    return cleaned or "imagen"


def _fix_zip_name(info: zipfile.ZipInfo) -> str:
    """Corrige nombres cp437 mal decodificados (ZIP sin bandera UTF-8)."""
    if info.flag_bits & 0x800:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return info.filename


def _is_ignored(display: str) -> bool:
    parts = display.split("/")
    base = parts[-1].lower()
    return (
        any(p == "__MACOSX" for p in parts) or base.startswith("._") or base in _IGNORED_BASENAMES
    )


def _entry(
    path: str, status: str, code: str | None = None, message: str | None = None
) -> dict[str, Any]:
    out: dict[str, Any] = {"path": path, "status": status}
    if code:
        out["code"] = code
    if message:
        out["message"] = message
    return out


def _extract_archive(
    zip_path: Path,
    workdir: Path,
    limits: IngestLimits,
    result: dict[str, Any],
    candidates: list[Candidate],
    arrival_counter: list[int],
) -> None:
    entries: list[dict[str, Any]] = []
    result["entries"] = entries
    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        raise IngestError("invalid_archive", "El ZIP está dañado o no es válido.") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > limits.max_archive_entries:
            raise IngestError(
                "too_many_entries",
                f"El ZIP tiene {len(infos)} entradas; el máximo es {limits.max_archive_entries}.",
            )
        total = 0
        for info in infos:
            display = sanitize_entry_name(_fix_zip_name(info))
            if info.is_dir():
                continue
            if _is_ignored(display):
                entries.append(
                    _entry(display, "skipped", "ignored_entry", "Entrada de sistema ignorada.")
                )
                continue
            suffix = Path(display).suffix.lower()
            if suffix in _ARCHIVE_EXTENSIONS:
                entries.append(
                    _entry(
                        display,
                        "error",
                        "nested_archive_not_supported",
                        "No se admiten ZIP dentro de ZIP.",
                    )
                )
                continue
            if suffix in _UNSUPPORTED_ARCHIVE_EXTENSIONS:
                entries.append(
                    _entry(
                        display,
                        "error",
                        "unsupported_archive",
                        "Formato de archivo comprimido no soportado.",
                    )
                )
                continue
            if info.flag_bits & 0x1:
                entries.append(
                    _entry(display, "error", "encrypted_entry", "La entrada está cifrada.")
                )
                continue
            if info.file_size > limits.max_file_bytes:
                entries.append(
                    _entry(
                        display, "error", "file_too_large", "La entrada excede el tamaño máximo."
                    )
                )
                continue
            if info.file_size > _CHUNK and info.file_size / max(info.compress_size, 1) > _MAX_RATIO:
                raise IngestError(
                    "archive_bomb_suspected", "El ZIP tiene una relación de compresión sospechosa."
                )

            arrival_counter[0] += 1
            tmp = workdir / f"entry_{arrival_counter[0]:06d}.bin"
            written = 0
            try:
                with zf.open(info) as src, open(tmp, "wb") as out:
                    while True:
                        chunk = src.read(_CHUNK)
                        if not chunk:
                            break
                        written += len(chunk)
                        total += len(chunk)
                        if written > limits.max_file_bytes:
                            raise IngestError(
                                "file_too_large", "La entrada excede el tamaño máximo."
                            )
                        if total > limits.max_archive_uncompressed_bytes:
                            raise IngestError(
                                "archive_bomb_suspected",
                                "El contenido descomprimido supera el máximo permitido.",
                            )
                        out.write(chunk)
            except IngestError as exc:
                tmp.unlink(missing_ok=True)
                if exc.code == "archive_bomb_suspected":
                    raise
                entries.append(_entry(display, "error", exc.code, exc.message))
                continue
            except (
                zipfile.BadZipFile,
                RuntimeError,
                NotImplementedError,
                OSError,
                EOFError,
            ) as exc:
                tmp.unlink(missing_ok=True)
                entries.append(
                    _entry(
                        display,
                        "error",
                        "invalid_entry",
                        f"No se pudo leer la entrada ({type(exc).__name__}).",
                    )
                )
                continue

            try:
                info_img = inspect_image(tmp, limits.max_image_pixels, limits.max_file_bytes)
            except IngestError as exc:
                tmp.unlink(missing_ok=True)
                if exc.code == "invalid_image":
                    entries.append(_entry(display, "skipped", "not_an_image", "No es una imagen."))
                else:
                    entries.append(_entry(display, "error", exc.code, exc.message))
                continue

            entry = _entry(display, "pending")
            entries.append(entry)
            candidates.append(
                Candidate(
                    arrival=arrival_counter[0],
                    display_name=display,
                    path=tmp,
                    info=info_img,
                    result=entry,
                )
            )


def ingest_inputs(
    inputs: list[tuple[str, Path]],
    workdir: Path,
    limits: IngestLimits,
) -> IngestBatch:
    """Procesa los archivos recibidos (imágenes y/o ZIP) ya copiados a disco.

    ``inputs`` es una lista ``(nombre_del_cliente, ruta_temporal)`` en el orden
    de llegada. Devuelve candidatos válidos y un resultado por cada entrada,
    en el mismo orden (``results[i]`` corresponde a ``inputs[i]``).
    """
    batch = IngestBatch()
    counter = [0]
    for index, (client_name, tmp_path) in enumerate(inputs):
        name = sanitize_entry_name(client_name or "archivo")
        result: dict[str, Any] = {"index": index, "filename": name}
        batch.results.append(result)
        kind = sniff_kind(tmp_path)
        try:
            if kind == "zip":
                result["kind"] = "archive"
                _extract_archive(tmp_path, workdir, limits, result, batch.candidates, counter)
            elif kind == "unsupported_archive":
                result["kind"] = "archive"
                raise IngestError(
                    "unsupported_archive", "Formato comprimido no soportado. Use ZIP o CBZ."
                )
            else:
                result["kind"] = "image"
                counter[0] += 1
                info = inspect_image(tmp_path, limits.max_image_pixels, limits.max_file_bytes)
                result["status"] = "pending"
                batch.candidates.append(
                    Candidate(
                        arrival=counter[0],
                        display_name=name,
                        path=tmp_path,
                        info=info,
                        result=result,
                    )
                )
        except IngestError as exc:
            result["status"] = "error"
            result["code"] = exc.code
            result["message"] = exc.message
    return batch
