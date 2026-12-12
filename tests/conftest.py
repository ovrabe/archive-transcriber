"""Společné pomůcky pro testy."""
import sys
from pathlib import Path

import pytest
from PIL import Image

PROJECT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import prepis  # noqa: E402  (import až po úpravě cesty)


def snapshot(folder: Path) -> dict:
    return {path.name: path.stat().st_mtime for path in folder.iterdir()} if folder.exists() else {}


@pytest.fixture(autouse=True, scope="session")
def real_folders_stay_untouched():
    """Pojistka: žádný test nesmí změnit skutečné inbox/ a hotovo/ uživatele."""
    before = {name: snapshot(PROJECT_DIR / name) for name in ("inbox", "hotovo")}
    yield
    after = {name: snapshot(PROJECT_DIR / name) for name in ("inbox", "hotovo")}
    assert before == after, "Testy změnily skutečné složky inbox/ nebo hotovo/!"


@pytest.fixture
def folders(tmp_path):
    """Dočasné složky; pytest je po testu sám uklidí."""
    inbox, output = tmp_path / "inbox", tmp_path / "vystup"
    inbox.mkdir()
    return inbox, output


def make_image(path: Path, size=(800, 600)) -> Path:
    Image.new("RGB", size, (238, 228, 205)).save(path, quality=90)
    return path


def sample_analysis(**changes):
    """Vzorová odpověď Clauda s fotkou: nejistá místa, prázdné hodnoty a znak |."""
    import struktura
    data = {
        "corrected_transcription": "V. S. me mande auisar\nDe Vtrecq [?] a 25. de Febr.º 161[5]",
        "expanded_transcription": "V[uestra] S[eñoría] me mande auisar",
        "translation_cs": "Ať mi Vaše Milost dá vědět.",
        "disputed_readings": [{"line": "2", "gemini_reading": "Utrecq", "claude_reading": "Vtrecq [?]",
                               "reason": "počáteční V | U nejasné"}],
        "summary_cs": "Úřední dopis ve španělštině.",
        "language": "španělština",
        "script": "humanistická kurzíva",
        "document_type": "úřední dopis",
        "continuity": "celá listina",
        "visible_archival_data": {"archive_stamp": "", "call_number": "", "folio": "31"},
        "physical_features": {"document_form": "originál", "autograph_signature": "ano", "hands_count": 1,
                              "other_features": ""},
        "photo_quality": {"readability": "částečná", "issues": ["uříznutý text"],
                          "note": "pravý okraj s letopočtem"},
    }
    data.update(changes)
    return struktura.PageAnalysis.model_validate(data)


def sample_entities(**changes):
    """Vzorové údaje vytažené z textu: nejisté datum, chybějící místo, prázdné seznamy."""
    import struktura
    data = {
        "document_date": {"as_written": "25. de Febr.º 161[5]", "normalized": "1615-02-25",
                          "meaning": "datum vydání", "quote": "a 25. de Febr.º 161[5]", "uncertain": True},
        "place_of_issue": {"name_as_written": "", "name_modern": "", "role": "místo vydání", "quote": "",
                           "uncertain": False},
        "persons": [{"name_as_written": "Jacques de Zeelandre", "name_normalized": "Zeelandre, Jacques de",
                     "role": "pisatel", "title_or_function": "", "quote": "Jacques de Zeelandre",
                     "uncertain": False}],
        "places": [],
        "organizations": [],
        "dates_mentioned": [],
        "amounts": [{"as_written": "60 U fl.", "value": 60000, "currency": "zlaté", "meaning": "roční příjem",
                     "quote": "Delos 60 U fl.", "uncertain": False}],
        "topics": ["nevyplacená penze"],
    }
    data.update(changes)
    return struktura.TextEntities.model_validate(data)
