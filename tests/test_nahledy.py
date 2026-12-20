"""Offline testy pro generování webových JPEG náhledů (nahledy.py)."""
import json
import os
from pathlib import Path

from PIL import Image

import nahledy
import prohlizec
from conftest import make_image, sample_analysis, sample_entities


def _write_record(output_dir: Path, image: str) -> None:
    record = {
        "image": image,
        "processed": "2026-12-16",
        "gemini_model": "g",
        "claude_model": "c",
        "entity_model": "h",
        "prompt_version": "abc",
        "language_hint": "auto",
        "context": "",
        "gemini_transcription": "SUROVÝ",
        "usage": [],
        "analysis": sample_analysis().model_dump(),
        "entities": sample_entities().model_dump(),
    }
    (output_dir / f"{Path(image).stem}.json").write_text(
        json.dumps(record, ensure_ascii=False), encoding="utf-8"
    )


def test_resizes_jpeg_and_converts_heic_and_png(tmp_path):
    inbox = tmp_path / "inbox"
    previews = tmp_path / "web_nahledy"
    inbox.mkdir()

    make_image(inbox / "IMG_001.JPG", size=(3200, 2400))
    make_image(inbox / "iphone foto.heic", size=(3000, 2000))
    make_image(inbox / "sken.png", size=(2400, 1200))

    rc = nahledy.main(["--inbox", str(inbox), "--vystup", str(previews)])
    assert rc == 0

    jpg_out = previews / "IMG_001.JPG"
    heic_out = previews / "iphone foto.heic.jpg"
    png_out = previews / "sken.png.jpg"
    assert jpg_out.is_file()
    assert heic_out.is_file()
    assert png_out.is_file()

    with Image.open(jpg_out) as im:
        assert im.format == "JPEG"
        assert im.size == (2000, 1500)
    with Image.open(heic_out) as im:
        assert im.format == "JPEG"
        assert max(im.size) == 2000
    with Image.open(png_out) as im:
        assert im.format == "JPEG"
        assert im.size == (2000, 1000)


def test_respects_exif_orientation(tmp_path):
    inbox = tmp_path / "inbox"
    previews = tmp_path / "web_nahledy"
    inbox.mkdir()

    src = inbox / "otocena.jpg"
    img = Image.new("RGB", (3000, 1000), (220, 210, 190))
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation = Rotate 90 CW
    img.save(src, format="JPEG", quality=90, exif=exif)

    stats = nahledy.build_previews(inbox, previews, max_edge=2000)
    assert stats["created"] == 1
    with Image.open(previews / "otocena.jpg") as out:
        assert out.size == (667, 2000)


def test_incremental_skip_mtime_update_and_force(tmp_path):
    inbox = tmp_path / "inbox"
    previews = tmp_path / "web_nahledy"
    inbox.mkdir()
    src = make_image(inbox / "listina.jpg", size=(2400, 1800))

    first = nahledy.build_previews(inbox, previews)
    assert first["created"] == 1
    assert first["skipped"] == 0
    dst = previews / "listina.jpg"
    first_mtime = dst.stat().st_mtime_ns

    second = nahledy.build_previews(inbox, previews)
    assert second["created"] == 0
    assert second["skipped"] == 1
    assert dst.stat().st_mtime_ns == first_mtime

    # Novější mtime originálu vyvolá přegenerování.
    os.utime(src, ns=(first_mtime + 5_000_000_000, first_mtime + 5_000_000_000))
    third = nahledy.build_previews(inbox, previews)
    assert third["created"] == 1
    assert third["skipped"] == 0

    # Přepínač --znovu vynutí přegenerování i při aktuálním mtime.
    rc = nahledy.main(["--inbox", str(inbox), "--vystup", str(previews), "--znovu"])
    assert rc == 0
    assert dst.stat().st_mtime_ns > first_mtime


def test_skips_hidden_unsupported_and_survives_corrupt_image(tmp_path, capsys):
    inbox = tmp_path / "inbox"
    previews = tmp_path / "web_nahledy"
    inbox.mkdir()

    (inbox / ".DS_Store").write_bytes(b"junk")
    (inbox / "poznamka.txt").write_text("neobrazek", encoding="utf-8")
    (inbox / "rozbita.jpg").write_bytes(b"not a valid jpeg")
    make_image(inbox / "dobra.jpg", size=(1200, 900))

    rc = nahledy.main(["--inbox", str(inbox), "--vystup", str(previews)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "rozbita.jpg" in out
    assert (previews / "dobra.jpg").is_file()
    assert not (previews / ".DS_Store").exists()
    assert not (previews / "poznamka.txt").exists()


def test_prune_and_limit_warning(tmp_path, capsys):
    inbox = tmp_path / "inbox"
    previews = tmp_path / "web_nahledy"
    inbox.mkdir()
    previews.mkdir()

    make_image(inbox / "platna.jpg", size=(1200, 900))
    (previews / "sirotek.jpg").write_bytes(b"stary")

    rc = nahledy.main(
        ["--inbox", str(inbox), "--vystup", str(previews), "--uklidit", "--limit-gb", "0.000001"]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert not (previews / "sirotek.jpg").exists()
    assert (previews / "platna.jpg").is_file()
    assert "1 smazáno" in out
    assert "POZOR: Velikost náhledů" in out


def test_prohlizec_uses_web_nahledy_including_converted_heic(tmp_path):
    inbox = tmp_path / "inbox"
    previews = tmp_path / "web_nahledy"
    output = tmp_path / "hotovo"
    inbox.mkdir()
    output.mkdir()

    make_image(inbox / "IMG_001.JPG", size=(2600, 1800))
    make_image(inbox / "iphone foto.heic", size=(2600, 1800))
    _write_record(output, "IMG_001.JPG")
    _write_record(output, "iphone foto.heic")

    assert nahledy.main(["--inbox", str(inbox), "--vystup", str(previews)]) == 0
    page_path, records = prohlizec.write_viewer(output, previews)
    assert page_path.is_file()

    by_image = {r["image"]: r for r in records}
    assert by_image["IMG_001.JPG"]["photo_url"] == "../web_nahledy/IMG_001.JPG"
    assert by_image["iphone foto.heic"]["photo_url"] == "../web_nahledy/iphone%20foto.heic.jpg"
    assert not (output / "_nahledy").exists()


def test_rejects_same_input_and_output_directory_including_symlink(tmp_path, capsys):
    import pytest

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    orig = make_image(inbox / "original.jpg", size=(3000, 2000))
    orig_bytes = orig.read_bytes()

    with pytest.raises(ValueError, match="nesmí být totožná"):
        nahledy.build_previews(inbox, inbox, force=True)

    symlink_out = tmp_path / "odkaz_na_inbox"
    symlink_out.symlink_to(inbox)
    with pytest.raises(ValueError, match="nesmí být totožná"):
        nahledy.build_previews(inbox, symlink_out, force=True)

    rc = nahledy.main(["--inbox", str(inbox), "--vystup", str(symlink_out), "--znovu"])
    assert rc == 1
    assert "nesmí být totožná" in capsys.readouterr().out
    assert orig.read_bytes() == orig_bytes, "originál v inbox/ musí zůstat nedotčený"
