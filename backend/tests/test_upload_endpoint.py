"""Pruebas HTTP de ``POST /projects/{id}/images`` con SQLite en memoria."""

from __future__ import annotations

import io
import zipfile

import pytest
from app.core import security
from app.core.config import get_settings
from app.infrastructure.database.base import Base
from app.infrastructure.database.session import get_session
from app.main import app
from app.modules.users.repositories import UserRepository
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

PASSWORD = "correct-horse-battery"


def _import_all_models() -> None:
    import app.modules.assets.models  # noqa: F401
    import app.modules.character_analysis.models  # noqa: F401
    import app.modules.character_configuration.models  # noqa: F401
    import app.modules.character_memory.models  # noqa: F401
    import app.modules.colorization.models  # noqa: F401
    import app.modules.images.models  # noqa: F401
    import app.modules.model_registry.models  # noqa: F401
    import app.modules.page_analysis.models  # noqa: F401
    import app.modules.projects.models  # noqa: F401
    import app.modules.users.models  # noqa: F401


def png(color=(1, 2, 3), size=(8, 8), fmt="PNG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


def zip_bytes(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(security, "BCRYPT_ROUNDS", 4)
    monkeypatch.setattr(get_settings(), "STORAGE_ROOT", str(tmp_path / "storage"))
    _import_all_models()
    engine = create_async_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async def _override():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override
    with TestClient(app) as c:

        async def _setup():
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with factory() as session:
                await UserRepository(session).create(
                    email="u@example.com", hashed_password=security.get_password_hash(PASSWORD)
                )

        c.portal.call(_setup)
        token = c.post(
            "/api/v1/auth/token", data={"username": "u@example.com", "password": PASSWORD}
        )
        c.headers.update({"Authorization": f"Bearer {token.json()['access_token']}"})
        yield c
    app.dependency_overrides.clear()


def new_project(client, mode="fast", name=None):
    r = client.post(
        "/api/v1/projects",
        json={
            "nombre": name or f"p-{mode}-{len(client.get('/api/v1/projects').json())}",
            "processing_mode": mode,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


def upload(client, pid, files):
    return client.post(
        f"/api/v1/projects/{pid}/images",
        files=[("files", (name, data, mime)) for name, data, mime in files],
    )


def test_any_file_name_is_accepted_and_mime_is_ignored(client):
    pid = new_project(client)
    files = [
        ("hola.webp", png((1, 1, 1)), "application/octet-stream"),
        ("1.png", png((2, 2, 2)), ""),
        ("Capítulo final.JPG", png((3, 3, 3), fmt="JPEG"), "text/plain"),
        ("sin_extension", png((4, 4, 4)), "image/png"),
    ]
    r = upload(client, pid, files)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["stored_count"] == 4 and body["error_count"] == 0
    assert [i["orden"] for i in body["stored"]] == [0, 1, 2, 3]
    assert {i["mime_type"] for i in body["stored"]} == {"image/png", "image/jpeg"}
    assert all("ruta_archivo" not in i for i in body["stored"])


def test_natural_order_in_a_single_request(client):
    pid = new_project(client)
    names = ["10.png", "2.png", "1.png"]
    r = upload(client, pid, [(n, png((i * 40, 0, 0)), "image/png") for i, n in enumerate(names)])
    stored = {i["nombre_archivo_original"]: i["orden"] for i in r.json()["stored"]}
    assert stored == {"1.png": 0, "2.png": 1, "10.png": 2}


def test_same_image_twice_is_skipped_not_500(client):
    pid = new_project(client)
    data = png()
    r1 = upload(client, pid, [("1.png", data, "image/png")])
    assert r1.status_code == 201
    r2 = upload(client, pid, [("otro_nombre.png", data, "image/png")])
    assert r2.status_code == 201, r2.text
    assert r2.json()["stored_count"] == 0 and r2.json()["skipped_count"] == 1
    assert r2.json()["results"][0]["code"] == "duplicate"


def test_duplicate_inside_the_same_batch(client):
    pid = new_project(client)
    data = png()
    r = upload(
        client,
        pid,
        [
            ("a.png", data, "image/png"),
            ("b.png", data, "image/png"),
            ("c.png", png((9, 9, 9)), "image/png"),
        ],
    )
    assert r.status_code == 201
    assert r.json()["stored_count"] == 2 and r.json()["skipped_count"] == 1


def test_same_image_in_two_projects_is_allowed(client):
    data = png()
    for _ in range(2):
        pid = new_project(client)
        r = upload(client, pid, [("1.png", data, "image/png")])
        assert r.status_code == 201 and r.json()["stored_count"] == 1


def test_repeated_filenames_in_batch_get_distinct_orders(client):
    pid = new_project(client)
    r = upload(
        client,
        pid,
        [("1.png", png((1, 1, 1)), "image/png"), ("1.png", png((2, 2, 2)), "image/png")],
    )
    assert sorted(i["orden"] for i in r.json()["stored"]) == [0, 1]


def test_appending_continues_the_order(client):
    pid = new_project(client)
    upload(client, pid, [("1.png", png((1, 1, 1)), "image/png")])
    r = upload(client, pid, [("2.png", png((2, 2, 2)), "image/png")])
    assert r.json()["stored"][0]["orden"] == 1


def test_zip_is_extracted_and_queued(client):
    pid = new_project(client)
    z = zip_bytes(
        {
            "cap1/2.png": png((1, 1, 1)),
            "cap1/10.png": png((2, 2, 2)),
            "cap2/1.png": png((3, 3, 3)),
            "__MACOSX/._1.png": b"x",
            "leeme.txt": b"hola",
        }
    )
    r = upload(client, pid, [("manga.zip", z, "application/zip")])
    assert r.status_code == 201, r.text
    body = r.json()
    assert [i["nombre_archivo_original"] for i in body["stored"]] == [
        "cap1/2.png",
        "cap1/10.png",
        "cap2/1.png",
    ]
    assert body["skipped_count"] == 2
    listed = client.get(f"/api/v1/projects/{pid}/images").json()
    assert [i["estado"] for i in listed] == ["pending"] * 3


def test_zip_and_loose_images_together(client):
    pid = new_project(client)
    z = zip_bytes({"a.png": png((1, 1, 1))})
    r = upload(
        client, pid, [("m.zip", z, "application/zip"), ("b.png", png((2, 2, 2)), "image/png")]
    )
    assert r.status_code == 201 and r.json()["stored_count"] == 2
    assert [x["kind"] for x in r.json()["results"]] == ["archive", "image"]


def test_partial_errors_do_not_block_valid_files(client):
    pid = new_project(client)
    r = upload(
        client, pid, [("ok.png", png(), "image/png"), ("falsa.png", b"no soy imagen", "image/png")]
    )
    assert r.status_code == 201
    body = r.json()
    assert body["stored_count"] == 1 and body["error_count"] == 1
    assert body["errors"][0]["code"] == "invalid_image"


def test_nothing_valid_returns_422_with_details(client):
    pid = new_project(client)
    r = upload(client, pid, [("falsa.png", b"nada", "image/png")])
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "no_valid_images"
    assert body["details"]["errors"][0]["code"] == "invalid_image"


def test_unknown_project_is_404(client):
    r = upload(client, "00000000-0000-0000-0000-000000000000", [("a.png", png(), "image/png")])
    assert r.status_code == 404


def test_original_content_endpoint_serves_the_file_without_exposing_paths(client):
    pid = new_project(client)
    data = png((50, 60, 70))
    img = upload(client, pid, [("x.png", data, "image/png")]).json()["stored"][0]
    r = client.get(f"/api/v1/projects/{pid}/images/{img['id']}/original")
    assert r.status_code == 200 and r.content == data
    other = new_project(client)
    assert client.get(f"/api/v1/projects/{other}/images/{img['id']}/original").status_code == 404


def test_fast_project_has_its_own_stage_order_and_reaches_colorize(client):
    pid = new_project(client, "fast")
    detail = client.get(f"/api/v1/projects/{pid}").json()
    assert detail["stage_order"] == ["upload", "colorize", "export"]
    r = client.patch(
        f"/api/v1/projects/{pid}/stage", json={"stage": "upload", "action": "complete"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["current_stage"] == "colorize"
    assert client.get(f"/api/v1/projects/{pid}").json()["progreso"] == 33
    assert client.patch(
        f"/api/v1/projects/{pid}/stage", json={"stage": "analysis", "action": "complete"}
    ).status_code in (400, 403)


def test_complex_project_keeps_full_stage_order(client):
    pid = new_project(client, "complex")
    assert len(client.get(f"/api/v1/projects/{pid}").json()["stage_order"]) == 7


def test_export_without_results_is_409(client):
    pid = new_project(client)
    upload(client, pid, [("a.png", png(), "image/png")])
    assert client.get(f"/api/v1/projects/{pid}/export").status_code == 409


# ------------------------------------------------------- modo Completo (/pages)
def upload_page(client, pid, name, data, mime="application/octet-stream"):
    return client.post("/api/v1/pages", data={"project_id": pid}, files={"file": (name, data, mime)})


def test_complex_page_accepts_any_name_and_ignores_declared_mime(client):
    pid = new_project(client, "complex")
    for name in ("hola.webp", "1", "Capítulo final.JPG"):
        r = upload_page(client, pid, name, png((len(name), 0, 0)))
        assert r.status_code == 201, (name, r.text)
        assert r.json()["mime_type"] == "image/png" and r.json()["ancho"] == 8


def test_complex_same_image_in_two_projects_no_longer_500(client):
    data = png((7, 7, 7))
    a, b = new_project(client, "complex"), new_project(client, "complex")
    assert upload_page(client, a, "1.png", data).status_code == 201
    r = upload_page(client, b, "1.png", data)
    assert r.status_code == 201, r.text
    again = upload_page(client, a, "x.png", data)
    assert again.status_code == 201 and again.json()["id"] == upload_page(client, a, "y.png", data).json()["id"]


def test_complex_rejects_non_images_by_content(client):
    pid = new_project(client, "complex")
    r = upload_page(client, pid, "falsa.png", b"no soy imagen", "image/png")
    assert r.status_code == 400 and r.json()["code"] == "invalid_image"


def test_complex_zip_with_single_image_is_accepted(client):
    pid = new_project(client, "complex")
    r = upload_page(client, pid, "p.zip", zip_bytes({"carpeta/pagina.png": png((3, 3, 3))}), "application/zip")
    assert r.status_code == 201, r.text
    assert r.json()["nombre_archivo_original"].endswith("pagina.png")


def test_complex_zip_with_many_images_gives_clear_error(client):
    pid = new_project(client, "complex")
    z = zip_bytes({"1.png": png((1, 1, 1)), "2.png": png((2, 2, 2))})
    r = upload_page(client, pid, "p.zip", z, "application/zip")
    assert r.status_code == 400 and r.json()["code"] == "single_image_required"
    assert "modo Rápido" in r.json()["message"]
