"""Testy úsporného režimu --jen-prepis (čistá transliterace bez překladu a entit) – bez API."""
import json
from types import SimpleNamespace

import davka
import export_docx
import korpus
import modely
import naklady
import porovnej
import struktura
import vztahy
from conftest import make_image, sample_entities
from test_davka import FakeBatchClient, _gemini_resp
from test_offline import run


def _sample_translit():
    return struktura.TransliterationAnalysis(
        corrected_transcription="V. S. me mande auisar",
        expanded_transcription="V[uestra] S[eñoría] me mande auisar",
        disputed_readings=[],
        language="španělština",
        script="humanistická kurzíva",
        photo_quality=struktura.PhotoQuality(readability="dobrá", issues=[], note=""),
    )


def test_review_with_claude_translit_only_uses_light_schema(tmp_path):
    photo = make_image(tmp_path / "listina.jpg")
    sent = []
    response = SimpleNamespace(
        stop_reason="end_turn",
        parsed_output=_sample_translit(),
        model="claude-opus-5-5",
        usage=SimpleNamespace(input_tokens=100, output_tokens=50),
    )
    messages = SimpleNamespace(parse=lambda **kwargs: sent.append(kwargs) or response)
    client = SimpleNamespace(beta=SimpleNamespace(messages=messages), messages=messages)

    analysis, usage = modely.review_with_claude(client, photo, "přepis", "es", "", translit_only=True)
    assert isinstance(analysis, struktura.PageAnalysis)
    assert sent[0]["output_format"] is struktura.TransliterationAnalysis
    assert analysis.document_type == "transliterace"
    assert analysis.translation_cs == ""
    assert usage.output_tokens == 50


def test_review_with_gemini_translit_only_uses_light_schema(tmp_path):
    photo = make_image(tmp_path / "listina.jpg")
    sent = []
    translit = _sample_translit()

    def generate_content(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(
            text=translit.model_dump_json(),
            parsed=translit,
            usage_metadata=SimpleNamespace(prompt_token_count=100, candidates_token_count=40, thoughts_token_count=10),
        )

    client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    analysis, usage = modely.review_with_gemini(client, photo, "přepis", "es", "", translit_only=True)
    assert isinstance(analysis, struktura.PageAnalysis)
    assert sent[0]["config"].response_schema is struktura.TransliterationAnalysis
    assert analysis.corrected_transcription == "V. S. me mande auisar"
    assert usage.output_tokens == 50


def test_jen_prepis_skips_entity_extraction_and_saves_clean_outputs(monkeypatch, fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")

    def fail_entities(*args, **kwargs):
        raise AssertionError("extrakce entit se v režimu --jen-prepis nesmí volat")

    monkeypatch.setattr(modely, "extract_entities", fail_entities)
    monkeypatch.setattr(modely, "review_with_claude",
                        lambda client, path, trans, lang, ctx, model="", translit_only=False: (
                            _sample_translit().to_page_analysis(), naklady.Usage("claude-opus-5-5", 3000, 400)))

    assert run(folders, "--jen-prepis") == 0
    record = json.loads((output / "listina.json").read_text(encoding="utf-8"))
    assert record["entity_model"] == "—"
    assert [u["model"] for u in record["usage"]] == ["gemini-3.8-flash", "claude-opus-5-5"]
    assert record["entities"]["persons"] == []
    assert record["entities"]["relations"] == []
    assert record["prompt_version"] == modely.prompt_version(translit_only=True)

    md = (output / "listina.md").read_text(encoding="utf-8")
    assert "přeskočeno v režimu --jen-prepis" in md
    assert (output / "index.csv").exists()
    assert (output / "prohlizec.html").exists()

    # Korpus i Word export nad záznamem z --jen-prepis musí projít bez chyby.
    stats = korpus.build_corpus(output)
    assert stats["documents"] == 1
    doc = export_docx.render_docx([record])
    assert len(doc.paragraphs) > 0


def test_jen_prepis_combines_with_jen_gemini_and_usporny(monkeypatch, fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    seen = []

    def fake_gemini_review(client, path, trans, lang, ctx, model="", thinking_level="", translit_only=False):
        seen.append((model, thinking_level, translit_only))
        return _sample_translit().to_page_analysis(), naklady.Usage(model, 2000, 500)

    monkeypatch.setattr(modely, "review_with_gemini", fake_gemini_review)
    monkeypatch.setattr(modely, "extract_entities_with_gemini",
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("entity se nesmí volat")))

    assert run(folders, "--jen-prepis", "--jen-gemini", "--usporny") == 0
    assert seen == [("gemini-4-hydrogen", "LOW", True)]
    record = json.loads((output / "listina.json").read_text(encoding="utf-8"))
    assert [u["model"] for u in record["usage"]] == ["gemini-4-hydrogen", "gemini-4-hydrogen"]


def test_davka_jen_prepis_finishes_after_review_without_entities(monkeypatch, folders):
    inbox, output = folders
    make_image(inbox / "strana1.jpg")
    translit = _sample_translit()

    fake_gemini = FakeBatchClient({
        "transcribe": [{"key": "strana1.jpg", "response": _gemini_resp("SUROVÝ")}],
        "review": [{"key": "strana1.jpg", "response": _gemini_resp(translit.model_dump_json())}],
    })
    monkeypatch.setattr(davka, "load_dotenv", lambda *a, **kw: None)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(modely, "create_clients", lambda need_gemini=True, need_claude=True: (fake_gemini, None))

    assert davka.main(["odeslat", "--jazyk", "es", "--jen-gemini", "--jen-prepis",
                       "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert len(fake_gemini.created_jobs) == 1

    # Po fázi review se rovnou zapíší výstupy a 3. dávka (entities) se vůbec nevytvoří.
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert len(fake_gemini.created_jobs) == 2
    assert davka.main(["pokracovat", "--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert len(fake_gemini.created_jobs) == 2

    assert not (output / "_davka.json").exists()
    record = json.loads((output / "strana1.json").read_text(encoding="utf-8"))
    assert record["entity_model"] == "—"
    assert [len(u) for u in [record["usage"]]] == [2]
    assert record["analysis"]["document_type"] == "transliterace"


def test_vztahy_backfills_full_entities_for_jen_prepis_record(monkeypatch, fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    monkeypatch.setattr(modely, "review_with_claude",
                        lambda client, path, trans, lang, ctx, model="", translit_only=False: (
                            _sample_translit().to_page_analysis(), naklady.Usage("claude-opus-5-5", 3000, 400)))
    assert run(folders, "--jen-prepis") == 0

    expected_entities = sample_entities()
    monkeypatch.setattr(modely, "extract_entities",
                        lambda client, analysis, model="": (expected_entities, naklady.Usage("claude-haiku-4-5", 800, 200)))

    assert vztahy.main(["--vystup", str(output), "--inbox", str(inbox)]) == 0
    record = json.loads((output / "listina.json").read_text(encoding="utf-8"))
    assert record["entity_model"] == "claude-haiku-4-5"
    assert len(record["entities"]["persons"]) == 1
    assert record["entities"]["document_date"]["normalized"] == "1615-02-25"
    index_csv = (output / "index.csv").read_text(encoding="utf-8-sig")
    assert "Zeelandre" in index_csv


def test_porovnej_jen_prepis_variants_and_flag(tmp_path):
    inbox = tmp_path / "inbox"
    gt_dir = tmp_path / "gt"
    out_dir = tmp_path / "bench"
    inbox.mkdir()
    gt_dir.mkdir()
    make_image(inbox / "listina.jpg")
    (gt_dir / "listina.txt").write_text("řádek 1\n", encoding="utf-8")

    argv = porovnej._build_prepis_argv(
        variant="hybrid-usporny",
        jazyk="de",
        kontext="",
        soubor="",
        inbox_dir=inbox,
        variant_output_dir=out_dir / "hybrid-usporny",
        znovu=False,
        jen_prepis=True,
    )
    assert "--jen-prepis" in argv
    assert "--usporny" in argv

    assert porovnej.main([
        "--jazyk", "de",
        "--inbox", str(inbox),
        "--ground-truth", str(gt_dir),
        "--vystup", str(out_dir),
        "--varianty", "google-usporny-prepis", "hybrid-usporny-prepis",
        "--dry-run",
    ]) == 0
