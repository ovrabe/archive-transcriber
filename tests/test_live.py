"""Živé testy se skutečnými API na umělých stránkách.

Stojí jednotky centů, potřebují klíče v .env. Spuštění: pytest -m live
Ověřují, že pipeline funguje celá – ne kvalitu čtení skutečného rukopisu
(vysázený text je mnohem snazší než ruka ze 17. století).
"""
import pytest
from PIL import Image, ImageDraw, ImageFont

import prepis

pytestmark = pytest.mark.live

SECTIONS = ["## Surový přepis (Gemini)", "## Opravený doslovný přepis", "## Rozepsaná verze",
            "## Překlad do češtiny", "## Sporná místa", "## Regest"]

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
    return result


def regest(result):
    return result.split("## Regest", 1)[1].lower()


def test_spanish_page(folders):
    result = process(folders, "spanelska", SPANISH, "es")
    assert "Sevilla" in result
    assert "Mendoza" in result


def test_auto_detects_latin(folders):
    result = process(folders, "latinska", LATIN, "auto")
    assert "latin" in regest(result), "regest má uvést, že listina je latinsky"


def test_upside_down_page(folders):
    result = process(folders, "otocena", SPANISH, "es", upside_down=True)
    assert "Sevilla" in result, "otočenou stránku má model přečíst"
