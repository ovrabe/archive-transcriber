"""Testy měření spotřeby a ceny – bez API."""
import csv

import pytest

import modely
import naklady
import prepis
from conftest import make_image
from test_offline import run


def test_cost_from_price_list():
    # Opus: 5000 × 4 USD + 3000 × 20 USD za milion = 0.02 + 0.06
    assert naklady.Usage("claude-opus-5-5", 5000, 3000).cost_usd == pytest.approx(0.08)
    # Gemini 4 Carbon: 5000 × 4 USD + 3000 × 20 USD za milion = 0.02 + 0.06
    assert naklady.Usage("gemini-4-carbon", 5000, 3000).cost_usd == pytest.approx(0.08)


def test_default_models_have_known_prices(monkeypatch):
    for var in ("GEMINI_MODEL", "CLAUDE_MODEL", "ENTITY_MODEL"):
        monkeypatch.delenv(var, raising=False)
    for model in (modely.gemini_model(), modely.claude_model(), modely.entity_model()):
        assert model in naklady.PRICES_PER_MILLION
        assert naklady.Usage(model, 1000, 1000).cost_usd is not None


def test_unknown_model_has_no_price():
    assert naklady.Usage("neznamy-model", 1000, 1000).cost_usd is None
    assert naklady.Usage("claude-opus-99", 1000, 1000).cost_usd is None
    assert naklady.page_cost([naklady.Usage("neznamy-model", 1, 1)]) is None


def test_snapshot_model_name_matches_prefix_price():
    assert naklady.Usage("claude-opus-5-5-20260701", 5000, 3000).cost_usd == pytest.approx(0.08)


def test_csv_formula_injection_is_neutralized(tmp_path):
    assert naklady.safe_csv_cell("=SUM(A1)") == "'=SUM(A1)"
    assert naklady.safe_csv_cell("- sobre Viena") == "'- sobre Viena"
    assert naklady.safe_csv_cell("listina.jpg") == "listina.jpg"
    log = tmp_path / "naklady.csv"
    naklady.append_to_log(log, "=evil.jpg", [naklady.Usage("gemini-3.8-flash", 100, 200)])
    rows = list(csv.reader(log.open(encoding="utf-8")))
    assert rows[1][1] == "'=evil.jpg"


def test_log_has_header_once_and_row_per_model(tmp_path):
    log = tmp_path / "naklady.csv"
    usages = [naklady.Usage("gemini-3.8-flash", 1000, 2000), naklady.Usage("claude-opus-5-5", 5000, 3000)]
    naklady.append_to_log(log, "a.jpg", usages)
    naklady.append_to_log(log, "b.jpg", usages)
    rows = list(csv.reader(log.open(encoding="utf-8")))
    assert rows[0] == naklady.CSV_HEADER
    assert len(rows) == 1 + 4


def test_summary_extrapolates_to_1000_pages():
    page = [naklady.Usage("claude-opus-5-5", 5000, 3000)]  # 0.08 USD
    text = naklady.summary([page, page])
    assert "Zpracováno stran: 2" in text
    assert "Odhad pro 1000 stran: 80 USD" in text


def test_summary_warns_about_missing_price():
    text = naklady.summary([[naklady.Usage("neznamy-model", 1, 1)]])
    assert "chybí cena" in text


def test_run_writes_usage_to_result_and_log(fake_api, folders, capsys):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    run(folders)
    assert "**Spotřeba:**" in (output / "listina.md").read_text(encoding="utf-8")
    assert (output / "naklady.csv").exists()
    assert "Odhad pro 1000 stran" in capsys.readouterr().out
