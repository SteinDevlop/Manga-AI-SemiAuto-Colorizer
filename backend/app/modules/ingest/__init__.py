"""Ingesta de imágenes y archivos ZIP/CBZ (validación por contenido)."""

from app.modules.ingest.service import (
    Candidate,
    ImageInfo,
    IngestBatch,
    IngestError,
    IngestLimits,
    ingest_inputs,
    inspect_image,
    limits_from_settings,
    sanitize_entry_name,
    save_upload_stream,
    sniff_kind,
)

__all__ = [
    "Candidate",
    "IngestBatch",
    "IngestError",
    "IngestLimits",
    "ImageInfo",
    "ingest_inputs",
    "inspect_image",
    "limits_from_settings",
    "sanitize_entry_name",
    "save_upload_stream",
    "sniff_kind",
]
