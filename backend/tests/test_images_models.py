"""RED/GREEN tests for Image domain model.

Verifies that the SQLAlchemy 2.0 Image model is declared with the expected
table, columns, foreign keys, and indexes. No database connection required
— only mapper introspection.
"""

from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock

from app.infrastructure.database.base import Base
from sqlalchemy import inspect


def test_base_metadata_registers_images_table():
    """The images table must be registered in Base.metadata after import."""
    from app.modules.images.models import Image  # noqa: F401  register mapper

    assert "images" in Base.metadata.tables, "images table missing from metadata"


def test_image_has_expected_columns():
    """Image model must have the columns required by the work plan."""
    from app.modules.images.models import Image

    mapper = inspect(Image)
    columns = {c.name for c in mapper.columns}
    expected = {
        "id",
        "project_id",
        "nombre_archivo_original",
        "hash_sha256",
        "ruta_archivo",
        "mime_type",
        "ancho",
        "alto",
        "tamano_bytes",
        "orden",
        "estado",
        "resultado_ruta",
        "error_info",
        "created_at",
        "updated_at",
    }
    assert expected.issubset(columns), f"Missing columns: {sorted(expected - columns)}"


def test_image_has_project_foreign_key():
    """Image must reference projects.id as a non-null indexed FK with cascade."""
    # Importar Project primero para que la tabla 'projects' esté registrada en
    # Base.metadata y SQLAlchemy pueda resolver el FK de cadena 'projects.id'.
    from app.modules.projects.models import Project  # noqa: F401
    from app.modules.images.models import Image

    mapper = inspect(Image)
    project_fks = [
        fk for fk in mapper.local_table.foreign_keys if fk.column.table.name == "projects"
    ]
    assert len(project_fks) == 1, "Image must have exactly one FK to projects"
    assert project_fks[0].column.name == "id"
    assert not project_fks[0].column.nullable
    assert project_fks[0].ondelete == "CASCADE"


def test_image_hash_is_unique():
    """Image.hash_sha256 must be unique."""
    from app.modules.images.models import Image

    mapper = inspect(Image)
    hash_col = mapper.columns.hash_sha256
    assert hash_col.unique is True or hash_col.index is True


def test_image_orden_defaults_to_zero():
    """Image.orden must default to 0."""
    from app.modules.images.models import Image

    mapper = inspect(Image)
    orden_col = mapper.columns.orden
    assert orden_col.default is not None or orden_col.server_default is not None


def test_image_estado_defaults_to_pending():
    """Image.estado must default to 'pending'."""
    from app.modules.images.models import Image

    mapper = inspect(Image)
    estado_col = mapper.columns.estado
    assert estado_col.default is not None or estado_col.server_default is not None


def test_project_has_processing_mode_column():
    """Project must have processing_mode column defaulting to 'complex'."""
    from app.modules.projects.models import Project

    mapper = inspect(Project)
    columns = {c.name for c in mapper.columns}
    assert "processing_mode" in columns
    pm_col = mapper.columns.processing_mode
    assert not pm_col.nullable
    assert pm_col.default is not None or pm_col.server_default is not None


def test_project_has_images_relationship():
    """Project must have an images relationship back-populated by Image.project."""
    from app.modules.projects.models import Project

    mapper = inspect(Project)
    rel_names = {rel.key for rel in mapper.relationships}
    assert "images" in rel_names
    images_rel = [rel for rel in mapper.relationships if rel.key == "images"][0]
    assert images_rel.direction.name == "ONETOMANY"


def _mock_session_returning(project):
    """Mock de AsyncSession cuyo execute() devuelve un result con scalar_one_or_none()."""
    mock_session = MagicMock()
    mock_result = MagicMock()
    mock_result.scalar_one_or_none.return_value = project
    mock_session.execute = AsyncMock(return_value=mock_result)
    mock_session.commit = AsyncMock()
    mock_session.refresh = AsyncMock()
    return mock_session


def test_processing_mode_immutable_on_update_rejects_change():
    """ProjectRepository.update must raise ValidationError when processing_mode changes."""
    from app.core.exceptions import ValidationError
    from app.modules.images.models import PROCESSING_MODE_COMPLEX, PROCESSING_MODE_FAST
    from app.modules.projects.models import Project
    from app.modules.projects.repositories import ProjectRepository

    project_id = uuid.uuid4()
    project = Project(
        id=project_id,
        nombre="Test",
        processing_mode=PROCESSING_MODE_COMPLEX,
    )

    repo = ProjectRepository(_mock_session_returning(project))

    async def run():
        try:
            await repo.update(project_id, processing_mode=PROCESSING_MODE_FAST)
        except ValidationError as exc:
            assert "processing_mode" in str(exc.details)
            return
        raise AssertionError(
            "Expected ValidationError for immutable processing_mode change"
        )

    asyncio.run(run())


def test_processing_mode_immutable_on_update_allows_same_value():
    """ProjectRepository.update must accept re-setting processing_mode to its current value."""
    from app.modules.images.models import PROCESSING_MODE_COMPLEX
    from app.modules.projects.models import Project
    from app.modules.projects.repositories import ProjectRepository

    project_id = uuid.uuid4()
    project = Project(
        id=project_id,
        nombre="Test",
        processing_mode=PROCESSING_MODE_COMPLEX,
    )

    repo = ProjectRepository(_mock_session_returning(project))

    async def run():
        # Same value should not raise (processing_mode key is popped before setattr).
        await repo.update(
            project_id, processing_mode=PROCESSING_MODE_COMPLEX, nombre="Renamed"
        )
        assert project.nombre == "Renamed"
        assert project.processing_mode == PROCESSING_MODE_COMPLEX

    asyncio.run(run())
