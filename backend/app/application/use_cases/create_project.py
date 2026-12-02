"""Create project use case.

Creates a new project with a unique name, optional description, and a
processing mode. The mode is chosen once at creation and is immutable
afterwards (enforced by :class:`ProjectRepository.update`).
Depends on the project repository port, never on concrete ORM models.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.core.exceptions import ConflictError, ValidationError
from app.core.logging import get_logger
from app.modules.images.models import VALID_PROCESSING_MODES

logger = get_logger(__name__)


class ProjectRepository(Protocol):
    """Port for project persistence operations."""

    async def exists_by_name(self, *, nombre: str) -> bool:  # pragma: no cover - protocol stub
        """Return True when a project with the given name already exists."""
        ...

    async def create(
        self, *, nombre: str, description: str | None, processing_mode: str
    ) -> object:  # pragma: no cover - protocol stub
        """Create and persist a project, returning the persisted entity."""
        ...


@dataclass(frozen=True)
class CreateProjectInput:
    """Input data for creating a project."""

    nombre: str
    descripcion: str | None = None
    processing_mode: str | None = None


@dataclass(frozen=True)
class ProjectOutput:
    """Simple output DTO for a project, never an ORM model."""

    id: str
    nombre: str
    descripcion: str | None
    processing_mode: str
    created_at: str


class CreateProjectUseCase:
    """Create a project ensuring its name is unique and the mode is valid."""

    def __init__(
        self,
        project_repository: ProjectRepository,
    ) -> None:
        self._project_repository = project_repository

    async def execute(self, input_data: CreateProjectInput) -> ProjectOutput:
        """Execute the create project use case.

        Raises:
            ConflictError: when a project with the same name already exists.
            ValidationError: when processing_mode is not a valid mode.
        """
        try:
            if await self._project_repository.exists_by_name(nombre=input_data.nombre):
                logger.warning("Intento de crear proyecto duplicado: %s", input_data.nombre)
                raise ConflictError(
                    message="A project with this name already exists.",
                    details={"field": "nombre", "reason": "duplicate_name"},
                )

            processing_mode = input_data.processing_mode or "complex"
            if processing_mode not in VALID_PROCESSING_MODES:
                raise ValidationError(
                    message=f"Invalid processing_mode: {processing_mode!r}.",
                    details={
                        "field": "processing_mode",
                        "reason": "invalid_value",
                        "allowed": sorted(VALID_PROCESSING_MODES),
                    },
                )

            entity = await self._project_repository.create(
                nombre=input_data.nombre,
                descripcion=input_data.descripcion,
                processing_mode=processing_mode,
            )

            logger.info(
                "Proyecto creado exitosamente: %s (%s, modo=%s)",
                entity.id,
                entity.nombre,
                entity.processing_mode,
            )
            return ProjectOutput(
                id=str(entity.id),
                nombre=entity.nombre,
                descripcion=entity.descripcion,
                processing_mode=entity.processing_mode,
                created_at=entity.created_at.isoformat(),
            )
        except (ConflictError, ValidationError):
            raise
        except Exception as exc:  # pragma: no cover - infra failure path
            logger.exception("Error al crear proyecto '%s': %s", input_data.nombre, exc)
            raise
