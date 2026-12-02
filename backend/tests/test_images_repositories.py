"""RED/GREEN tests for ImageRepository.

Verifies that ImageRepository exposes the expected CRUD methods plus
list-by-project and hash lookup ports. No database connection required —
only class introspection.
"""

from app.modules.images.repositories import ImageRepository

EXPECTED_METHODS = {"get", "list", "create", "update", "delete", "exists"}


def test_image_repository_has_crud_methods():
    """ImageRepository must expose get, list, create, update, delete, exists."""
    methods = {name for name in dir(ImageRepository) if not name.startswith("_")}
    assert EXPECTED_METHODS.issubset(methods)


def test_image_repository_has_lookup_ports():
    """ImageRepository must expose list_by_project, exists_by_hash, get_by_hash."""
    methods = {name for name in dir(ImageRepository) if not name.startswith("_")}
    assert {"list_by_project", "exists_by_hash", "get_by_hash"}.issubset(methods)


def test_image_repository_has_list_by_project():
    """ImageRepository.list must accept project_id and estado filters."""
    import inspect as py_inspect

    sig = py_inspect.signature(ImageRepository.list)
    assert "project_id" in sig.parameters
    assert "estado" in sig.parameters
