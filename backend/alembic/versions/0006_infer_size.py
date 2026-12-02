"""Add infer_size to colorization_jobs.

Revision ID: 0006_infer_size
Revises: 0005_mask_corrections
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006_infer_size"
down_revision: Union[str, None] = "0005_mask_corrections"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "colorization_jobs",
        sa.Column("infer_size", sa.Integer(), nullable=True, server_default="768"),
    )


def downgrade() -> None:
    op.drop_column("colorization_jobs", "infer_size")
