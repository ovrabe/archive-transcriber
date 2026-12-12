"""Živé testy se skutečnými API na umělých stránkách.

Stojí jednotky centů, potřebují klíče v .env. Spuštění: pytest -m live
Ověřují, že pipeline funguje celá – ne kvalitu čtení skutečného rukopisu
(vysázený text je mnohem snazší než ruka ze 17. století).
"""
import json

import pytest
from PIL import Image, ImageDraw, ImageFont

import modely
import prepis

pytestmark = pytest.mark.live

SECTIONS = ["## Regest", "## Opravený doslovný přepis", "## Rozepsaná verze", "## Překlad do češtiny",
            "## Sporná místa", "## Osoby", "## Místa", "## Zmíněná data", "## Surový přepis (Gemini)"]

SPANISH = ["En la ciudad de Sevilla a doze dias del mes",
           "de março de mill y seiscientos y quarenta",
           "y tres años ante mi el escriuano publico",
           "parecio Juan de Mendoza vz.o desta ciu.d"]

LATIN = ["In nomine Domini Amen. Anno a nativitate",
         "eiusdem millesimo sexcentesimo quadragesimo",
         "tertio, die vero duodecima mensis Martii,",
         "coram me notario publico comparuit Ioannes"]


def write_page(path, lines, upside_down=False):
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Apple Chancery.ttf", 46)
    except OSError:
        font = ImageFont.load_default(size=46)
    image = Image.new("RGB", (1400, 500), (238, 228, 205))
    draw = ImageDraw.Draw(image)
    for index, line in enumerate(lines):
        draw.text((60, 60 + index * 95), line, font=font, fill=(60, 45, 30))
    if upside_down:
        image = image.rotate(180)
    image.save(path, quality=90)


def process(folders, name, lines, language, upside_down=False):
    inbox, output = folders
    write_page(inbox / f"{name}.jpg", lines, upside_down)
    exit_code = prepis.main(["--jazyk", language, "--inbox", str(inbox), "--vystup", str(output)])
    assert exit_code == 0, "zpracování selhalo – podrobnosti ve výpisu testu"
    result = (output / f"{name}.md").read_text(encoding="utf-8")
    for section in SECTIONS:
        assert section in result, f"ve výsledku chybí sekce {section}"
    record = json.loads((output / f"{name}.json").read_text(encoding="utf-8"))
    return {**record["analysis"], **record["entities"]}


def test_spanish_page(folders):
    analysis = process(folders, "spanelska", SPANISH, "es")
    assert any("Sevilla" in place["name_as_written"] for place in analysis["places"]
               + [analysis["place_of_issue"]])
    assert any("Mendoza" in person["name_as_written"] for person in analysis["persons"])
    assert analysis["document_date"]["normalized"].startswith("1643")


def test_auto_detects_latin(folders):
    analysis = process(folders, "latinska", LATIN, "auto")
    assert "latin" in analysis["language"].lower()


def test_upside_down_page(folders):
    analysis = process(folders, "otocena", SPANISH, "es", upside_down=True)
    assert "Sevilla" in analysis["corrected_transcription"], "otočenou stránku má model přečíst"
    assert "otočené" in analysis["photo_quality"]["issues"]


def test_claude_alone_returns_structure(tmp_path):
    """Jen Claude, s ručně daným přepisem: funguje, i když je vyčerpaný limit Gemini."""
    photo = tmp_path / "spanelska.jpg"
    write_page(photo, SPANISH)
    prepis.load_dotenv(prepis.PROJECT_DIR / ".env")
    _, claude_client = modely.create_clients()
    analysis, usage = modely.review_with_claude(claude_client, photo, "\n".join(SPANISH), prepis.LANGUAGES["es"], "")
    assert "Mendoza" in analysis.corrected_transcription
    entities, entity_usage = modely.extract_entities(claude_client, analysis)
    assert any("Mendoza" in person.name_as_written for person in entities.persons)
    assert entities.document_date.normalized.startswith("1643")
    print(f"\nSpotřeba: {usage.model} {usage.cost_usd:.4f} USD, {entity_usage.model} {entity_usage.cost_usd:.5f} USD")
