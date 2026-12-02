"""Base CRUD repository for the ``Image`` entity.

Provides ``get``, ``list``, ``create``, ``update``, ``delete`` and ``exists``
operations backed by an injected SQLAlchemy async session. Only metadata is
persisted; no binary image content is stored in the database.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from app.modules.images.models import Image, IMAGE_STATUS_PENDING
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession


#: Natural-sort key: splits filename into alternating non-digit / digit runs.
#: Digit runs compare as integers (``2`` < ``10``); non-digit runs compare
#: case-insensitively. A final tie-breaker uses the full filename and then the
#: creation timestamp so ordering is fully deterministic.
_FILENAME_SPLIT_RE = re.compile(r"(\d+)")


def natural_sort_key(filename: str) -> tuple:
    """Return a sort key for natural numeric ordering of a filename.

    Embedded integer runs are compared numerically (``page_2.png`` <
    ``page_10.png``). Comparison is case-insensitive. Ties are broken by
    the full filename, then by upload order (the caller appends the
    timestamp/id as the final tuple element).
    """
    parts = _FILENAME_SPLIT_RE.split(filename)
    key: list[tuple] = []
    for part in parts:
        if part == "":
            continue
        if part.isdigit():
            key.append((1, int(part), ""))
        else:
            key.append((0, 0, part.lower()))
    # Tie-breaker: full filename, case-insensitive (consistent with the
    # case-insensitive rule). Upload order (timestamp) breaks remaining ties.
    key.append((2, 0, filename.lower()))
    return tuple(key)


def compute_orden_positions(
    items: list[tuple[str, str]],
) -> list[tuple[str, int]]:
    """Compute persisted ``orden`` positions for a batch of images.

    Args:
        items: list of ``(nombre_archivo_original, created_at_iso)`` tuples.
            The timestamp is used as the final tie-breaker (upload order).

    Returns:
        list of ``(nombre_archivo_original, orden)`` with ``orden`` starting
        at 0, sorted by natural filename order then upload order.
    """
    decorated = [
        (nombre, ts, natural_sort_key(nombre) + (ts,)) for nombre, ts in items
    ]
    decorated.sort(key=lambda x: x[2])
    return [(nombre, idx) for idx, (nombre, _ts, _key) in enumerate(decorated)]


class ImageRepository:
    """Repository for ``Image`` entities.

    An image belongs to one project. Images are listed ordered by
    persisted ``orden`` (natural-sort position).
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, image_id: UUID) -> Image | None:
        """Return the image with the given id, or ``None`` if missing."""
        stmt: Select = select(Image).where(Image.id == image_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list(
        self,
        project_id: UUID | None = None,
        estado: str | None = None,
    ) -> list[Image]:
        """Return images ordered by ``orden``, optionally filtered."""
        stmt: Select = select(Image).order_by(Image.orden, Image.created_at)
        if project_id is not None:
            stmt = stmt.where(Image.project_id == project_id)
        if estado is not None:
            stmt = stmt.where(Image.estado == estado)
        result = await self.session.execute(stmt)
        return result.scalars().all()

    async def list_by_project(self, project_id: UUID) -> list[Image]:
        """Return all images for a project ordered by ``orden``."""
        return await self.list(project_id=project_id)

    async def create(self, **kwargs: Any) -> Image:
        """Create and persist a new image from the given attributes."""
        if "estado" not in kwargs:
            kwargs["estado"] = IMAGE_STATUS_PENDING
        if "orden" not in kwargs:
            kwargs["orden"] = 0
        image = Image(**kwargs)
        self.session.add(image)
        await self.session.commit()
        await self.session.refresh(image)
        return image

    async def update(self, image_id: UUID, **kwargs: Any) -> Image | None:
        """Update the attributes of the image with the given id."""
        image = await self.get(image_id)
        if image is None:
            return None
        for key, value in kwargs.items():
            setattr(image, key, value)
        await self.session.commit()
        await self.session.refresh(image)
        return image

    async def delete(self, image_id: UUID) -> bool:
        """Delete the image with the given id. Returns ``False`` if absent."""
        image = await self.get(image_id)
        if image is None:
            return False
        await self.session.delete(image)
        await self.session.commit()
        return True

    async def exists(self, image_id: UUID) -> bool:
        """Return ``True`` when an image with the given id exists."""
        stmt: Select = select(Image.id).where(Image.id == image_id).limit(1)
        result = await self.session.execute(stmt)
        return result.first() is not None

    async def exists_by_hash(self, hash_sha256: str) -> bool:
        """Return ``True`` when an image with the given hash exists."""
        stmt: Select = select(Image.id).where(Image.hash_sha256 == hash_sha256).limit(1)
        result = await self.session.execute(stmt)
        return result.first() is not None

    async def get_by_hash(self, hash_sha256: str) -> Image | None:
        """Return the image with the given hash, or ``None`` if missing."""
        stmt: Select = select(Image).where(Image.hash_sha256 == hash_sha256).limit(1)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()
