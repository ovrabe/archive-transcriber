"""Testy souhrnného rejstříku hotovo/index.csv – bez API."""
import csv
import json

import rejstrik
from conftest import make_image, sample_analysis, sample_entities
from test_offline import run


def _write_record(folder, image: str, date_iso: str = "1615-02-25", **analysis_changes):
    entities = sample_entities().model_dump()
    entities["document_date"]["normalized"] = date_iso
    entities["document_date"]["as_written"] = date_iso or ""
    record = {
        "image": image,
        "processed": "2026-12-15",
        "gemini_model": "g",
        "claude_model": "c",
        "entity_model": "h",
        "prompt_version": "abc",
        "language_hint": "auto",
        "context": "",
        "gemini_transcription": "SUROVÝ",
        "usage": [],
        "analysis": sample_analysis(**analysis_changes).model_dump(),
        "entities": entities,
    }
    stem = image.rsplit(".", 1)[0]
    (folder / f"{stem}.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


def _read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as csv_file:
        return list(csv.DictReader(csv_file))


def test_empty_output_folder_writes_header_only(tmp_path):
    output = tmp_path / "hotovo"
    output.mkdir()
    assert rejstrik.main(["--vystup", str(output)]) == 0
    with (output / "index.csv").open(encoding="utf-8-sig", newline="") as csv_file:
        rows = list(csv.reader(csv_file))
    assert rows == [rejstrik.CSV_HEADER]


def test_missing_output_folder(tmp_path, capsys):
    assert rejstrik.main(["--vystup", str(tmp_path / "neni")]) == 1
    assert "nejdřív spusť prepis.py" in capsys.readouterr().out


def test_index_sorts_chronologically_and_skips_invalid_json(tmp_path, capsys):
    output = tmp_path / "hotovo"
    output.mkdir()
    (output / "cizi.json").write_text('{"neco": 1}', encoding="utf-8")
    (output / "rozbity.json").write_text("{nedokončený", encoding="utf-8")
    _write_record(output, "bez_data.jpg", date_iso="")
    _write_record(output, "pozdejsi.jpg", date_iso="1643-03-12", summary_cs="První řádek\nDruhý řádek",
                  photo_quality={"readability": "dobrá", "issues": [], "note": ""})
    _write_record(output, "starsi.jpg", date_iso="1615-02-25")

    assert rejstrik.main(["--vystup", str(output)]) == 0
    rows = _read_csv(output / "index.csv")
    assert [row["soubor"] for row in rows] == ["starsi.jpg", "pozdejsi.jpg", "bez_data.jpg"]
    assert rows[0]["pisatel"] == "Zeelandre, Jacques de"
    assert rows[0]["spornych_mist"] == "1"
    assert rows[0]["znovu_vyfotit"] == "ano"
    assert rows[1]["regest"] == "První řádek Druhý řádek"
    assert rows[1]["znovu_vyfotit"] == "ne"
    assert capsys.readouterr().out.count("není záznam strany") == 2


def test_prepis_updates_index_csv(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    assert run(folders) == 0
    rows = _read_csv(output / "index.csv")
    assert len(rows) == 1
    assert rows[0]["soubor"] == "listina.jpg"
    assert rows[0]["osoby"] == "Zeelandre, Jacques de"
    assert rows[0]["temata"] == "nevyplacená penze"


def test_csv_neutralizes_formula_prefixes(tmp_path):
    output = tmp_path / "hotovo"
    output.mkdir()
    _write_record(output, "listina.jpg", summary_cs="= por assignar =")
    assert rejstrik.main(["--vystup", str(output)]) == 0
    rows = _read_csv(output / "index.csv")
    assert rows[0]["regest"] == "'= por assignar ="
