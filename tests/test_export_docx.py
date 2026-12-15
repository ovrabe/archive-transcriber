"""Testy exportu do Wordu (.docx) – bez API."""
import json

from docx import Document

import export_docx
from conftest import sample_analysis, sample_entities


def _write_record(folder, image: str, date_iso: str):
    entities = sample_entities().model_dump()
    entities["document_date"]["normalized"] = date_iso
    entities["document_date"]["as_written"] = date_iso
    record = {
        "image": image,
        "processed": "2026-12-15",
        "gemini_model": "g",
        "claude_model": "c",
        "entity_model": "h",
        "prompt_version": "abc",
        "language_hint": "es",
        "context": "",
        "gemini_transcription": "SUROVÝ",
        "usage": [],
        "analysis": sample_analysis().model_dump(),
        "entities": entities,
    }
    stem = image.rsplit(".", 1)[0]
    (folder / f"{stem}.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


def test_missing_output_folder_returns_error(tmp_path, capsys):
    assert export_docx.main(["--vystup", str(tmp_path / "neni")]) == 1
    assert "nejdřív spusť prepis.py" in capsys.readouterr().out


def test_exports_chronological_docx_with_tables(tmp_path):
    output = tmp_path / "hotovo"
    output.mkdir()
    _write_record(output, "pozdejsi.jpg", "1643-03-12")
    _write_record(output, "starsi.jpg", "1615-02-25")

    out_file = output / "archivni_listiny.docx"
    assert export_docx.main(["--vystup", str(output)]) == 0
    assert out_file.exists()

    doc = Document(out_file)
    paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
    joined = "\n".join(paragraphs)
    assert paragraphs.index("úřední dopis – starsi.jpg") < paragraphs.index("úřední dopis – pozdejsi.jpg")
    assert " 1  V. S. me mande auisar" in joined
    assert len(doc.tables) == 4  # 2 dokumenty × (sporná místa + osoby)


def test_single_file_export_and_missing_target(tmp_path, capsys):
    output = tmp_path / "hotovo"
    output.mkdir()
    _write_record(output, "a.jpg", "1615-02-25")
    _write_record(output, "b.jpg", "1643-03-12")

    custom = tmp_path / "jen_b.docx"
    assert export_docx.main(["--vystup", str(output), "--soubor", "b.jpg",
                             "--vystupni-soubor", str(custom)]) == 0
    text = "\n".join(p.text for p in Document(custom).paragraphs)
    assert "b.jpg" in text and "a.jpg" not in text

    assert export_docx.main(["--vystup", str(output), "--soubor", "chybi.jpg"]) == 1
    assert "není" in capsys.readouterr().out
