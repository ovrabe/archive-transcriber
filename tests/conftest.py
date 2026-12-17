"""Společné pomůcky pro testy."""
import sys
from pathlib import Path

import pytest
from PIL import Image

PROJECT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import modely  # noqa: E402  (importy až po úpravě cesty)
import naklady  # noqa: E402
import prepis  # noqa: E402


def snapshot(folder: Path) -> dict:
    return {path.name: path.stat().st_mtime for path in folder.iterdir()} if folder.exists() else {}


@pytest.fixture(autouse=True, scope="session")
def real_folders_stay_untouched():
    """Pojistka: žádný test nesmí změnit skutečné inbox/, hotovo/ a ground_truth/ uživatele."""
    before = {name: snapshot(PROJECT_DIR / name) for name in ("inbox", "hotovo", "ground_truth")}
    yield
    after = {name: snapshot(PROJECT_DIR / name) for name in ("inbox", "hotovo", "ground_truth")}
    assert before == after, "Testy změnily skutečné složky inbox/, hotovo/ nebo ground_truth/!"


@pytest.fixture(autouse=True)
def isolate_cloud_env(monkeypatch):
    """Zajistí, aby cloudové proměnné ze skutečného .env neovlivnily offline testy."""
    monkeypatch.setenv("AUTH_MODE", "none")
    monkeypatch.setenv("GCS_BUCKET", "")
    monkeypatch.setenv("ASK_DAILY_LIMIT", "0")
    monkeypatch.setenv("GCS_SYNC_IMAGES", "lazy")
    for key in (
        "FIREBASE_PROJECT_ID",
        "FIREBASE_API_KEY",
        "FIREBASE_AUTH_DOMAIN",
        "FIREBASE_APP_ID",
        "ALLOWED_EMAILS",
        "SESSION_SECRET",
        "SESSION_TTL_SECONDS",
        "SESSION_COOKIE_SECURE",
    ):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def folders(tmp_path):
    """Dočasné složky; pytest je po testu sám uklidí."""
    inbox, output = tmp_path / "inbox", tmp_path / "vystup"
    inbox.mkdir()
    return inbox, output


def make_image(path: Path, size=(800, 600)) -> Path:
    fmt = "HEIF" if path.suffix.lower() in (".heic", ".heif") else None
    Image.new("RGB", size, (238, 228, 205)).save(path, format=fmt, quality=90)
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
        "relations": [],
    }
    data.update(changes)
    return struktura.TextEntities.model_validate(data)


@pytest.fixture
def fake_api(monkeypatch):
    """Nahradí obě API falešnými funkcemi a zaznamená, které fotky dostaly."""
    calls = []

    def fake_gemini(client, image_path, language, context, model="", thinking_level=""):
        calls.append(image_path.name)
        if "vadna" in image_path.name:
            raise RuntimeError("simulovaná chyba API")
        if "limit" in image_path.name:
            raise modely.QuotaExhausted("Vyčerpaný limit Gemini. Zkuste to znovu za 15 h 37 min.")
        return "SUROVÝ PŘEPIS", naklady.Usage(model or "gemini-3.8-flash", 1000, 2000)

    def fake_claude(client, image_path, transcription, language, context, model="", translit_only=False):
        return sample_analysis(), naklady.Usage(model or "claude-opus-5-5", 5000, 3000)

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(modely, "transcribe_with_gemini", fake_gemini)
    monkeypatch.setattr(modely, "review_with_claude", fake_claude)
    monkeypatch.setattr(modely, "extract_entities",
                        lambda client, analysis: (sample_entities(), naklady.Usage("claude-haiku-5-5", 800, 400)))
    # Falešné klienty si zapamatují, s jakým nastavením je skript vytvořil.
    monkeypatch.setattr(modely.genai, "Client", lambda **kwargs: calls.append(("gemini_client", kwargs)))
    monkeypatch.setattr(modely.anthropic, "Anthropic", lambda **kwargs: calls.append(("claude_client", kwargs)))
    return calls
