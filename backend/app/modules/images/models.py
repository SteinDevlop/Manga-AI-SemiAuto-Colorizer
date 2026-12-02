"""SQLAlchemy 2.0 domain model for project images.

Defines ``Image``: one uploadable image belonging to a project, with a
persisted natural-sort position and per-image colorization status. Only
metadata and filesystem paths are stored -- no binary image content.

A project owns many images. ``processing_mode`` on the project (fast |
complex) selects which pipeline processes its images.
"""

from __future__ import annotations

import uuid

from app.infrastructure.database.base import Base
from sqlalchemy import BigInteger, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

#: Valid processing modes for a project. Immutable after creation.
PROCESSING_MODE_FAST: str = "fast"
PROCESSING_MODE_COMPLEX: str = "complex"

VALID_PROCESSING_MODES: frozenset[str] = frozenset({PROCESSING_MODE_FAST, PROCESSING_MODE_COMPLEX})

#: Per-image colorization status values.
IMAGE_STATUS_PENDING: str = "pending"
IMAGE_STATUS_QUEUED: str = "queued"
IMAGE_STATUS_PROCESSING: str = "processing"
IMAGE_STATUS_DONE: str = "done"
IMAGE_STATUS_FAILED: str = "failed"

VALID_IMAGE_STATES: frozenset[str] = frozenset(
    {
        IMAGE_STATUS_PENDING,
        IMAGE_STATUS_QUEUED,
        IMAGE_STATUS_PROCESSING,
        IMAGE_STATUS_DONE,
        IMAGE_STATUS_FAILED,
    }
)


class Image(Base):
    """An image uploaded to a project.

    Stores metadata and a filesystem path only. ``orden`` is the persisted
    natural-sort position (rule 4.3 of the work plan). ``estado`` tracks
    the per-image colorization lifecycle (pending -> queued -> processing
    -> done | failed). ``resultado_ruta`` and ``error_info`` are nullable
    until the image is colorized or fails.
    """

    __tablename__ = "images"
    __table_args__ = (UniqueConstraint("project_id", "hash_sha256", name="uq_images_project_hash"),)

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    nombre_archivo_original: Mapped[str] = mapped_column(String, nullable=False)
    hash_sha256: Mapped[str] = mapped_column(String, nullable=False, index=True)
    ruta_archivo: Mapped[str] = mapped_column(String, nullable=False)
    mime_type: Mapped[str | None] = mapped_column(String, nullable=True)
    ancho: Mapped[int | None] = mapped_column(Integer, nullable=True)
    alto: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tamano_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    orden: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estado: Mapped[str] = mapped_column(String, nullable=False, default=IMAGE_STATUS_PENDING)
    resultado_ruta: Mapped[str | None] = mapped_column(String, nullable=True)
    error_info: Mapped[str | None] = mapped_column(Text, nullable=True)

    project: Mapped["Project"] = relationship("Project", back_populates="images")

    def to_dict(self) -> dict:
        """Serializa a diccionario sin exponer rutas absolutas del servidor."""
        return {
            "id": str(self.id),
            "project_id": str(self.project_id),
            "nombre_archivo_original": self.nombre_archivo_original,
            "hash_sha256": self.hash_sha256,
            "ruta_archivo": self.ruta_archivo,
            "mime_type": self.mime_type,
            "ancho": self.ancho,
            "alto": self.alto,
            "tamano_bytes": self.tamano_bytes,
            "orden": self.orden,
            "estado": self.estado,
            "resultado_ruta": self.resultado_ruta,
            "error_info": self.error_info,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
