"""Offline testy pro porovnej.py – vše běží v tmp_path bez skutečných API."""
import csv
import json

import modely
import naklady
import porovnej
from conftest import make_image, sample_analysis, sample_entities


def test_porovnej_dry_run_does_not_call_api(tmp_path, capsys, monkeypatch):
    inbox = tmp_path / "inbox"
    gt = tmp_path / "ground_truth"
    out_root = tmp_path / "benchmark"
    inbox.mkdir()
    gt.mkdir()
    make_image(inbox / "a.jpg")
    make_image(inbox / "b.jpg")
    (gt / "a.txt").write_text("Text A", encoding="utf-8")

    def fail_if_called(*args, **kwargs):
        raise AssertionError("Dry-run nesmí volat Gemini ani Claude API!")

    monkeypatch.setattr(modely, "create_clients", fail_if_called)

    rc = porovnej.main([
        "--jazyk", "de",
        "--inbox", str(inbox),
        "--ground-truth", str(gt),
        "--vystup", str(out_root),
        "--dry-run",
    ])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Plán benchmarku (2 snímků" in out
    assert "1 má referenci" in out
    assert "google-usporny" in out
    assert "hybrid-usporny" in out
    assert "hybrid-plny" in out
    assert not out_root.exists()


def test_porovnej_runs_variants_and_compares_against_ground_truth(tmp_path, capsys, monkeypatch):
    inbox = tmp_path / "inbox"
    gt = tmp_path / "ground_truth"
    out_root = tmp_path / "benchmark"
    inbox.mkdir()
    gt.mkdir()
    make_image(inbox / "listina.jpg")
    (gt / "listina.txt").write_text("Demnach wir\nunsern getrewen", encoding="utf-8")

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(modely, "create_clients", lambda **kwargs: (object(), object()))

    def fake_gemini_transcribe(client, image_path, language, context, model="", thinking_level=""):
        return "Demnach wir\nunsern getreuen", naklady.Usage(model or "gemini-4-carbon", 1000, 500)

    def fake_gemini_review(client, image_path, transcription, language, context, model="", thinking_level=""):
        return (
            sample_analysis(corrected_transcription="Demnach wir\nunsern getreuen"),
            naklady.Usage(model or "gemini-4-hydrogen", 1000, 500),
        )

    def fake_gemini_entities(client, analysis, model="", thinking_level="LOW"):
        return sample_entities(), naklady.Usage(model or "gemini-3.8-flash", 400, 200)

    def fake_claude_review(client, image_path, transcription, language, context, model=""):
        return (
            sample_analysis(corrected_transcription="Demnach wir\nunsern getrewen"),
            naklady.Usage(model or "claude-opus-5-5", 1000, 500),
        )

    def fake_claude_entities(client, analysis, model=""):
        return sample_entities(), naklady.Usage("claude-haiku-5-5", 400, 200)

    monkeypatch.setattr(modely, "transcribe_with_gemini", fake_gemini_transcribe)
    monkeypatch.setattr(modely, "review_with_gemini", fake_gemini_review)
    monkeypatch.setattr(modely, "extract_entities_with_gemini", fake_gemini_entities)
    monkeypatch.setattr(modely, "review_with_claude", fake_claude_review)
    monkeypatch.setattr(modely, "extract_entities", fake_claude_entities)

    csv_path = tmp_path / "srovnani.csv"
    json_path = tmp_path / "srovnani.json"
    rc = porovnej.main([
        "--jazyk", "de",
        "--kontext", "Vídeň, 1648",
        "--inbox", str(inbox),
        "--ground-truth", str(gt),
        "--vystup", str(out_root),
        "--varianty", "google-usporny", "hybrid-plny",
        "--csv", str(csv_path),
        "--json", str(json_path),
    ])
    assert rc == 0

    out = capsys.readouterr().out
    assert "=== Srovnání variant proti ground_truth ===" in out
    assert "google-usporny" in out
    assert "hybrid-plny" in out
    assert "Nejnižší norm. CER: hybrid-plny" in out

    assert (out_root / "google-usporny" / "listina.json").exists()
    assert (out_root / "hybrid-plny" / "listina.json").exists()

    with csv_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["varianta"] for row in rows] == ["google-usporny", "hybrid-plny"]
    assert float(rows[1]["opr_cer"]) == 0.0

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert len(payload["runs"]) == 2


def test_porovnej_error_on_missing_dirs(tmp_path):
    gt = tmp_path / "gt"
    gt.mkdir()
    assert porovnej.main(["--jazyk", "de", "--inbox", str(tmp_path / "neni"), "--ground-truth", str(gt)]) == 1

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    assert porovnej.main(["--jazyk", "de", "--inbox", str(inbox), "--ground-truth", str(tmp_path / "neni_gt")]) == 1
