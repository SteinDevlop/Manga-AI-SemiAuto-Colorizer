"""Pruebas del servicio de ingesta: validación por contenido y ZIP seguro."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from app.modules.images.repositories import natural_sort_key, order_indices
from app.modules.ingest import (
    IngestError,
    IngestLimits,
    ingest_inputs,
    inspect_image,
    sanitize_entry_name,
    sniff_kind,
)
from app.modules.projects.stages import (
    effective_current_stage,
    progress_percentage,
    stage_order_for,
)
from PIL import Image

LIMITS = IngestLimits(
    max_file_bytes=5 * 1024 * 1024,
    max_batch_files=50,
    max_archive_bytes=20 * 1024 * 1024,
    max_archive_entries=50,
    max_archive_uncompressed_bytes=30 * 1024 * 1024,
    max_image_pixels=4_000_000,
)


def img_bytes(fmt: str = "PNG", color=(10, 20, 30), size=(8, 8)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


def write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def make_zip(tmp_path: Path, name: str, members: dict[str, bytes]) -> Path:
    path = tmp_path / name
    with zipfile.ZipFile(path, "w") as zf:
        for member, data in members.items():
            zf.writestr(member, data)
    return path


def run(tmp_path: Path, inputs):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return ingest_inputs(inputs, work, LIMITS)


# ------------------------------------------------------------- por contenido
@pytest.mark.parametrize(
    "client_name", ["1.png", "hola.webp", "1", "Capítulo final.JPG", "日本語", "a" * 300]
)
def test_any_client_name_is_accepted_when_content_is_an_image(tmp_path, client_name):
    path = write(tmp_path, "up.bin", img_bytes("PNG"))
    batch = run(tmp_path, [(client_name, path)])
    assert len(batch.candidates) == 1
    cand = batch.candidates[0]
    assert cand.info.mime == "image/png" and cand.info.extension == ".png"
    assert batch.results[0]["status"] == "pending"


def test_extension_comes_from_real_format_not_from_name(tmp_path):
    path = write(tmp_path, "up.bin", img_bytes("JPEG"))
    info = inspect_image(path, LIMITS.max_image_pixels)
    assert (info.mime, info.extension, info.width, info.height) == ("image/jpeg", ".jpg", 8, 8)


def test_webp_is_accepted(tmp_path):
    info = inspect_image(write(tmp_path, "x", img_bytes("WEBP")), LIMITS.max_image_pixels)
    assert info.extension == ".webp"


def test_non_image_with_image_extension_is_rejected(tmp_path):
    path = write(tmp_path, "up.bin", b"esto no es una imagen")
    batch = run(tmp_path, [("falsa.png", path)])
    assert not batch.candidates
    assert batch.results[0]["code"] == "invalid_image"


def test_disallowed_format_is_rejected_with_stable_code(tmp_path):
    path = write(tmp_path, "up.bin", img_bytes("GIF"))
    batch = run(tmp_path, [("a.gif", path)])
    assert batch.results[0]["code"] == "unsupported_format"


def test_empty_and_truncated_files(tmp_path):
    with pytest.raises(IngestError) as exc:
        inspect_image(write(tmp_path, "e", b""), LIMITS.max_image_pixels)
    assert exc.value.code == "invalid_image"
    data = img_bytes("PNG", size=(200, 200))
    with pytest.raises(IngestError):
        inspect_image(write(tmp_path, "t", data[: len(data) // 2]), LIMITS.max_image_pixels)


def test_too_many_pixels(tmp_path):
    path = write(tmp_path, "big", img_bytes("PNG", size=(3000, 3000)))
    with pytest.raises(IngestError) as exc:
        inspect_image(path, LIMITS.max_image_pixels)
    assert exc.value.code == "image_too_many_pixels"


def test_sha256_is_stable_for_identical_content(tmp_path):
    a = inspect_image(write(tmp_path, "a", img_bytes()), LIMITS.max_image_pixels)
    b = inspect_image(write(tmp_path, "b", img_bytes()), LIMITS.max_image_pixels)
    assert a.sha256 == b.sha256


# ----------------------------------------------------------------------- zip
def test_zip_extracts_images_one_by_one_in_arrival_order(tmp_path):
    z = make_zip(
        tmp_path,
        "manga.zip",
        {
            "10.png": img_bytes(color=(1, 1, 1)),
            "2.png": img_bytes(color=(2, 2, 2)),
            "hola.webp": img_bytes("WEBP"),
        },
    )
    batch = run(tmp_path, [("manga.zip", z)])
    assert batch.results[0]["kind"] == "archive"
    assert [c.display_name for c in batch.candidates] == ["10.png", "2.png", "hola.webp"]
    assert all(e["status"] == "pending" for e in batch.results[0]["entries"])


def test_zip_with_same_filename_in_different_folders_keeps_both(tmp_path):
    z = make_zip(
        tmp_path,
        "m.zip",
        {"cap1/001.png": img_bytes(color=(1, 1, 1)), "cap2/001.png": img_bytes(color=(9, 9, 9))},
    )
    batch = run(tmp_path, [("m.zip", z)])
    assert [c.display_name for c in batch.candidates] == ["cap1/001.png", "cap2/001.png"]
    assert len({c.path for c in batch.candidates}) == 2


def test_zip_ignores_system_entries_and_non_images(tmp_path):
    z = make_zip(
        tmp_path,
        "m.zip",
        {
            "__MACOSX/._1.png": b"basura",
            ".DS_Store": b"x",
            "Thumbs.db": b"x",
            "notas.txt": b"hola",
            "1.png": img_bytes(),
        },
    )
    batch = run(tmp_path, [("m.zip", z)])
    assert [c.display_name for c in batch.candidates] == ["1.png"]
    codes = {e.get("code") for e in batch.results[0]["entries"]}
    assert {"ignored_entry", "not_an_image"} <= codes


def test_zip_slip_names_never_escape_the_workdir(tmp_path):
    z = make_zip(
        tmp_path,
        "m.zip",
        {"../../evil.png": img_bytes(), "..\\..\\evil2.png": img_bytes(color=(5, 5, 5))},
    )
    batch = run(tmp_path, [("m.zip", z)])
    work = (tmp_path / "work").resolve()
    for cand in batch.candidates:
        assert cand.path.resolve().is_relative_to(work)
        assert ".." not in cand.display_name
    assert not (tmp_path.parent / "evil.png").exists()


def test_zip_too_many_entries(tmp_path):
    z = make_zip(
        tmp_path, "m.zip", {f"{i}.png": img_bytes() for i in range(LIMITS.max_archive_entries + 1)}
    )
    batch = run(tmp_path, [("m.zip", z)])
    assert batch.results[0]["code"] == "too_many_entries"
    assert not batch.candidates


def test_zip_bomb_by_uncompressed_size_is_stopped_while_reading(tmp_path):
    big = b"\x00" * (4 * 1024 * 1024)
    limits = IngestLimits(
        **{
            **LIMITS.__dict__,
            "max_archive_uncompressed_bytes": 6 * 1024 * 1024,
            "max_file_bytes": 5 * 1024 * 1024,
        }
    )
    z = make_zip(tmp_path, "m.zip", {"a.bin": big, "b.bin": big})
    (tmp_path / "work").mkdir()
    batch = ingest_inputs([("m.zip", z)], tmp_path / "work", limits)
    assert batch.results[0]["code"] == "archive_bomb_suspected"


def test_high_compression_ratio_is_flagged(tmp_path):
    z = make_zip(tmp_path, "m.zip", {"a.bin": b"\x00" * (4 * 1024 * 1024)})
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("a.bin", b"\x00" * (4 * 1024 * 1024))
    batch = run(tmp_path, [("m.zip", z)])
    assert batch.results[0]["code"] == "archive_bomb_suspected"


def test_encrypted_entry_reported_per_entry(tmp_path):
    z = make_zip(tmp_path, "m.zip", {"1.png": img_bytes(), "2.png": img_bytes(color=(3, 3, 3))})
    raw = bytearray(z.read_bytes())
    # Marca la primera entrada como cifrada (bit 0 de flag_bits) en cabecera local y central.
    for sig in (b"PK\x03\x04", b"PK\x01\x02"):
        pos = raw.find(sig)
        off = pos + (6 if sig == b"PK\x03\x04" else 8)
        raw[off] |= 0x1
    z.write_bytes(bytes(raw))
    batch = run(tmp_path, [("m.zip", z)])
    entries = batch.results[0]["entries"]
    assert entries[0]["code"] == "encrypted_entry"
    assert len(batch.candidates) == 1


def test_nested_zip_not_extracted(tmp_path):
    inner = make_zip(tmp_path, "inner.zip", {"1.png": img_bytes()}).read_bytes()
    z = make_zip(tmp_path, "m.zip", {"inner.zip": inner, "ok.png": img_bytes()})
    batch = run(tmp_path, [("m.zip", z)])
    assert [c.display_name for c in batch.candidates] == ["ok.png"]
    assert any(e.get("code") == "nested_archive_not_supported" for e in batch.results[0]["entries"])


def test_corrupt_zip_is_a_controlled_error(tmp_path):
    path = write(tmp_path, "m.zip", b"PK\x03\x04" + b"corrupto" * 10)
    batch = run(tmp_path, [("m.zip", path)])
    assert batch.results[0]["code"] == "invalid_archive"


def test_cbz_and_rar_by_content(tmp_path):
    cbz = make_zip(tmp_path, "m.cbz", {"1.png": img_bytes()})
    rar = write(tmp_path, "m.rar", b"Rar!\x1a\x07\x00restodelarchivo")
    batch = run(tmp_path, [("m.cbz", cbz), ("m.rar", rar)])
    assert len(batch.candidates) == 1
    assert batch.results[1]["code"] == "unsupported_archive"
    assert sniff_kind(cbz) == "zip" and sniff_kind(rar) == "unsupported_archive"


def test_cp437_names_are_repaired(tmp_path):
    """ZIP heredado: nombre UTF-8 guardado sin la bandera UTF-8 (zipfile lo lee como cp437)."""
    path = tmp_path / "m.zip"
    name = "página 1.png"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("p__gina 1.png", img_bytes())  # mismo largo en bytes que "página 1.png"
    raw = path.read_bytes().replace(b"p__gina 1.png", name.encode("utf-8"))
    path.write_bytes(raw)
    with zipfile.ZipFile(path) as zf:
        assert zf.infolist()[0].filename != name  # confirma que zipfile lo decodifica mal
    batch = run(tmp_path, [("m.zip", path)])
    assert batch.candidates[0].display_name == name


def test_mixed_batch_results_keep_input_order(tmp_path):
    a = write(tmp_path, "a", img_bytes())
    bad = write(tmp_path, "b", b"nada")
    z = make_zip(tmp_path, "z.zip", {"x.png": img_bytes(color=(7, 7, 7))})
    batch = run(tmp_path, [("hola.webp", a), ("roto.png", bad), ("z.zip", z)])
    assert [r["index"] for r in batch.results] == [0, 1, 2]
    assert [r.get("kind") for r in batch.results] == ["image", "image", "archive"]
    assert batch.results[1]["status"] == "error"


def test_sanitize_entry_name():
    assert sanitize_entry_name("../../a/./b\\c.png") == "a/b/c.png"
    assert sanitize_entry_name("") == "imagen"
    assert sanitize_entry_name("x\x00y\x07.png") == "xy.png"
    assert len(sanitize_entry_name("a" * 1000)) <= 255


# ----------------------------------------------------------------- orden
def test_natural_order_numbers_case_and_prefixes():
    names = ["10.png", "2.png", "1.png", "A2.png", "a10.png", "a1b.png", "a1.png", "hola.webp"]
    order = sorted(names, key=natural_sort_key)
    assert order.index("2.png") < order.index("10.png")
    assert order.index("A2.png") < order.index("a10.png")
    assert order.index("a1.png") < order.index("a1b.png")


def test_order_indices_keeps_duplicate_names_distinct():
    pos = order_indices(["1.png", "1.png", "2.png"])
    assert sorted(pos) == [0, 1, 2]
    assert pos[0] < pos[1] < pos[2]


def test_order_indices_zip_paths_folder_then_file():
    names = ["cap2/1.png", "cap1/10.png", "cap1/2.png"]
    pos = order_indices(names)
    assert [n for _, n in sorted(zip(pos, names, strict=True))] == [
        "cap1/2.png",
        "cap1/10.png",
        "cap2/1.png",
    ]


# --------------------------------------------------------------- etapas
def test_stage_orders_per_mode():
    assert stage_order_for("fast") == ["upload", "colorize", "export"]
    assert stage_order_for("complex")[:2] == ["upload", "analysis"]
    assert stage_order_for(None) == stage_order_for("complex")


def test_fast_progress_and_effective_stage():
    assert progress_percentage(["upload"], "fast") == 33
    assert progress_percentage(["upload", "analysis"], "fast") == 33
    # proyecto fast antiguo atascado en analysis -> primera etapa pendiente válida
    assert effective_current_stage("analysis", ["upload"], "fast") == "colorize"
    assert effective_current_stage("colorize", ["upload"], "fast") == "colorize"
