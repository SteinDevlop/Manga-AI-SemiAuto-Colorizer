"""Unicidad de images/pages.hash_sha256 por proyecto (no global) y etapas de proyectos fast.

Revision ID: 0008_images_unique_per_project
Revises: 0007_processing_mode_and_images

Antes, ``hash_sha256`` era único en toda la tabla: subir la misma imagen en dos
proyectos (o repetida en un lote) provocaba un IntegrityError. Ahora la
unicidad es por ``(project_id, hash_sha256)``.

Además, los proyectos fast que quedaron en una etapa de análisis (el modo fast
ahora solo tiene upload -> colorize -> export) pasan a ``colorize``.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0008_images_unique_per_project"
down_revision: Union[str, None] = "0007_processing_mode_and_images"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Nombres por defecto de PostgreSQL / de la migración 0007; IF EXISTS evita
    # fallar si el entorno los nombró distinto.
    op.execute("ALTER TABLE images DROP CONSTRAINT IF EXISTS images_hash_sha256_key")
    op.execute("DROP INDEX IF EXISTS ix_images_hash_sha256")
    op.create_index("ix_images_hash_sha256", "images", ["hash_sha256"], unique=False)
    op.create_unique_constraint("uq_images_project_hash", "images", ["project_id", "hash_sha256"])

    # pages (modo Completo): misma regla, unicidad por proyecto.
    op.execute("ALTER TABLE pages DROP CONSTRAINT IF EXISTS pages_hash_sha256_key")
    op.create_index("ix_pages_hash_sha256", "pages", ["hash_sha256"], unique=False)
    op.create_unique_constraint("uq_pages_project_hash", "pages", ["project_id", "hash_sha256"])

    op.execute(
        sa.text(
            "UPDATE projects SET current_stage = 'colorize' "
            "WHERE processing_mode = 'fast' "
            "AND current_stage IN ('analysis', 'character', 'mask', 'approve')"
        )
    )


def downgrade() -> None:
    op.drop_constraint("uq_pages_project_hash", "pages", type_="unique")
    op.drop_index("ix_pages_hash_sha256", table_name="pages")
    op.create_unique_constraint("pages_hash_sha256_key", "pages", ["hash_sha256"])
    # Puede fallar si ya existen hashes repetidos entre proyectos.
    op.drop_constraint("uq_images_project_hash", "images", type_="unique")
    op.drop_index("ix_images_hash_sha256", table_name="images")
    op.create_index("ix_images_hash_sha256", "images", ["hash_sha256"], unique=True)
    op.create_unique_constraint("images_hash_sha256_key", "images", ["hash_sha256"])
