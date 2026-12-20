"""Offline testy pro vyhodnot.py – vše běží výhradně v tmp_path."""
import csv
import json
import unicodedata

import pytest

import export_md
import vyhodnot
from conftest import sample_analysis, sample_entities


def _ref_dp_distance(a, b) -> int:
    """Jednoduchá referenční DP implementace Levenshteinovy vzdálenosti pro ověření Myerse."""
    m, n = len(a), len(b)
    dp = list(range(n + 1))
    for i in range(1, m + 1):
        prev = dp[0]
        dp[0] = i
        for j in range(1, n + 1):
            cur = dp[j]
            if a[i - 1] == b[j - 1]:
                dp[j] = prev
            else:
                dp[j] = 1 + min(prev, dp[j], dp[j - 1])
            prev = cur
    return dp[n]


def _write_json_record(
    folder,
    image: str,
    corrected: str,
    raw: str = "",
    gemini_model: str = "gemini-4-carbon",
    claude_model: str = "claude-opus-5-5",
    language_hint: str = "es",
):
    analysis = sample_analysis(corrected_transcription=corrected).model_dump()
    entities = sample_entities().model_dump()
    record = {
        "image": image,
        "processed": "2026-12-17",
        "gemini_model": gemini_model,
        "claude_model": claude_model,
        "entity_model": "claude-haiku-5-5",
        "prompt_version": "testver123",
        "language_hint": language_hint,
        "context": "",
        "gemini_transcription": raw,
        "usage": [],
        "analysis": analysis,
        "entities": entities,
    }
    stem = image.rsplit(".", 1)[0]
    (folder / f"{stem}.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    return record


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("", ""),
        ("", "abc"),
        ("abc", ""),
        ("identický", "identický"),
        ("Hernandez", "Hernández"),
        ("Straße", "Strasse"),
        ("V. S. me mande auisar", "V. S. me mande avisar"),
        ("Demnach wir vnsern getrewen", "Demnach wir unsern getreuen"),
        ("a" * 130 + "xyz", "a" * 128 + "wxy" + "z"),
    ],
)
def test_edit_distance_matches_reference_dp(a, b):
    assert vyhodnot.edit_distance(a, b) == _ref_dp_distance(a, b)
    assert vyhodnot.edit_distance(a.split(), b.split()) == _ref_dp_distance(a.split(), b.split())


def test_normalization_diplomatic_and_transliteration():
    nfd = unicodedata.normalize("NFD", "Señor Hernández\r\n")
    dip = vyhodnot.normalize_diplomatic(f"\n  \n{nfd}Straßburg   \r\n\n")
    assert dip == "Señor Hernández\nStraßburg"

    # Normalizace řádku odstraní [?], interpunkci, sjednotí mezery a zachová ß.
    assert vyhodnot.normalize_line("  V. S. me mande   Hernandez[?],  1615! ") == "v s me mande hernandez 1615"
    assert vyhodnot.normalize_line("Groß-Wien, Nr. 3.") == "großwien nr 3"

    # Celotextová transliterace spojí řádky jednou mezerou.
    assert vyhodnot.normalize_transliteration("První řádek,\ndruhý   řádek[?].") == "první řádek druhý řádek"


def test_evaluate_exact_and_formatting_only_diffs():
    ref = "V. S. me mande auisar\nDe Vtrecq a 25. de Febr. 1615."
    exact = vyhodnot.evaluate_text(ref, ref)
    assert exact.cer == 0.0
    assert exact.wer == 0.0
    assert exact.norm_cer == 0.0
    assert exact.norm_wer == 0.0
    assert exact.line_accuracy == 1.0
    assert exact.norm_line_accuracy == 1.0
    assert [d.status for d in exact.line_diffs] == ["ok", "ok"]

    formatting_diff = "v. s. me  mande auisar,\nde vtrecq[?] a 25 de febr 1615"
    metrics = vyhodnot.evaluate_text(ref, formatting_diff)
    assert metrics.cer > 0.0
    assert metrics.wer > 0.0
    assert metrics.line_accuracy == 0.0
    assert metrics.norm_cer == 0.0
    assert metrics.norm_wer == 0.0
    assert metrics.norm_line_accuracy == 1.0
    assert [d.status for d in metrics.line_diffs] == ["norm_ok", "norm_ok"]


def test_line_alignment_handles_missing_and_extra_lines():
    ref = "Řádek jedna\nŘádek dva chybí\nŘádek tři s drobnou chybou\nŘádek čtyři"
    hyp = "Řádek jedna\nŘádek tři s drobným omylem\nŘádek čtyři\nMarginálie navíc"
    metrics = vyhodnot.evaluate_text(ref, hyp)

    statuses = [d.status for d in metrics.line_diffs]
    assert statuses == ["ok", "missing", "diff", "ok", "extra"]
    assert metrics.ref_lines == 4
    assert metrics.hyp_lines == 4
    assert metrics.aligned_lines == 5
    assert metrics.exact_lines == 2
    assert metrics.missing_lines == 1
    assert metrics.extra_lines == 1
    assert metrics.line_diffs[1].ref_text == "Řádek dva chybí"
    assert metrics.line_diffs[2].ref_text == "Řádek tři s drobnou chybou"
    assert metrics.line_diffs[2].hyp_text == "Řádek tři s drobným omylem"
    assert metrics.line_diffs[4].hyp_text == "Marginálie navíc"


def test_ground_truth_loading_txt_and_md(tmp_path):
    gt_dir = tmp_path / "gt"
    gt_dir.mkdir()

    # UTF-8 BOM v .txt
    (gt_dir / "prvni.txt").write_text("\ufeffŘádek 1\nŘádek 2", encoding="utf-8")
    assert vyhodnot.load_ground_truth_text(gt_dir / "prvni.txt") == "Řádek 1\nŘádek 2"

    # Formát z export_md.render
    record = {
        "image": "druhy.jpg",
        "processed": "2026-12-17",
        "gemini_model": "g",
        "claude_model": "c",
        "entity_model": "h",
        "prompt_version": "p",
        "gemini_transcription": "Alfa\nBeta",
        "usage": [],
        "analysis": sample_analysis(corrected_transcription="Alfa\nBeta").model_dump(),
        "entities": sample_entities().model_dump(),
    }
    (gt_dir / "druhy.md").write_text(export_md.render(record), encoding="utf-8")
    assert vyhodnot.load_ground_truth_text(gt_dir / "druhy.md") == "Alfa\nBeta"

    # Oplocený .md bez nadpisu
    (gt_dir / "treti.md").write_text("```\nGama\nDelta\n```\n", encoding="utf-8")
    assert vyhodnot.load_ground_truth_text(gt_dir / "treti.md") == "Gama\nDelta"

    # Kolize .txt a .md preferuje .txt a přidá varování
    (gt_dir / "prvni.md").write_text("Starší md", encoding="utf-8")
    files, warnings = vyhodnot.find_ground_truth_files(gt_dir)
    assert files["prvni"] == gt_dir / "prvni.txt"
    assert len(warnings) == 1
    assert "prvni.txt" in warnings[0]


def test_cli_compares_corrected_and_raw_with_corpus_summary(tmp_path, capsys):
    output = tmp_path / "hotovo"
    gt = tmp_path / "ground_truth"
    output.mkdir()
    gt.mkdir()

    # Cizí a poškozený JSON ve výstupu se musí bezpečně přeskočit.
    (output / "_stav.json").write_text('{"neco": 1}', encoding="utf-8")
    (output / "rozbity.json").write_text("{rozbity", encoding="utf-8")

    # Dvě vyhodnotitelné listiny + jedna bez reference + jedna reference bez výstupu.
    (gt / "=listina1.txt").write_text("Demnach wir\nunsern getrewen", encoding="utf-8")
    _write_json_record(
        output,
        "=listina1.jpg",
        corrected="Demnach wir\nunsern getrewen",
        raw="Demnach wir\nunsern getreuen[?]",
        language_hint="de",
    )

    (gt / "listina2.txt").write_text("V. S. me mande auisar\nDe Vtrecq", encoding="utf-8")
    _write_json_record(
        output,
        "listina2.jpg",
        corrected="V. S. me mande avisar\nDe Vtrecq",
        raw="V. S. me manda avisar\nDe Utrecq",
        language_hint="es",
    )

    _write_json_record(output, "bez_reference.jpg", corrected="Nějaký text", raw="Nějaký text")
    (gt / "bez_vystupu.txt").write_text("Chybějící výstup", encoding="utf-8")

    csv_path = tmp_path / "vysledky.csv"
    json_path = tmp_path / "vysledky.json"

    rc = vyhodnot.main([
        "--vystup", str(output),
        "--ground-truth", str(gt),
        "--rozpis", "oba",
        "--csv", str(csv_path),
        "--json", str(json_path),
    ])
    assert rc == 0

    stdout = capsys.readouterr().out
    assert "Souhrn korpusu (2 listin" in stdout
    assert "Opravený přepis:" in stdout
    assert "Surový přepis:" in stdout
    assert "Posun druhým krokem" in stdout
    assert "Reference bez výstupu (1): bez_vystupu" in stdout
    assert "Výstupy bez reference v ground_truth: 1" in stdout
    assert "[Opravený přepis]" in stdout
    assert "[Surový přepis (Gemini)]" in stdout
    assert "avisar" in stdout

    # Kontrola CSV (UTF-8 BOM + ochrana proti vzorcům).
    raw_csv_bytes = csv_path.read_bytes()
    assert raw_csv_bytes.startswith(b"\xef\xbb\xbf")
    with csv_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2
    assert rows[0]["soubor"] == "'=listina1.jpg"
    assert float(rows[0]["opr_cer"]) == 0.0
    assert float(rows[0]["sur_cer"]) > 0.0
    assert float(rows[0]["delta_cer"]) < 0.0

    # Kontrola JSON výstupu.
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["summary"]["corrected"]["documents"] == 2
    assert payload["summary"]["raw"]["documents"] == 2
    assert payload["summary"]["corrected"]["cer"] < payload["summary"]["raw"]["cer"]
    assert len(payload["documents"]) == 2

    # Kontrola --bez-formatovacich a --soubor.
    rc_single = vyhodnot.main([
        "--vystup", str(output),
        "--ground-truth", str(gt),
        "--soubor", "listina2.jpg",
        "--bez-formatovacich",
    ])
    assert rc_single == 0
    single_out = capsys.readouterr().out
    assert "listina2.jpg" in single_out
    assert "=listina1.jpg" not in single_out


def test_cli_md_fallback_when_json_missing(tmp_path, capsys):
    output = tmp_path / "hotovo"
    gt = tmp_path / "ground_truth"
    output.mkdir()
    gt.mkdir()

    (gt / "stary.txt").write_text("První řádek\nDruhý řádek", encoding="utf-8")
    record = {
        "image": "stary.jpg",
        "processed": "2026-12-10",
        "gemini_model": "gemini-4-carbon",
        "claude_model": "claude-opus-5-5",
        "entity_model": "claude-haiku-5-5",
        "prompt_version": "old",
        "gemini_transcription": "První řádek\nDruhý řádek",
        "usage": [],
        "analysis": sample_analysis(corrected_transcription="První řádek\nDruhý řádek").model_dump(),
        "entities": sample_entities().model_dump(),
    }
    md_text = export_md.render(record).replace(
        "## Surový přepis (Gemini)\n\n```\n",
        "## Surový přepis (Gemini)\n\n```\n> poznámka modelu\n",
    )
    (output / "stary.md").write_text(md_text, encoding="utf-8")

    assert vyhodnot.main(["--vystup", str(output), "--ground-truth", str(gt)]) == 0
    out = capsys.readouterr().out
    assert "stary" in out
    assert "✓ bez odchylek" in out


def test_cli_edge_cases_and_errors(tmp_path, capsys):
    output = tmp_path / "hotovo"
    gt = tmp_path / "ground_truth"
    output.mkdir()
    gt.mkdir()

    # Prázdný ground_truth vrátí 0 a srozumitelnou nápovědu.
    assert vyhodnot.main(["--vystup", str(output), "--ground-truth", str(gt)]) == 0
    assert "zatím nejsou žádné referenční přepisy" in capsys.readouterr().out

    # Chybějící složky a neexistující --soubor vrátí 1.
    assert vyhodnot.main(["--vystup", str(tmp_path / "neni"), "--ground-truth", str(gt)]) == 1
    assert vyhodnot.main(["--vystup", str(output), "--ground-truth", str(tmp_path / "neni_gt")]) == 1
    assert vyhodnot.main(["--vystup", str(output), "--ground-truth", str(gt), "--soubor", "neexistuje"]) == 1
    assert vyhodnot.main(["--vystup", str(output), "--ground-truth", str(gt), "--max-odchylek", "-1"]) == 1


def test_cli_compare_multiple_runs_with_costs(tmp_path, capsys):
    gt = tmp_path / "ground_truth"
    gt.mkdir()
    (gt / "listina.txt").write_text("Demnach wir\nunsern getrewen", encoding="utf-8")

    run_a = tmp_path / "google_usporny"
    run_b = tmp_path / "hybrid_plny"
    run_a.mkdir()
    run_b.mkdir()

    _write_json_record(
        run_a,
        "listina.jpg",
        corrected="Demnach wir\nunsern getreuen",
        raw="Demnach wir\nunsern getreuen[?]",
        gemini_model="gemini-4-hydrogen",
        claude_model="gemini-4-hydrogen",
        language_hint="de",
    )
    (run_a / "naklady.csv").write_text(
        "datum,soubor,model,vstupni_tokeny,vystupni_tokeny,cena_usd\n"
        "2026-12-17,listina.jpg,gemini-4-hydrogen,1000,500,0.015000\n"
        "2026-12-17,listina.jpg,gemini-3.8-flash,500,200,0.005000\n",
        encoding="utf-8",
    )

    _write_json_record(
        run_b,
        "listina.jpg",
        corrected="Demnach wir\nunsern getrewen",
        raw="Demnach wir\nunsern getreuen",
        gemini_model="gemini-4-carbon",
        claude_model="claude-opus-5-5",
        language_hint="de",
    )
    (run_b / "naklady.csv").write_text(
        "datum,soubor,model,vstupni_tokeny,vystupni_tokeny,cena_usd\n"
        "2026-12-17,listina.jpg,gemini-4-carbon,1000,500,0.040000\n"
        "2026-12-17,listina.jpg,claude-opus-5-5,1000,500,0.050000\n",
        encoding="utf-8",
    )

    csv_path = tmp_path / "srovnani.csv"
    json_path = tmp_path / "srovnani.json"

    rc = vyhodnot.main([
        "--ground-truth", str(gt),
        "--porovnej", f"google={run_a}", f"hybrid={run_b}",
        "--csv", str(csv_path),
        "--json", str(json_path),
    ])
    assert rc == 0

    out = capsys.readouterr().out
    assert "google" in out
    assert "hybrid" in out
    assert "0.0200 USD" in out
    assert "0.0900 USD" in out
    assert "Nejnižší norm. CER: hybrid" in out

    with csv_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["varianta"] for row in rows] == ["google", "hybrid"]
    assert float(rows[0]["cena_prumer_strana_usd"]) == pytest.approx(0.02)
    assert float(rows[1]["opr_cer"]) == 0.0

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert len(payload["runs"]) == 2
    assert payload["runs"][1]["avg_cost_usd"] == pytest.approx(0.09)

    assert vyhodnot.main([
        "--ground-truth", str(gt),
        "--porovnej", f"chybi={tmp_path / 'neexistuje'}",
    ]) == 1


def test_compare_runs_ranks_only_over_common_documents_and_lists_missing(tmp_path):
    gt = tmp_path / "ground_truth"
    gt.mkdir()
    (gt / "lehka.txt").write_text("Demnach wir unsern getrewen", encoding="utf-8")
    (gt / "tezka.txt").write_text("V. S. me mande auisar luego desde Bruselas", encoding="utf-8")

    # Varianta 'nekompletni' má jen lehkou listinu (s drobnou chybou), těžkou listinu vůbec nezpracovala.
    incomplete = tmp_path / "nekompletni"
    incomplete.mkdir()
    _write_json_record(incomplete, "lehka.jpg", corrected="Demnach wir unsern getreuen")

    # Varianta 'kompletni' má lehkou listinu bez chyby (0 % CER), ale na těžké má chyby -> celkové CER je vyšší,
    # ovšem na společné množině {'lehka'} je prokazatelně lepší než 'nekompletni'.
    complete = tmp_path / "kompletni"
    complete.mkdir()
    _write_json_record(complete, "lehka.jpg", corrected="Demnach wir unsern getrewen")
    _write_json_record(complete, "tezka.jpg", corrected="X. X. xx xxxxx xxxxxx xxxxx xxxxx Bruselas")

    runs, warnings = vyhodnot.compare_runs(
        [("nekompletni", incomplete), ("kompletni", complete)],
        gt,
    )
    report = vyhodnot.format_comparison_report(runs, warnings)
    assert "Chybějící výstupy – nekompletni (1): tezka" in report
    assert "společnými listinami (1)" in report
    assert "Nejnižší norm. CER (společné listiny): kompletni" in report

    # Disjunktní pokrytí (žádná společná listina) nesmí vypsat falešného vítěze.
    only_hard = tmp_path / "jen_tezka"
    only_hard.mkdir()
    _write_json_record(only_hard, "tezka.jpg", corrected="V. S. me mande auisar luego desde Bruselas")
    disjoint_runs, _ = vyhodnot.compare_runs(
        [("jen_lehka", incomplete), ("jen_tezka", only_hard)],
        gt,
    )
    disjoint_report = vyhodnot.format_comparison_report(disjoint_runs)
    assert "Chybějící výstupy – jen_lehka (1): tezka" in disjoint_report
    assert "Chybějící výstupy – jen_tezka (1): lehka" in disjoint_report
    assert "Nejnižší norm. CER" not in disjoint_report
    assert "Pořadí variant nelze určit" in disjoint_report
