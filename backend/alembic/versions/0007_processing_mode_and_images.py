"""Add processing_mode to projects and create images table (multi-image).

Revision ID: 0007_processing_mode_and_images
Revises: 0006_infer_size
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_processing_mode_and_images"
down_revision: Union[str, None] = "0006_infer_size"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- processing_mode on projects (default "complex" for existing rows) ---
    op.add_column(
        "projects",
        sa.Column(
            "processing_mode",
            sa.String(),
            nullable=False,
            server_default="complex",
        ),
    )

    # --- images table ---
    op.create_table(
        "images",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "project_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
        sa.Column("nombre_archivo_original", sa.String(), nullable=False),
        sa.Column("hash_sha256", sa.String(), nullable=False),
        sa.Column("ruta_archivo", sa.String(), nullable=False),
        sa.Column("mime_type", sa.String(), nullable=True),
        sa.Column("ancho", sa.Integer(), nullable=True),
        sa.Column("alto", sa.Integer(), nullable=True),
        sa.Column("tamano_bytes", sa.BigInteger(), nullable=True),
        sa.Column("orden", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "estado",
            sa.String(),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("resultado_ruta", sa.String(), nullable=True),
        sa.Column("error_info", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("hash_sha256"),
    )
    op.create_index("ix_images_project_id", "images", ["project_id"])
    op.create_index("ix_images_hash_sha256", "images", ["hash_sha256"], unique=True)

    # --- Backfill: existing pages become ordered images for their project ---
    # Orden = natural-sort position by filename, computed in Python outside
    # this migration. Here we backfill with a simple created_at order as a
    # safe default; the application recomputes natural-sort orden on upload.
    op.execute(
        """
        INSERT INTO images (
            id, created_at, updated_at, project_id,
            nombre_archivo_original, hash_sha256, ruta_archivo,
            mime_type, ancho, alto, tamano_bytes, orden, estado,
            resultado_ruta, error_info
        )
        SELECT
            id, created_at, updated_at, project_id,
            nombre_archivo_original, hash_sha256, ruta_archivo,
            mime_type, ancho, alto, tamano_bytes,
            ROW_NUMBER() OVER (PARTITION BY project_id ORDER BY created_at) - 1,
            'pending', NULL, NULL
        FROM pages
        """
    )


def downgrade() -> None:
    # Drop images table first (depends on projects).
    op.drop_table("images")
    # Drop processing_mode column.
    op.drop_column("projects", "processing_mode")
