"""Base CRUD repository for the ``Image`` entity.

Provides ``get``, ``list``, ``create``, ``update``, ``delete`` and ``exists``
operations backed by an injected SQLAlchemy async session. Only metadata is
persisted; no binary image content is stored in the database.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any
from uuid import UUID

from app.modules.images.models import IMAGE_STATUS_PENDING, Image
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

#: Natural-sort key: separa el nombre en tramos de texto / dígitos. Los tramos
#: numéricos se comparan como enteros (``2`` < ``10``); el texto se compara sin
#: distinguir mayúsculas y con normalización Unicode. Un marcador de fin que
#: ordena primero hace que ``a1`` vaya antes que ``a1b``.
_FILENAME_SPLIT_RE = re.compile(r"(\d+)")
_END_MARKER: tuple = (-1, 0, "")


def natural_sort_key(filename: str) -> tuple:
    """Clave de orden natural para un nombre de archivo o ruta.

    Los números incrustados se comparan numéricamente (``page_2.png`` <
    ``page_10.png``) y las mayúsculas no importan. Los empates exactos los
    resuelve quien llama (posición de llegada).
    """
    text = unicodedata.normalize("NFKC", filename)
    key: list[tuple] = []
    for part in _FILENAME_SPLIT_RE.split(text):
        if part == "":
            continue
        if part.isdigit():
            key.append((1, int(part), ""))
        else:
            key.append((0, 0, part.casefold()))
    key.append(_END_MARKER)
    return tuple(key)


def order_indices(names: list[str]) -> list[int]:
    """Posición (0..N-1) de cada nombre tras ordenar de forma natural.

    Trabaja sobre la LISTA (no un diccionario por nombre), así los nombres
    repetidos conservan posiciones distintas; el desempate es el orden de
    llegada.
    """
    ranked = sorted(range(len(names)), key=lambda i: (natural_sort_key(names[i]), i))
    positions = [0] * len(names)
    for pos, idx in enumerate(ranked):
        positions[idx] = pos
    return positions


def compute_orden_positions(
    items: list[tuple[str, str]],
) -> list[tuple[str, int]]:
    """Calcula ``orden`` para un lote de ``(nombre, marca_de_llegada)``.

    Devuelve ``[(nombre, orden)]`` ordenado por nombre natural y, a igualdad,
    por la marca de llegada.
    """
    decorated = [(nombre, ts, natural_sort_key(nombre) + (ts,)) for nombre, ts in items]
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

    async def create_many(self, rows: list[dict[str, Any]]) -> list[Image]:
        """Inserta todas las imágenes en UNA transacción (todo o nada)."""
        images = [Image(**{"estado": IMAGE_STATUS_PENDING, **row}) for row in rows]
        try:
            self.session.add_all(images)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise
        for image in images:
            await self.session.refresh(image)
        return images

    async def hashes_for_project(self, project_id: UUID) -> set[str]:
        """Hashes SHA-256 de las imágenes ya guardadas en el proyecto."""
        stmt: Select = select(Image.hash_sha256).where(Image.project_id == project_id)
        result = await self.session.execute(stmt)
        return set(result.scalars().all())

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
