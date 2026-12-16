"""Offline testy zpětného doplnění sémantických vztahů (vztahy.py) v tmp_path."""
import json
from pathlib import Path

import korpus
import modely
import naklady
import vztahy
from conftest import sample_analysis, sample_entities


def _write_legacy_record(folder: Path, image: str, *, with_relations: bool = False) -> Path:
    """Zapíše JSON záznam bez pole relations (jako ze starší verze před Fází 3)."""
    entities = sample_entities(
        persons=[
            {
                "name_as_written": "Cardinal Dietrichstein",
                "name_normalized": "Ditrichštejna, František z",
                "role": "pisatel",
                "title_or_function": "kardinál",
                "quote": "Cardinal Dietrichstein",
                "uncertain": False,
            },
            {
                "name_as_written": "Baron de Lambeye",
                "name_normalized": "Lambeye, Baron de",
                "role": "adresát",
                "title_or_function": "baron",
                "quote": "al Baron de Lambeye",
                "uncertain": False,
            },
        ]
    ).model_dump()
    if not with_relations:
        del entities["relations"]
    else:
        entities["relations"] = [
            {
                "subject": "Ditrichštejna, František z",
                "subject_type": "person",
                "predicate": "stávající vztah",
                "object": "Lambeye, Baron de",
                "object_type": "person",
                "quote": "původní",
                "uncertain": False,
            }
        ]

    record = {
        "image": image,
        "processed": "2026-12-15",
        "gemini_model": "gemini-4-carbon",
        "claude_model": "claude-opus-5-5",
        "entity_model": "claude-haiku-5-5",
        "prompt_version": "oldver1234",
        "language_hint": "es",
        "context": "",
        "gemini_transcription": "SUROVÝ",
        "usage": [{"model": "claude-opus-5-5", "input_tokens": 1000, "output_tokens": 500, "cost_usd": 0.014}],
        "analysis": sample_analysis(
            corrected_transcription="Cardinal Dietrichstein debe 40 000 fl. al Baron de Lambeye",
            translation_cs="Kardinál Ditrichštejn dluží 40 000 zl. baronu z Lambeye.",
        ).model_dump(),
        "entities": entities,
    }
    path = folder / f"{Path(image).stem}.json"
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    return path


def test_vztahy_missing_folder_and_missing_api_key(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(vztahy, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    assert vztahy.main(["--vystup", str(tmp_path / "neexistuje")]) == 1
    assert "neexistuje" in capsys.readouterr().out

    empty = tmp_path / "hotovo"
    empty.mkdir()
    assert vztahy.main(["--vystup", str(empty)]) == 1
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().out

    assert vztahy.main(["--vystup", str(empty), "--jen-gemini"]) == 1
    assert "GEMINI_API_KEY" in capsys.readouterr().out


def test_backfill_relations_text_only_idempotent_and_updates_corpus(monkeypatch, tmp_path):
    output = tmp_path / "hotovo"
    output.mkdir()
    _write_legacy_record(output, "listina1.jpg", with_relations=False)
    _write_legacy_record(output, "listina2.jpg", with_relations=True)

    monkeypatch.setattr(vztahy, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    ocr_called = []
    entity_calls = []

    monkeypatch.setattr(modely, "transcribe_with_gemini", lambda *a, **kw: ocr_called.append("gemini"))
    monkeypatch.setattr(modely, "review_with_claude", lambda *a, **kw: ocr_called.append("claude_vision"))
    monkeypatch.setattr(modely, "create_clients", lambda **kw: (None, "fake_claude_client"))

    def fake_extract_entities(client, analysis, model=""):
        entity_calls.append((client, analysis.corrected_transcription, analysis.translation_cs, model))
        extracted = sample_entities(
            # Úmyslně jiné datum, abychom ověřili, že výchozí režim zachová původní pole a doplní jen relations.
            document_date={"as_written": "JINÉ", "normalized": "1699", "meaning": "", "quote": "", "uncertain": False},
            relations=[
                {
                    "subject": "Ditrichštejna, František z",
                    "subject_type": "person",
                    "predicate": "dluží 40 000 zl.",
                    "object": "Lambeye, Baron de",
                    "object_type": "person",
                    "quote": "debe 40 000 fl. al Baron de Lambeye",
                    "uncertain": False,
                }
            ],
        )
        return extracted, naklady.Usage(model or "claude-haiku-5-5", 600, 180)

    monkeypatch.setattr(modely, "extract_entities", fake_extract_entities)

    # 1. běh: zpracuje jen listina1.json (která nemá relations), listina2.json přeskočí, OCR vůbec nevolá.
    assert vztahy.main(["--vystup", str(output)]) == 0
    assert ocr_called == []
    assert len(entity_calls) == 1
    assert "40 000 fl." in entity_calls[0][1]

    rec1 = json.loads((output / "listina1.json").read_text(encoding="utf-8"))
    assert rec1["entities"]["document_date"]["normalized"] == "1615-02-25", "původní datum se nesmí přepsat"
    assert len(rec1["entities"]["relations"]) == 1
    assert rec1["entities"]["relations"][0]["predicate"] == "dluží 40 000 zl."
    assert len(rec1["usage"]) == 2
    assert (output / "listina1.md").exists()
    assert "dluží 40 000 zl." in (output / "listina1.md").read_text(encoding="utf-8")
    assert (output / "naklady.csv").exists()
    assert (output / "korpus.db").exists()

    # Ověření, že vztah je rovnou v korpus.db.
    graph = korpus.get_graph(output / "korpus.db", relations=["semanticky"])
    preds = {e["predicate"] for e in graph["edges"]}
    assert "dluží 40 000 zl." in preds
    assert "stávající vztah" in preds

    # 2. běh bez --znovu: obě listiny už relations mají -> 0 volání API.
    assert vztahy.main(["--vystup", str(output)]) == 0
    assert len(entity_calls) == 1

    # 3. běh s --znovu a --soubor: přepíše jen vybranou listinu2.
    assert vztahy.main(["--vystup", str(output), "--soubor", "listina2.jpg", "--znovu"]) == 0
    assert len(entity_calls) == 2
    rec2 = json.loads((output / "listina2.json").read_text(encoding="utf-8"))
    assert rec2["entities"]["relations"][0]["predicate"] == "dluží 40 000 zl."


def test_backfill_relations_jen_gemini_mode(monkeypatch, tmp_path):
    output = tmp_path / "hotovo"
    output.mkdir()
    _write_legacy_record(output, "listina_es.jpg", with_relations=False)

    monkeypatch.setattr(vztahy, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(modely, "create_clients", lambda **kw: ("fake_gemini_client", None))

    gemini_calls = []

    def fake_gemini_entities(client, analysis, model="", thinking_level="LOW"):
        gemini_calls.append((client, model))
        extracted = sample_entities(
            relations=[
                {
                    "subject": "Ditrichštejna, František z",
                    "subject_type": "person",
                    "predicate": "píše dopis",
                    "object": "Lambeye, Baron de",
                    "object_type": "person",
                    "quote": "Cardinal Dietrichstein al Baron de Lambeye",
                    "uncertain": False,
                }
            ]
        )
        return extracted, naklady.Usage(model or "gemini-3.8-flash", 500, 150)

    monkeypatch.setattr(modely, "extract_entities_with_gemini", fake_gemini_entities)

    assert vztahy.main(["--vystup", str(output), "--jen-gemini"]) == 0
    assert len(gemini_calls) == 1
    rec = json.loads((output / "listina_es.json").read_text(encoding="utf-8"))
    assert rec["entity_model"] == "gemini-3.8-flash"
    assert rec["entities"]["relations"][0]["predicate"] == "píše dopis"
