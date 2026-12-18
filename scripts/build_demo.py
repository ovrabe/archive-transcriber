"""Vygeneruje kompletní smyšlený demo korpus (7 propojených listin ze 17. století) do demo/.

Obsahuje výhradně smyšlené texty (španělština, němčina, čeština) a vektorové SVG
náhledy místo fotografií. Sestaví také demo korpus.db a předpočítané RAG odpovědi.

Spuštění:
    .venv/bin/python scripts/build_demo.py
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import korpus
import prohlizec
import rejstrik
import struktura

DEFAULT_DEMO_DIR = ROOT / "demo"


def _render_manuscript_svg(
    *,
    image_name: str,
    title: str,
    date_label: str,
    language: str,
    script: str,
    folio: str,
    lines: list[str],
    seal_label: str,
) -> str:
    """Vykreslí čistý vektorový SVG náhled smyšlené archivní listiny."""
    width = 900
    line_height = 40
    top_y = 220
    body_height = max(len(lines), 8) * line_height
    height = max(1120, top_y + body_height + 220)

    ruled_lines = []
    text_lines = []
    for idx, line in enumerate(lines):
        y = top_y + idx * line_height
        ruled_lines.append(
            f'<line x1="92" y1="{y + 8}" x2="{width - 92}" y2="{y + 8}" '
            f'stroke="#dfd2b8" stroke-width="1" stroke-dasharray="3 4"/>'
        )
        # Číslo řádku vlevo + ručně působící kurzíva
        text_lines.append(
            f'<text x="76" y="{y}" font-family="ui-monospace, monospace" font-size="13" '
            f'fill="#a3937b" text-anchor="end">{idx + 1}</text>'
        )
        text_lines.append(
            f'<text x="96" y="{y}" font-family="Georgia, \'Times New Roman\', serif" '
            f'font-style="italic" font-size="20" fill="#3b2f24">{escape(line)}</text>'
        )

    seal_y = height - 125
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Smyšlený vektorový rukopis: {escape(title)}">
  <defs>
    <linearGradient id="parchment" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#faf3e3"/>
      <stop offset="55%" stop-color="#f5ead2"/>
      <stop offset="100%" stop-color="#ede0c3"/>
    </linearGradient>
    <radialGradient id="sealGrad" cx="40%" cy="35%" r="65%">
      <stop offset="0%" stop-color="#b9483b"/>
      <stop offset="100%" stop-color="#7c261d"/>
    </radialGradient>
  </defs>

  <rect width="{width}" height="{height}" fill="#e6dcc8"/>
  <rect x="28" y="28" width="{width - 56}" height="{height - 56}" rx="12" fill="url(#parchment)" stroke="#cbb999" stroke-width="2"/>
  <rect x="44" y="44" width="{width - 88}" height="{height - 88}" rx="8" fill="none" stroke="#dccdb0" stroke-width="1"/>

  <!-- Hlavička a archivní razítko -->
  <text x="92" y="96" font-family="Georgia, serif" font-size="24" font-weight="700" fill="#4c3a28">{escape(title)}</text>
  <text x="92" y="126" font-family="-apple-system, BlinkMacSystemFont, sans-serif" font-size="14" fill="#7a6a57">{escape(date_label)} · {escape(language)} ({escape(script)}) · {escape(folio)}</text>

  <g transform="translate({width - 286} 70)">
    <rect width="194" height="44" rx="6" fill="none" stroke="#8a5a2b" stroke-width="1.6" stroke-dasharray="5 3"/>
    <text x="97" y="19" font-family="-apple-system, sans-serif" font-size="11" font-weight="700" fill="#8a5a2b" text-anchor="middle" letter-spacing="0.8">VEŘEJNÉ DEMO</text>
    <text x="97" y="35" font-family="ui-monospace, monospace" font-size="11" fill="#8a5a2b" text-anchor="middle">smyšlený rukopis (SVG)</text>
  </g>

  <line x1="92" y1="154" x2="{width - 92}" y2="154" stroke="#cbb999" stroke-width="1.5"/>

  <!-- Linky a řádky přepisu -->
  {"".join(ruled_lines)}
  {"".join(text_lines)}

  <!-- Pečeť a podpisová patička -->
  <g transform="translate({width - 175} {seal_y})">
    <circle cx="0" cy="0" r="46" fill="url(#sealGrad)" stroke="#5c1a13" stroke-width="2"/>
    <circle cx="0" cy="0" r="36" fill="none" stroke="#e4a99b" stroke-width="1.2" stroke-dasharray="4 3"/>
    <text x="0" y="-4" font-family="Georgia, serif" font-size="11" font-weight="700" fill="#fae8df" text-anchor="middle">SIGILLVM</text>
    <text x="0" y="13" font-family="Georgia, serif" font-size="10.5" fill="#fae8df" text-anchor="middle">{escape(seal_label)}</text>
  </g>

  <text x="92" y="{height - 78}" font-family="ui-monospace, monospace" font-size="12" fill="#8b7b66">Soubor: {escape(image_name)} · Generováno bez fotografií pro portfolio demo</text>
</svg>
"""


def _demo_documents() -> list[dict]:
    """Vrátí 7 propojených smyšlených listin ze 17. století (ES, DE, CS)."""
    return [
        {
            "image": "01_sevillsky_dluh_1622.svg",
            "language_hint": "es",
            "context": "Sevilla, 1622, smyšlený obchodní list",
            "svg_title": "Carta de obligación · Sevilla 1622",
            "svg_seal": "ROJAS · 1622",
            "gemini_transcription": (
                "En Sevilla a catorce de mayo de mil y seiscientos y veinte y dos.\n"
                "Yo Don Mateo de Rojas mercader desta ciudad otorgo que recibi\n"
                "de la Camara de Comercio de Sevilla mil y doscientos reales\n"
                "para la expedicion de especias [?] hacia Viena y Praga.\n"
                "Sera fiadora Doña Clara de Mendoza segun lo concertado\n"
                "con el comisario Heinrich von Stein en Viena."
            ),
            "analysis": {
                "corrected_transcription": (
                    "En Sevilla a catorce de mayo de mil y seiscientos y veinte y dos.\n"
                    "Yo Don Mateo de Rojas mercader desta ciudad otorgo que recibí\n"
                    "de la Cámara de Comercio de Sevilla mil y doscientos reales\n"
                    "para la expedición de especias y plata hacia Viena y Praga.\n"
                    "Será fiadora Doña Clara de Mendoza según lo concertado\n"
                    "con el comisario Heinrich von Stein en Viena."
                ),
                "expanded_transcription": (
                    "En Sevilla a catorce de mayo de mil y seiscientos y veinte y dos.\n"
                    "Yo Don Mateo de Rojas, mercader de esta ciudad, otorgo que recibí\n"
                    "de la Cámara de Comercio de Sevilla mil y doscientos reales\n"
                    "para la expedición de especias y plata hacia Viena y Praga.\n"
                    "Será fiadora Doña Clara de Mendoza según lo concertado\n"
                    "con el comisario Heinrich von Stein en Viena."
                ),
                "translation_cs": (
                    "V Seville dne čtrnáctého května roku tisícího šestistého dvacátého druhého.\n"
                    "Já, Don Mateo de Rojas, kupec tohoto města, stvrzuji, že jsem přijal\n"
                    "od Kupecké komory v Seville tisíc dvě stě reálů\n"
                    "na výpravu koření a stříbra směrem do Vídně a Prahy.\n"
                    "Ručitelkou bude Doña Clara de Mendoza podle ujednání\n"
                    "s komisařem Heinrichem von Steinem ve Vídni."
                ),
                "disputed_readings": [
                    {
                        "line": "ř. 4",
                        "gemini_reading": "especias [?]",
                        "claude_reading": "especias y plata",
                        "reason": "Zkratka za slovem especias odpovídá „y plata“ (a stříbra).",
                    }
                ],
                "summary_cs": (
                    "Kupec Don Mateo de Rojas potvrzuje v Seville dne 14. 5. 1622 přijetí 1 200 reálů "
                    "od Kupecké komory na výpravu koření a stříbra do Vídně a Prahy; ručitelkou je Doña Clara de Mendoza."
                ),
                "language": "španělština",
                "script": "procesal",
                "document_type": "dlužní úpis",
                "continuity": "celá listina",
                "visible_archival_data": {"archive_stamp": "DEMO-ES-01", "call_number": "Karton I", "folio": "fol. 1r"},
                "physical_features": {
                    "document_form": "originál",
                    "autograph_signature": "ano",
                    "hands_count": 1,
                    "other_features": "červená vosková pečeť obchodníka",
                },
                "photo_quality": {"readability": "dobrá", "issues": [], "note": ""},
            },
            "entities": {
                "document_date": {
                    "as_written": "catorce de mayo de mil y seiscientos y veinte y dos",
                    "normalized": "1622-05-14",
                    "meaning": "datum sepsání dlužního úpisu",
                    "quote": "En Sevilla a catorce de mayo de mil y seiscientos y veinte y dos.",
                    "uncertain": False,
                },
                "place_of_issue": {
                    "name_as_written": "Sevilla",
                    "name_modern": "Sevilla",
                    "role": "místo vydání",
                    "quote": "En Sevilla a catorce de mayo",
                    "uncertain": False,
                },
                "persons": [
                    {
                        "name_as_written": "Don Mateo de Rojas",
                        "name_normalized": "Mateo de Rojas",
                        "role": "pisatel",
                        "title_or_function": "kupec v Seville",
                        "quote": "Yo Don Mateo de Rojas mercader desta ciudad",
                        "uncertain": False,
                    },
                    {
                        "name_as_written": "Doña Clara de Mendoza",
                        "name_normalized": "Clara de Mendoza",
                        "role": "zmíněný",
                        "title_or_function": "ručitelka",
                        "quote": "Será fiadora Doña Clara de Mendoza",
                        "uncertain": False,
                    },
                    {
                        "name_as_written": "Heinrich von Stein",
                        "name_normalized": "Heinrich von Stein",
                        "role": "adresát",
                        "title_or_function": "komisař ve Vídni",
                        "quote": "con el comisario Heinrich von Stein en Viena",
                        "uncertain": False,
                    },
                ],
                "places": [
                    {"name_as_written": "Sevilla", "name_modern": "Sevilla", "role": "místo vydání", "quote": "En Sevilla", "uncertain": False},
                    {"name_as_written": "Viena", "name_modern": "Vídeň", "role": "zmíněné", "quote": "hacia Viena y Praga", "uncertain": False},
                    {"name_as_written": "Praga", "name_modern": "Praha", "role": "zmíněné", "quote": "hacia Viena y Praga", "uncertain": False},
                ],
                "organizations": [
                    {
                        "name_as_written": "Cámara de Comercio de Sevilla",
                        "name_normalized": "Kupecká komora v Seville",
                        "quote": "de la Cámara de Comercio de Sevilla",
                    }
                ],
                "dates_mentioned": [],
                "amounts": [
                    {
                        "as_written": "mil y doscientos reales",
                        "value": 1200.0,
                        "currency": "reálů",
                        "meaning": "úvěr na výpravu koření a stříbra",
                        "quote": "mil y doscientos reales",
                        "uncertain": False,
                    }
                ],
                "topics": ["dálkový obchod", "úvěr", "koření a stříbro"],
                "relations": [
                    {
                        "subject": "Mateo de Rojas",
                        "subject_type": "person",
                        "predicate": "přijal 1 200 reálů od",
                        "object": "Kupecká komora v Seville",
                        "object_type": "organization",
                        "quote": "recibí de la Cámara de Comercio de Sevilla mil y doscientos reales",
                        "uncertain": False,
                    },
                    {
                        "subject": "Clara de Mendoza",
                        "subject_type": "person",
                        "predicate": "ručí za",
                        "object": "Mateo de Rojas",
                        "object_type": "person",
                        "quote": "Será fiadora Doña Clara de Mendoza",
                        "uncertain": False,
                    },
                    {
                        "subject": "Mateo de Rojas",
                        "subject_type": "person",
                        "predicate": "vypravuje zboží pro",
                        "object": "Heinrich von Stein",
                        "object_type": "person",
                        "quote": "según lo concertado con el comisario Heinrich von Stein en Viena",
                        "uncertain": False,
                    },
                ],
            },
        },
        {
            "image": "02_vidensky_pruvodni_list_1623.svg",
            "language_hint": "de",
            "context": "Vídeň, 1623, smyšlený průvodní list",
            "svg_title": "Geleitbrief · Wien 1623",
            "svg_seal": "WIEN · 1623",
            "gemini_transcription": (
                "Geben zu Wien am achten Septembris Anno 1623.\n"
                "Ich Heinrich von Stein kaiserlicher Kommissar bekenne hiermit\n"
                "dass die Sendung von Salz und Kupfer [?] durch Matteo de Roxas\n"
                "nach Prag und Kocourkov abgefertigt worden ist.\n"
                "Der Zoll zur Hofkammer in Wien beträgt 350 Taler."
            ),
            "analysis": {
                "corrected_transcription": (
                    "Geben zu Wien am achten Septembris Anno 1623.\n"
                    "Ich Heinrich von Stein, kaiserlicher Kommissar, bekenne hiermit,\n"
                    "dass die Sendung von Salz und Kupfer durch Matteo de Roxas\n"
                    "nach Prag und Kocourkov abgefertigt worden ist.\n"
                    "Der Zoll zur Hofkammer in Wien beträgt 350 Taler."
                ),
                "expanded_transcription": (
                    "Gegeben zu Wien am achten Septembris Anno 1623.\n"
                    "Ich Heinrich von Stein, kaiserlicher Kommissar, bekenne hiermit,\n"
                    "dass die Sendung von Salz und Kupfer durch Matteo de Roxas\n"
                    "nach Prag und Kocourkov abgefertigt worden ist.\n"
                    "Der Zoll zur Hofkammer in Wien beträgt 350 Taler."
                ),
                "translation_cs": (
                    "Dáno ve Vídni osmého září léta 1623.\n"
                    "Já, Heinrich von Stein, císařský komisař, tímto osvědčuji,\n"
                    "že zásilka soli a mědi byla skrze Mattea de Roxas\n"
                    "vypravena do Prahy a Kocourkova.\n"
                    "Clo pro Dvorskou komoru ve Vídni činí 350 tolarů."
                ),
                "disputed_readings": [
                    {
                        "line": "ř. 3",
                        "gemini_reading": "Kupfer [?]",
                        "claude_reading": "Kupfer",
                        "reason": "Ligatura pf v kurentu je zřetelná při srovnání s dolními tahy.",
                    }
                ],
                "summary_cs": (
                    "Císařský komisař Heinrich von Stein vydává ve Vídni 8. 9. 1623 průvodní list "
                    "pro zásilku soli a mědi od Mattea de Roxas do Prahy a Kocourkova se clem 350 tolarů."
                ),
                "language": "němčina",
                "script": "kurent",
                "document_type": "průvodní list",
                "continuity": "celá listina",
                "visible_archival_data": {"archive_stamp": "DEMO-DE-02", "call_number": "Karton I", "folio": "fol. 4r"},
                "physical_features": {
                    "document_form": "originál",
                    "autograph_signature": "ano",
                    "hands_count": 1,
                    "other_features": "přitištěná úřední pečeť",
                },
                "photo_quality": {"readability": "dobrá", "issues": [], "note": ""},
            },
            "entities": {
                "document_date": {
                    "as_written": "am achten Septembris Anno 1623",
                    "normalized": "1623-09-08",
                    "meaning": "datum vydání průvodního listu",
                    "quote": "Geben zu Wien am achten Septembris Anno 1623.",
                    "uncertain": False,
                },
                "place_of_issue": {
                    "name_as_written": "Wien",
                    "name_modern": "Vídeň",
                    "role": "místo vydání",
                    "quote": "Geben zu Wien",
                    "uncertain": False,
                },
                "persons": [
                    {
                        "name_as_written": "Heinrich von Stein",
                        "name_normalized": "Heinrich von Stein",
                        "role": "pisatel",
                        "title_or_function": "císařský komisař",
                        "quote": "Ich Heinrich von Stein, kaiserlicher Kommissar",
                        "uncertain": False,
                    },
                    {
                        "name_as_written": "Matteo de Roxas",
                        "name_normalized": "Matteo de Roxas",
                        "role": "zmíněný",
                        "title_or_function": "kupec",
                        "quote": "durch Matteo de Roxas",
                        "uncertain": False,
                    },
                ],
                "places": [
                    {"name_as_written": "Wien", "name_modern": "Vídeň", "role": "místo vydání", "quote": "Geben zu Wien", "uncertain": False},
                    {"name_as_written": "Prag", "name_modern": "Praha", "role": "zmíněné", "quote": "nach Prag und Kocourkov", "uncertain": False},
                    {"name_as_written": "Kocourkov", "name_modern": "Kocourkov", "role": "zmíněné", "quote": "nach Prag und Kocourkov", "uncertain": False},
                ],
                "organizations": [
                    {
                        "name_as_written": "Hofkammer in Wien",
                        "name_normalized": "Dvorská komora ve Vídni",
                        "quote": "zur Hofkammer in Wien",
                    }
                ],
                "dates_mentioned": [],
                "amounts": [
                    {
                        "as_written": "350 Taler",
                        "value": 350.0,
                        "currency": "tolarů",
                        "meaning": "clo z přepravy soli a mědi",
                        "quote": "beträgt 350 Taler",
                        "uncertain": False,
                    }
                ],
                "topics": ["clo", "sůl", "průvodní list"],
                "relations": [
                    {
                        "subject": "Heinrich von Stein",
                        "subject_type": "person",
                        "predicate": "vydává průvodní list pro",
                        "object": "Matteo de Roxas",
                        "object_type": "person",
                        "quote": "die Sendung von Salz und Kupfer durch Matteo de Roxas",
                        "uncertain": False,
                    },
                    {
                        "subject": "Matteo de Roxas",
                        "subject_type": "person",
                        "predicate": "platí clo 350 tolarů",
                        "object": "Dvorská komora ve Vídni",
                        "object_type": "organization",
                        "quote": "Der Zoll zur Hofkammer in Wien beträgt 350 Taler.",
                        "uncertain": False,
                    },
                ],
            },
        },
        {
            "image": "03_kocourkov_stvrzenka_1624.svg",
            "language_hint": "cs",
            "context": "Kocourkov, 1624, smyšlená stvrzenka na sůl",
            "svg_title": "Stvrzenka na sůl · Kocourkov 1624",
            "svg_seal": "KOCOURKOV",
            "gemini_transcription": (
                "Leta Panie 1624 dnie 12. brzezna w Kocourkowie.\n"
                "Ja Jan Nowotny Purkmistr prziegal gsem od Solniho vradu\n"
                "dwadceti beček soli za summu 250 fl. r[enskych] [?].\n"
                "Kterežto penize obec Kocourkowska powinn[a] gest zaplatiti\n"
                "do swateho Waclawa tohož leta. Swiedek Jakub Kral pisarz."
            ),
            "analysis": {
                "corrected_transcription": (
                    "Leta Panie 1624 dnie 12. brzezna w Kocourkowie.\n"
                    "Ja Jan Nowotny Purkmistr prziegal gsem od Solniho vradu\n"
                    "dwadceti beček soli za summu 250 fl. r[enskych].\n"
                    "Kterežto penize obec Kocourkowska powinn[a] gest zaplatiti\n"
                    "do swateho Waclawa tohož leta. Swiedek Jakub Kral pisarz."
                ),
                "expanded_transcription": (
                    "Léta Páně 1624 dne 12. března v Kocourkově.\n"
                    "Já Jan Novotný, purkmistr, přejal jsem od Solního úřadu\n"
                    "dvaceti beček soli za sumu 250 zlatých rýnských.\n"
                    "Kteréžto peníze obec kocourkovská povinna jest zaplatiti\n"
                    "do svatého Václava téhož léta. Svědek Jakub Král, písař."
                ),
                "translation_cs": (
                    "Léta Páně 1624 dne 12. března v Kocourkově.\n"
                    "Já, Jan Novotný, purkmistr, převzal jsem od Solního úřadu\n"
                    "dvacet beček soli v hodnotě 250 zlatých rýnských.\n"
                    "Tyto peníze je obec Kocourkov povinna zaplatit\n"
                    "do svatého Václava téhož roku. Svědek Jakub Král, městský písař."
                ),
                "disputed_readings": [],
                "summary_cs": (
                    "Purkmistr Jan Nowotny potvrzuje v Kocourkově 12. 3. 1624 převzetí 20 beček soli "
                    "od Solního úřadu za 250 zlatých rýnských, splatných obcí do sv. Václava 1624."
                ),
                "language": "čeština",
                "script": "humanistická kurzíva",
                "document_type": "stvrzenka",
                "continuity": "celá listina",
                "visible_archival_data": {"archive_stamp": "DEMO-CS-03", "call_number": "Karton I", "folio": "fol. 7r"},
                "physical_features": {
                    "document_form": "originál",
                    "autograph_signature": "ano",
                    "hands_count": 1,
                    "other_features": "městská pečeť Kocourkova",
                },
                "photo_quality": {"readability": "dobrá", "issues": [], "note": ""},
            },
            "entities": {
                "document_date": {
                    "as_written": "Leta Panie 1624 dnie 12. brzezna",
                    "normalized": "1624-03-12",
                    "meaning": "datum vystavení stvrzenky",
                    "quote": "Leta Panie 1624 dnie 12. brzezna w Kocourkowie.",
                    "uncertain": False,
                },
                "place_of_issue": {
                    "name_as_written": "Kocourkow",
                    "name_modern": "Kocourkov",
                    "role": "místo vydání",
                    "quote": "w Kocourkowie",
                    "uncertain": False,
                },
                "persons": [
                    {
                        "name_as_written": "Jan Nowotny",
                        "name_normalized": "Jan Nowotny",
                        "role": "pisatel",
                        "title_or_function": "purkmistr",
                        "quote": "Ja Jan Nowotny Purkmistr",
                        "uncertain": False,
                    },
                    {
                        "name_as_written": "Jakub Kral",
                        "name_normalized": "Jakub Kral",
                        "role": "svědek",
                        "title_or_function": "městský písař",
                        "quote": "Swiedek Jakub Kral pisarz.",
                        "uncertain": False,
                    },
                ],
                "places": [
                    {"name_as_written": "Kocourkow", "name_modern": "Kocourkov", "role": "místo vydání", "quote": "w Kocourkowie", "uncertain": False}
                ],
                "organizations": [
                    {"name_as_written": "Solni vrad", "name_normalized": "Solní úřad", "quote": "od Solniho vradu"},
                    {"name_as_written": "obec Kocourkowska", "name_normalized": "Obec Kocourkov", "quote": "obec Kocourkowska powinn[a] gest zaplatiti"},
                ],
                "dates_mentioned": [
                    {
                        "as_written": "do swateho Waclawa tohož leta",
                        "normalized": "1624-09-28",
                        "meaning": "termín splatnosti dluhu za sůl",
                        "quote": "do swateho Waclawa tohož leta.",
                        "uncertain": False,
                    }
                ],
                "amounts": [
                    {
                        "as_written": "250 fl. r.",
                        "value": 250.0,
                        "currency": "zl. r.",
                        "meaning": "dluh obce Kocourkov za 20 beček soli",
                        "quote": "za summu 250 fl. r[enskych].",
                        "uncertain": False,
                    }
                ],
                "topics": ["sůl", "obecní dluh", "stvrzenka"],
                "relations": [
                    {
                        "subject": "Obec Kocourkov",
                        "subject_type": "organization",
                        "predicate": "dluží 250 zl. r.",
                        "object": "Solní úřad",
                        "object_type": "organization",
                        "quote": "obec Kocourkowska powinn[a] gest zaplatiti",
                        "uncertain": False,
                    },
                    {
                        "subject": "Jan Nowotny",
                        "subject_type": "person",
                        "predicate": "purkmistr v",
                        "object": "Kocourkov",
                        "object_type": "place",
                        "quote": "Ja Jan Nowotny Purkmistr",
                        "uncertain": False,
                    },
                    {
                        "subject": "Jakub Kral",
                        "subject_type": "person",
                        "predicate": "písař v",
                        "object": "Kocourkov",
                        "object_type": "place",
                        "quote": "Swiedek Jakub Kral pisarz.",
                        "uncertain": False,
                    },
                ],
            },
        },
        {
            "image": "04_prazska_smlouva_1625.svg",
            "language_hint": "de",
            "context": "Praha, 1625, smyšlená kupní smlouva",
            "svg_title": "Kaufvertrag · Prag 1625",
            "svg_seal": "PRAG · 1625",
            "gemini_transcription": (
                "Geschehen zu Prag den 21. Junii 1625.\n"
                "Frau Katerina Bilkova Bürgerin in Prag verkauft dem ehrsamen\n"
                "Johann Neuman und der Gemeinde Kocourkov ihren Anteil am Salzspeicher\n"
                "um 600 Gulden rheinisch mit Genehmigung des Salzamtes\n"
                "und des Herrn Heinrich von Stein."
            ),
            "analysis": {
                "corrected_transcription": (
                    "Geschehen zu Prag den 21. Junii 1625.\n"
                    "Frau Katerina Bilkova, Bürgerin in Prag, verkauft dem ehrsamen\n"
                    "Johann Neuman und der Gemeinde Kocourkov ihren Anteil am Salzspeicher\n"
                    "um 600 Gulden rheinisch mit Genehmigung des Salzamtes\n"
                    "und des Herrn Heinrich von Stein."
                ),
                "expanded_transcription": (
                    "Geschehen zu Prag den 21. Junii 1625.\n"
                    "Frau Katerina Bilkova, Bürgerin in Prag, verkauft dem ehrsamen\n"
                    "Johann Neuman und der Gemeinde Kocourkov ihren Anteil am Salzspeicher\n"
                    "um 600 Gulden rheinisch mit Genehmigung des Salzamtes\n"
                    "und des Herrn Heinrich von Stein."
                ),
                "translation_cs": (
                    "Stalo se v Praze dne 21. června 1625.\n"
                    "Paní Kateřina Bílková, měšťanka v Praze, prodává počestnému\n"
                    "Johannu Neumanovi a obci Kocourkov svůj podíl na solném skladu\n"
                    "za 600 zlatých rýnských se souhlasem Solního úřadu\n"
                    "a pana Heinricha von Steina."
                ),
                "disputed_readings": [],
                "summary_cs": (
                    "Pražská měšťanka Kateřina Bílková prodává dne 21. 6. 1625 Johannu Neumanovi a obci Kocourkov "
                    "podíl na solném skladu za 600 zlatých rýnských."
                ),
                "language": "němčina",
                "script": "kurent",
                "document_type": "kupní smlouva",
                "continuity": "celá listina",
                "visible_archival_data": {"archive_stamp": "DEMO-DE-04", "call_number": "Karton II", "folio": "fol. 12r"},
                "physical_features": {
                    "document_form": "originál",
                    "autograph_signature": "ano",
                    "hands_count": 2,
                    "other_features": "dvě přitištěné pečetě",
                },
                "photo_quality": {"readability": "dobrá", "issues": [], "note": ""},
            },
            "entities": {
                "document_date": {
                    "as_written": "den 21. Junii 1625",
                    "normalized": "1625-06-21",
                    "meaning": "datum uzavření kupní smlouvy",
                    "quote": "Geschehen zu Prag den 21. Junii 1625.",
                    "uncertain": False,
                },
                "place_of_issue": {
                    "name_as_written": "Prag",
                    "name_modern": "Praha",
                    "role": "místo vydání",
                    "quote": "Geschehen zu Prag",
                    "uncertain": False,
                },
                "persons": [
                    {
                        "name_as_written": "Katerina Bilkova",
                        "name_normalized": "Kateřina Bílková",
                        "role": "pisatel",
                        "title_or_function": "měšťanka v Praze",
                        "quote": "Frau Katerina Bilkova, Bürgerin in Prag",
                        "uncertain": False,
                    },
                    {
                        "name_as_written": "Johann Neuman",
                        "name_normalized": "Johann Neuman",
                        "role": "adresát",
                        "title_or_function": "kupec / zástupce obce",
                        "quote": "dem ehrsamen Johann Neuman",
                        "uncertain": False,
                    },
                    {
                        "name_as_written": "Heinrich von Stein",
                        "name_normalized": "Heinrich von Stein",
                        "role": "zmíněný",
                        "title_or_function": "císařský komisař",
                        "quote": "und des Herrn Heinrich von Stein",
                        "uncertain": False,
                    },
                ],
                "places": [
                    {"name_as_written": "Prag", "name_modern": "Praha", "role": "místo vydání", "quote": "Geschehen zu Prag", "uncertain": False},
                    {"name_as_written": "Kocourkov", "name_modern": "Kocourkov", "role": "zmíněné", "quote": "der Gemeinde Kocourkov", "uncertain": False},
                ],
                "organizations": [
                    {"name_as_written": "Gemeinde Kocourkov", "name_normalized": "Obec Kocourkov", "quote": "der Gemeinde Kocourkov"},
                    {"name_as_written": "Salzamt", "name_normalized": "Solní úřad", "quote": "des Salzamtes"},
                ],
                "dates_mentioned": [],
                "amounts": [
                    {
                        "as_written": "600 Gulden rheinisch",
                        "value": 600.0,
                        "currency": "zl. r.",
                        "meaning": "kupní cena za podíl na solném skladu",
                        "quote": "um 600 Gulden rheinisch",
                        "uncertain": False,
                    }
                ],
                "topics": ["sůl", "kupní smlouva", "sklad"],
                "relations": [
                    {
                        "subject": "Kateřina Bílková",
                        "subject_type": "person",
                        "predicate": "prodává podíl za 600 zl. r.",
                        "object": "Johann Neuman",
                        "object_type": "person",
                        "quote": "verkauft dem ehrsamen Johann Neuman",
                        "uncertain": False,
                    },
                    {
                        "subject": "Kateřina Bílková",
                        "subject_type": "person",
                        "predicate": "prodává podíl obci",
                        "object": "Obec Kocourkov",
                        "object_type": "organization",
                        "quote": "und der Gemeinde Kocourkov ihren Anteil am Salzspeicher",
                        "uncertain": False,
                    },
                ],
            },
        },
        {
            "image": "05_sevillska_upominka_1626.svg",
            "language_hint": "es",
            "context": "Sevilla, 1626, smyšlená upomínka dluhu",
            "svg_title": "Requerimiento · Sevilla 1626",
            "svg_seal": "MENDOZA",
            "gemini_transcription": (
                "En Sevilla a tres de noviembre de 1626.\n"
                "Yo Doña Clara de Mendoza escribo a Don Mateo de Rojas\n"
                "y al señor Heinrich von Stein sobre el resto de 450 reales [?]\n"
                "de la cuenta del año 1622 que ha de remitirse via Praga\n"
                "antes de la feria de primavera."
            ),
            "analysis": {
                "corrected_transcription": (
                    "En Sevilla a tres de noviembre de 1626.\n"
                    "Yo Doña Clara de Mendoza escribo a Don Mateo de Rojas\n"
                    "y al señor Heinrich von Stein sobre el resto de 450 reales\n"
                    "de la cuenta del año 1622 que ha de remitirse vía Praga\n"
                    "antes de la feria de primavera."
                ),
                "expanded_transcription": (
                    "En Sevilla a tres de noviembre de 1626.\n"
                    "Yo Doña Clara de Mendoza escribo a Don Mateo de Rojas\n"
                    "y al señor Heinrich von Stein sobre el resto de 450 reales\n"
                    "de la cuenta del año 1622 que ha de remitirse vía Praga\n"
                    "antes de la feria de primavera."
                ),
                "translation_cs": (
                    "V Seville dne třetího listopadu 1626.\n"
                    "Já, Doña Clara de Mendoza, píši Donu Mateovi de Rojas\n"
                    "a panu Heinrichu von Steinovi ohledně zbytku 450 reálů\n"
                    "z účtu roku 1622, jenž má být zaslán přes Prahu\n"
                    "před jarním trhem."
                ),
                "disputed_readings": [],
                "summary_cs": (
                    "Doña Clara de Mendoza upomíná ze Sevilly dne 3. 11. 1626 Matea de Rojas a Heinricha von Steina "
                    "o doplatek 450 reálů z úvěru roku 1622 s převodem přes Prahu."
                ),
                "language": "španělština",
                "script": "humanistická kurzíva",
                "document_type": "upomínka",
                "continuity": "začátek",
                "visible_archival_data": {"archive_stamp": "DEMO-ES-05", "call_number": "Karton II", "folio": "fol. 19r"},
                "physical_features": {
                    "document_form": "opis",
                    "autograph_signature": "ne",
                    "hands_count": 1,
                    "other_features": "lehký stín u pravého okraje ukázky",
                },
                "photo_quality": {"readability": "částečná", "issues": ["stín"], "note": "Ukázka pro filtr kvality snímku."},
            },
            "entities": {
                "document_date": {
                    "as_written": "tres de noviembre de 1626",
                    "normalized": "1626-11-03",
                    "meaning": "datum odeslání upomínky",
                    "quote": "En Sevilla a tres de noviembre de 1626.",
                    "uncertain": False,
                },
                "place_of_issue": {
                    "name_as_written": "Sevilla",
                    "name_modern": "Sevilla",
                    "role": "místo vydání",
                    "quote": "En Sevilla",
                    "uncertain": False,
                },
                "persons": [
                    {
                        "name_as_written": "Doña Clara de Mendoza",
                        "name_normalized": "Clara de Mendoza",
                        "role": "pisatel",
                        "title_or_function": "věřitelka",
                        "quote": "Yo Doña Clara de Mendoza escribo",
                        "uncertain": False,
                    },
                    {
                        "name_as_written": "Don Mateo de Rojas",
                        "name_normalized": "Mateo de Rojas",
                        "role": "adresát",
                        "title_or_function": "kupec",
                        "quote": "escribo a Don Mateo de Rojas",
                        "uncertain": False,
                    },
                    {
                        "name_as_written": "Heinrich von Stein",
                        "name_normalized": "Heinrich von Stein",
                        "role": "adresát",
                        "title_or_function": "císařský komisař",
                        "quote": "y al señor Heinrich von Stein",
                        "uncertain": False,
                    },
                ],
                "places": [
                    {"name_as_written": "Sevilla", "name_modern": "Sevilla", "role": "místo vydání", "quote": "En Sevilla", "uncertain": False},
                    {"name_as_written": "Praga", "name_modern": "Praha", "role": "zmíněné", "quote": "remitirse vía Praga", "uncertain": False},
                ],
                "organizations": [],
                "dates_mentioned": [
                    {
                        "as_written": "del año 1622",
                        "normalized": "1622",
                        "meaning": "rok původního úvěru",
                        "quote": "de la cuenta del año 1622",
                        "uncertain": False,
                    }
                ],
                "amounts": [
                    {
                        "as_written": "450 reales",
                        "value": 450.0,
                        "currency": "reálů",
                        "meaning": "nesplacený zbytek dluhu z roku 1622",
                        "quote": "sobre el resto de 450 reales",
                        "uncertain": False,
                    }
                ],
                "topics": ["upomínka", "dluh", "dálkový obchod"],
                "relations": [
                    {
                        "subject": "Clara de Mendoza",
                        "subject_type": "person",
                        "predicate": "upomíná 450 reálů po",
                        "object": "Mateo de Rojas",
                        "object_type": "person",
                        "quote": "escribo a Don Mateo de Rojas y al señor Heinrich von Stein sobre el resto de 450 reales",
                        "uncertain": False,
                    },
                    {
                        "subject": "Clara de Mendoza",
                        "subject_type": "person",
                        "predicate": "píše ze",
                        "object": "Sevilla",
                        "object_type": "place",
                        "quote": "En Sevilla a tres de noviembre de 1626. Yo Doña Clara de Mendoza escribo",
                        "uncertain": False,
                    },
                ],
            },
        },
        {
            "image": "05_sevillska_upominka_1626_str2.svg",
            "language_hint": "es",
            "context": "Sevilla, 1626, závěr upomínky (2. strana)",
            "svg_title": "Requerimiento (str. 2) · Sevilla 1626",
            "svg_seal": "MENDOZA",
            "gemini_transcription": (
                "Y si no llegase la libranza en Viena antes de Pentecostés,\n"
                "pedirá mi procurador certificación ante el escribano mayor.\n"
                "Dios guarde a Vuestras Mercedes muchos años.\n"
                "Doña Clara de Mendoza [vlastnoruční podpis]"
            ),
            "analysis": {
                "corrected_transcription": (
                    "Y si no llegase la libranza en Viena antes de Pentecostés,\n"
                    "pedirá mi procurador certificación ante el escribano mayor.\n"
                    "Dios guarde a Vuestras Mercedes muchos años.\n"
                    "Doña Clara de Mendoza [vlastnoruční podpis]"
                ),
                "expanded_transcription": (
                    "Y si no llegase la libranza en Viena antes de Pentecostés,\n"
                    "pedirá mi procurador certificación ante el escribano mayor.\n"
                    "Dios guarde a Vuestras Mercedes muchos años.\n"
                    "Doña Clara de Mendoza [vlastnoruční podpis]"
                ),
                "translation_cs": (
                    "A nedorazí-li poukázka do Vídně před svatodušními svátky,\n"
                    "vyžádá si můj zmocněnec potvrzení u vrchního písaře.\n"
                    "Bůh zachovej Vaše Milosti po mnohá léta.\n"
                    "Doña Clara de Mendoza [vlastnoruční podpis]"
                ),
                "disputed_readings": [],
                "summary_cs": (
                    "Druhá strana upomínky Doñy Clary de Mendoza se stanovením lhůty doručení "
                    "poukázky do Vídně před svatodušními svátky a s vlastnoručním podpisem."
                ),
                "language": "španělština",
                "script": "humanistická kurzíva",
                "document_type": "upomínka",
                "continuity": "konec",
                "visible_archival_data": {"archive_stamp": "DEMO-ES-05", "call_number": "Karton II", "folio": "fol. 19v"},
                "physical_features": {
                    "document_form": "opis",
                    "autograph_signature": "ano",
                    "hands_count": 1,
                    "other_features": "závěr dopisu a podpis na rubu listu",
                },
                "photo_quality": {"readability": "dobrá", "issues": [], "note": ""},
            },
            "entities": {
                "document_date": {"as_written": "", "normalized": "", "meaning": "", "quote": "", "uncertain": False},
                "place_of_issue": {"name_as_written": "", "name_modern": "", "role": "místo vydání", "quote": "", "uncertain": False},
                "persons": [
                    {
                        "name_as_written": "Doña Clara de Mendoza",
                        "name_normalized": "Clara de Mendoza",
                        "role": "pisatel",
                        "title_or_function": "věřitelka",
                        "quote": "Doña Clara de Mendoza [vlastnoruční podpis]",
                        "uncertain": False,
                    }
                ],
                "places": [
                    {"name_as_written": "Viena", "name_modern": "Vídeň", "role": "zmíněné", "quote": "en Viena", "uncertain": False}
                ],
                "organizations": [],
                "dates_mentioned": [],
                "amounts": [],
                "topics": ["upomínka", "lhůta", "dálkový obchod"],
                "relations": [],
            },
        },
        {
            "image": "06_kocourkov_vyrovnani_1627.svg",
            "language_hint": "cs",
            "context": "Kocourkov, 1627, smyšlené vyrovnání dluhu",
            "svg_title": "Smírčí zápis · Kocourkov 1627",
            "svg_seal": "RADNICE",
            "gemini_transcription": (
                "W Kocourkowie dne 19. dubna 1627.\n"
                "Jan Novotný purkmistr a Jakub Král písař stvrzují\n"
                "před radou Obce Kocourkov, že dluh 250 zl. r. Solnímu úřadu\n"
                "byl řádně splacen pomocí půjčky od paní Kateřiny Bílkové z Prahy."
            ),
            "analysis": {
                "corrected_transcription": (
                    "W Kocourkowie dne 19. dubna 1627.\n"
                    "Jan Novotný purkmistr a Jakub Král písař stvrzují\n"
                    "před radou Obce Kocourkov, že dluh 250 zl. r. Solnímu úřadu\n"
                    "byl řádně splacen pomocí půjčky od paní Kateřiny Bílkové z Prahy."
                ),
                "expanded_transcription": (
                    "V Kocourkově dne 19. dubna 1627.\n"
                    "Jan Novotný, purkmistr, a Jakub Král, písař, stvrzují\n"
                    "před radou Obce Kocourkov, že dluh 250 zlatých rýnských Solnímu úřadu\n"
                    "byl řádně splacen pomocí půjčky od paní Kateřiny Bílkové z Prahy."
                ),
                "translation_cs": (
                    "V Kocourkově dne 19. dubna 1627.\n"
                    "Purkmistr Jan Novotný a písař Jakub Král potvrzují\n"
                    "před radou obce Kocourkov, že dluh 250 zlatých rýnských Solnímu úřadu\n"
                    "byl řádně uhrazen prostřednictvím půjčky od paní Kateřiny Bílkové z Prahy."
                ),
                "disputed_readings": [],
                "summary_cs": (
                    "Jan Novotný a Jakub Král v Kocourkově 19. 4. 1627 stvrzují splacení dluhu 250 zl. r. "
                    "Solnímu úřadu s pomocí půjčky od Kateřiny Bílkové z Prahy."
                ),
                "language": "čeština",
                "script": "novogotická kurzíva",
                "document_type": "smírčí zápis",
                "continuity": "celá listina",
                "visible_archival_data": {"archive_stamp": "DEMO-CS-06", "call_number": "Karton II", "folio": "fol. 25r"},
                "physical_features": {
                    "document_form": "originál",
                    "autograph_signature": "ano",
                    "hands_count": 1,
                    "other_features": "zápis v městské knize",
                },
                "photo_quality": {"readability": "dobrá", "issues": [], "note": ""},
            },
            "entities": {
                "document_date": {
                    "as_written": "dne 19. dubna 1627",
                    "normalized": "1627-04-19",
                    "meaning": "datum smírčího zápisu",
                    "quote": "W Kocourkowie dne 19. dubna 1627.",
                    "uncertain": False,
                },
                "place_of_issue": {
                    "name_as_written": "Kocourkow",
                    "name_modern": "Kocourkov",
                    "role": "místo vydání",
                    "quote": "W Kocourkowie",
                    "uncertain": False,
                },
                "persons": [
                    {
                        "name_as_written": "Jan Novotný",
                        "name_normalized": "Jan Novotný",
                        "role": "pisatel",
                        "title_or_function": "purkmistr",
                        "quote": "Jan Novotný purkmistr",
                        "uncertain": False,
                    },
                    {
                        "name_as_written": "Jakub Král",
                        "name_normalized": "Jakub Král",
                        "role": "svědek",
                        "title_or_function": "písař",
                        "quote": "a Jakub Král písař",
                        "uncertain": False,
                    },
                    {
                        "name_as_written": "Kateřiny Bílkové",
                        "name_normalized": "Kateřina Bílková",
                        "role": "zmíněný",
                        "title_or_function": "věřitelka z Prahy",
                        "quote": "od paní Kateřiny Bílkové z Prahy",
                        "uncertain": False,
                    },
                ],
                "places": [
                    {"name_as_written": "Kocourkow", "name_modern": "Kocourkov", "role": "místo vydání", "quote": "W Kocourkowie", "uncertain": False},
                    {"name_as_written": "Prahy", "name_modern": "Praha", "role": "zmíněné", "quote": "z Prahy", "uncertain": False},
                ],
                "organizations": [
                    {"name_as_written": "Obec Kocourkov", "name_normalized": "Obec Kocourkov", "quote": "před radou Obce Kocourkov"},
                    {"name_as_written": "Solnímu úřadu", "name_normalized": "Solní úřad", "quote": "Solnímu úřadu"},
                ],
                "dates_mentioned": [],
                "amounts": [
                    {
                        "as_written": "250 zl. r.",
                        "value": 250.0,
                        "currency": "zl. r.",
                        "meaning": "splacený dluh za sůl",
                        "quote": "dluh 250 zl. r. Solnímu úřadu",
                        "uncertain": False,
                    }
                ],
                "topics": ["splacení dluhu", "sůl", "půjčka"],
                "relations": [
                    {
                        "subject": "Obec Kocourkov",
                        "subject_type": "organization",
                        "predicate": "splácí dluh 250 zl. r.",
                        "object": "Solní úřad",
                        "object_type": "organization",
                        "quote": "dluh 250 zl. r. Solnímu úřadu byl řádně splacen",
                        "uncertain": False,
                    },
                    {
                        "subject": "Kateřina Bílková",
                        "subject_type": "person",
                        "predicate": "půjčuje prostředky obci",
                        "object": "Obec Kocourkov",
                        "object_type": "organization",
                        "quote": "pomocí půjčky od paní Kateřiny Bílkové z Prahy",
                        "uncertain": False,
                    },
                ],
            },
        },
        {
            "image": "07_videnske_kvitance_1628.svg",
            "language_hint": "de",
            "context": "Vídeň, 1628, závěrečná kvitance",
            "svg_title": "Schlussquittung · Wien 1628",
            "svg_seal": "HOFKAMMER",
            "gemini_transcription": (
                "Wien den 30. Augusti 1628.\n"
                "Die Hofkammer in Wien und Heinrich von Stein quittieren\n"
                "Mateo de Rojas, Clara de Mendoza und Jan Novotný,\n"
                "dass alle Rechnungen über 1200 reales und 350 Taler\n"
                "vollständig beglichen sind."
            ),
            "analysis": {
                "corrected_transcription": (
                    "Wien den 30. Augusti 1628.\n"
                    "Die Hofkammer in Wien und Heinrich von Stein quittieren\n"
                    "Mateo de Rojas, Clara de Mendoza und Jan Novotný,\n"
                    "dass alle Rechnungen über 1200 reales und 350 Taler\n"
                    "vollständig beglichen sind."
                ),
                "expanded_transcription": (
                    "Wien den 30. Augusti 1628.\n"
                    "Die Hofkammer in Wien und Heinrich von Stein quittieren\n"
                    "Mateo de Rojas, Clara de Mendoza und Jan Novotný,\n"
                    "dass alle Rechnungen über 1200 reales und 350 Taler\n"
                    "vollständig beglichen sind."
                ),
                "translation_cs": (
                    "Ve Vídni dne 30. srpna 1628.\n"
                    "Dvorská komora ve Vídni a Heinrich von Stein potvrzují\n"
                    "Mateovi de Rojas, Claře de Mendoza a Janu Novotnému,\n"
                    "že všechny účty na 1 200 reálů a 350 tolarů\n"
                    "jsou úplně vyrovnány."
                ),
                "disputed_readings": [],
                "summary_cs": (
                    "Dvorská komora ve Vídni a Heinrich von Stein dne 30. 8. 1628 potvrzují Mateovi de Rojas, "
                    "Claře de Mendoza a Janu Novotnému úplné vyrovnání všech účtů (1 200 reálů a 350 tolarů)."
                ),
                "language": "němčina",
                "script": "kurent",
                "document_type": "kvitance",
                "continuity": "celá listina",
                "visible_archival_data": {"archive_stamp": "DEMO-DE-07", "call_number": "Karton III", "folio": "fol. 31r"},
                "physical_features": {
                    "document_form": "originál",
                    "autograph_signature": "ano",
                    "hands_count": 1,
                    "other_features": "velká pečeť Dvorské komory",
                },
                "photo_quality": {"readability": "dobrá", "issues": [], "note": ""},
            },
            "entities": {
                "document_date": {
                    "as_written": "den 30. Augusti 1628",
                    "normalized": "1628-08-30",
                    "meaning": "datum vydání závěrečné kvitance",
                    "quote": "Wien den 30. Augusti 1628.",
                    "uncertain": False,
                },
                "place_of_issue": {
                    "name_as_written": "Wien",
                    "name_modern": "Vídeň",
                    "role": "místo vydání",
                    "quote": "Wien den 30. Augusti 1628.",
                    "uncertain": False,
                },
                "persons": [
                    {
                        "name_as_written": "Heinrich von Stein",
                        "name_normalized": "Heinrich von Stein",
                        "role": "pisatel",
                        "title_or_function": "císařský komisař",
                        "quote": "und Heinrich von Stein quittieren",
                        "uncertain": False,
                    },
                    {
                        "name_as_written": "Mateo de Rojas",
                        "name_normalized": "Mateo de Rojas",
                        "role": "adresát",
                        "title_or_function": "kupec",
                        "quote": "Mateo de Rojas, Clara de Mendoza",
                        "uncertain": False,
                    },
                    {
                        "name_as_written": "Clara de Mendoza",
                        "name_normalized": "Clara de Mendoza",
                        "role": "adresát",
                        "title_or_function": "ručitelka",
                        "quote": "Clara de Mendoza und Jan Novotný",
                        "uncertain": False,
                    },
                    {
                        "name_as_written": "Jan Novotný",
                        "name_normalized": "Jan Novotný",
                        "role": "adresát",
                        "title_or_function": "purkmistr",
                        "quote": "und Jan Novotný",
                        "uncertain": False,
                    },
                ],
                "places": [
                    {"name_as_written": "Wien", "name_modern": "Vídeň", "role": "místo vydání", "quote": "Wien den 30. Augusti 1628.", "uncertain": False}
                ],
                "organizations": [
                    {
                        "name_as_written": "Hofkammer in Wien",
                        "name_normalized": "Dvorská komora ve Vídni",
                        "quote": "Die Hofkammer in Wien",
                    }
                ],
                "dates_mentioned": [],
                "amounts": [
                    {
                        "as_written": "1200 reales",
                        "value": 1200.0,
                        "currency": "reálů",
                        "meaning": "vyrovnaný sevillský účet",
                        "quote": "über 1200 reales",
                        "uncertain": False,
                    },
                    {
                        "as_written": "350 Taler",
                        "value": 350.0,
                        "currency": "tolarů",
                        "meaning": "vyrovnaný celní účet",
                        "quote": "und 350 Taler",
                        "uncertain": False,
                    },
                ],
                "topics": ["kvitance", "vyrovnání", "účetnictví"],
                "relations": [
                    {
                        "subject": "Dvorská komora ve Vídni",
                        "subject_type": "organization",
                        "predicate": "potvrzuje vyrovnání pro",
                        "object": "Mateo de Rojas",
                        "object_type": "person",
                        "quote": "Die Hofkammer in Wien und Heinrich von Stein quittieren Mateo de Rojas",
                        "uncertain": False,
                    },
                    {
                        "subject": "Heinrich von Stein",
                        "subject_type": "person",
                        "predicate": "potvrzuje vyrovnání pro",
                        "object": "Jan Novotný",
                        "object_type": "person",
                        "quote": "quittieren Mateo de Rojas, Clara de Mendoza und Jan Novotný",
                        "uncertain": False,
                    },
                ],
            },
        },
    ]


def _pick_passages(db_path: Path, images: list[str]) -> list[dict]:
    """Vybere z korpus.db reálné pasáže (corrected_transcription) pro předpočítané RAG odpovědi."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        passages = []
        for idx, image in enumerate(images):
            row = conn.execute(
                """
                SELECT id, image, chunk_kind, line_start, line_end, text
                FROM chunks
                WHERE image = ? AND chunk_kind = 'transcription'
                ORDER BY chunk_index ASC
                LIMIT 1
                """,
                (image,),
            ).fetchone()
            if row is not None:
                passages.append(
                    {
                        "chunk_id": int(row["id"]),
                        "image": str(row["image"]),
                        "chunk_kind": str(row["chunk_kind"]),
                        "line_start": row["line_start"],
                        "line_end": row["line_end"],
                        "text": str(row["text"]),
                        "score": round(0.96 - idx * 0.03, 2),
                        "graph_links": [],
                    }
                )
        return passages
    finally:
        conn.close()


def _build_precomputed_rag(db_path: Path) -> list[dict]:
    """Sestaví předpočítané ukázkové RAG odpovědi s citacemi na řádky demo listin."""
    specs = [
        {
            "question": "Kdo a kolik dluží za sůl v Kocourkově?",
            "keywords": ["kocourkov", "sul", "soli", "dluz", "250", "becek"],
            "images": ["03_kocourkov_stvrzenka_1624.svg", "06_kocourkov_vyrovnani_1627.svg"],
            "answer": (
                "Podle stvrzenky z 12. 3. 1624 převzal purkmistr Jan Nowotny od Solního úřadu 20 beček soli "
                "v hodnotě 250 zlatých rýnských [03_kocourkov_stvrzenka_1624.svg:ř.2-3]. "
                "Dluh měla obec Kocourkov uhradit do svatého Václava 1624 [03_kocourkov_stvrzenka_1624.svg:ř.4-5]. "
                "Ze smírčího zápisu z 19. 4. 1627 pak vyplývá, že tento dluh 250 zl. r. Solnímu úřadu "
                "byl nakonec splacen pomocí půjčky od paní Kateřiny Bílkové z Prahy [06_kocourkov_vyrovnani_1627.svg:ř.3-4]."
            ),
        },
        {
            "question": "Jaké částky v reálech se zmiňují v sevillských listinách?",
            "keywords": ["real", "sevilla", "sevill", "1200", "450", "mendoza", "rojas"],
            "images": ["01_sevillsky_dluh_1622.svg", "05_sevillska_upominka_1626.svg", "07_videnske_kvitance_1628.svg"],
            "answer": (
                "V sevillském dlužním úpisu z 14. 5. 1622 potvrzuje kupec Don Mateo de Rojas přijetí "
                "1 200 reálů od Kupecké komory v Seville na výpravu koření a stříbra do Vídně a Prahy "
                "[01_sevillsky_dluh_1622.svg:ř.2-4]. "
                "V pozdější upomínce z 3. 11. 1626 žádá ručitelka Doña Clara de Mendoza o úhradu "
                "nesplaceného zbytku 450 reálů z účtu roku 1622 [05_sevillska_upominka_1626.svg:ř.2-4]. "
                "Celý účet na 1 200 reálů byl vyrovnán závěrečnou kvitancí ve Vídni dne 30. 8. 1628 "
                "[07_videnske_kvitance_1628.svg:ř.3-5]."
            ),
        },
        {
            "question": "Jaká je role Heinricha von Steina mezi Vídní, Seville a Prahou?",
            "keywords": ["heinrich", "stein", "viden", "vidni", "komisar", "clo", "tolar"],
            "images": ["02_vidensky_pruvodni_list_1623.svg", "01_sevillsky_dluh_1622.svg", "07_videnske_kvitance_1628.svg"],
            "answer": (
                "Heinrich von Stein vystupuje jako císařský komisař ve Vídni. Již v květnu 1622 se s ním "
                "domlouvá sevillský kupec Don Mateo de Rojas na výpravě zboží [01_sevillsky_dluh_1622.svg:ř.5-6]. "
                "V září 1623 vydává Stein ve Vídni průvodní list pro zásilku soli a mědi do Prahy a Kocourkova "
                "se clem 350 tolarů pro Dvorskou komoru [02_vidensky_pruvodni_list_1623.svg:ř.2-5]. "
                "V srpnu 1628 pak spolu s Dvorskou komorou potvrzuje úplné vyrovnání všech účtů "
                "[07_videnske_kvitance_1628.svg:ř.2-5]."
            ),
        },
        {
            "question": "Kdo je Kateřina Bílková a jaké transakce se jí týkají?",
            "keywords": ["katerina", "bilkova", "bilkove", "sklad", "600", "pujck"],
            "images": ["04_prazska_smlouva_1625.svg", "06_kocourkov_vyrovnani_1627.svg"],
            "answer": (
                "Kateřina Bílková je měšťanka v Praze, která dne 21. 6. 1625 prodala Johannu Neumanovi "
                "a obci Kocourkov svůj podíl na solném skladu za 600 zlatých rýnských se souhlasem Solního úřadu "
                "[04_prazska_smlouva_1625.svg:ř.2-4]. "
                "V dubnu 1627 navíc poskytla půjčku, díky níž obec Kocourkov splatila dluh 250 zl. r. Solnímu úřadu "
                "[06_kocourkov_vyrovnani_1627.svg:ř.3-4]."
            ),
        },
    ]

    entries = []
    for spec in specs:
        passages = _pick_passages(db_path, spec["images"])
        citations = [
            {"image": p["image"], "line_start": p["line_start"] or 1, "line_end": p["line_end"] or 1}
            for p in passages
        ]
        entries.append(
            {
                "question": spec["question"],
                "keywords": spec["keywords"],
                "answer": spec["answer"],
                "citations": citations,
                "passages": passages,
                "model": "demo-precomputed",
                "used_embeddings": True,
                "demo_precomputed": True,
            }
        )
    return entries


def build_demo(demo_dir: Path = DEFAULT_DEMO_DIR) -> dict:
    """Vygeneruje kompletní demo složku (inbox/*.svg, hotovo/*.json, korpus.db, demo_rag.json)."""
    inbox_dir = demo_dir / "inbox"
    hotovo_dir = demo_dir / "hotovo"
    if demo_dir.exists():
        shutil.rmtree(demo_dir)
    inbox_dir.mkdir(parents=True, exist_ok=True)
    hotovo_dir.mkdir(parents=True, exist_ok=True)

    docs = _demo_documents()
    for doc in docs:
        # Validace proti Pydantic schématům projektu
        analysis = struktura.PageAnalysis.model_validate(doc["analysis"])
        entities = struktura.TextEntities.model_validate(doc["entities"])

        lines = analysis.corrected_transcription.splitlines()
        svg_content = _render_manuscript_svg(
            image_name=doc["image"],
            title=doc["svg_title"],
            date_label=entities.document_date.as_written or entities.document_date.normalized,
            language=analysis.language,
            script=analysis.script,
            folio=analysis.visible_archival_data.folio,
            lines=lines,
            seal_label=doc["svg_seal"],
        )
        (inbox_dir / doc["image"]).write_text(svg_content, encoding="utf-8")

        record = {
            "image": doc["image"],
            "processed": "2026-12-17",
            "gemini_model": "demo-synthetic",
            "claude_model": "demo-synthetic",
            "entity_model": "demo-synthetic",
            "prompt_version": "demo-v1",
            "language_hint": doc["language_hint"],
            "context": doc["context"],
            "gemini_transcription": doc["gemini_transcription"],
            "usage": [],
            "analysis": analysis.model_dump(),
            "entities": entities.model_dump(),
        }
        stem = Path(doc["image"]).stem
        rejstrik.atomic_write_text(
            hotovo_dir / f"{stem}.json",
            json.dumps(record, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    # Výchozí prázdný aliasy.json a svazky.json (v demu běží auto seskupení 2stránkové upomínky)
    korpus.save_aliases(hotovo_dir, korpus._empty_aliases())
    korpus.save_bundles(hotovo_dir, korpus._empty_bundles())
    db_path = hotovo_dir / korpus.DB_FILENAME
    corpus_stats = korpus.build_corpus(hotovo_dir, db_path=db_path)

    rag_entries = _build_precomputed_rag(db_path)
    rejstrik.atomic_write_text(
        hotovo_dir / "demo_rag.json",
        json.dumps(rag_entries, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # Vygeneruje i statické HTML (s demo příznakem)
    records = prohlizec.load_records(hotovo_dir, inbox_dir)
    demo_auth_cfg = {
        "mode": "none",
        "demo": True,
        "demo_questions": [e["question"] for e in rag_entries],
    }
    rejstrik.atomic_write_text(
        hotovo_dir / "prohlizec.html",
        prohlizec.render_page(records, auth_config=demo_auth_cfg),
        encoding="utf-8",
    )

    return {
        "documents": len(docs),
        "corpus": corpus_stats,
        "rag_questions": len(rag_entries),
        "demo_dir": str(demo_dir),
    }


def main() -> int:
    stats = build_demo()
    print(
        f"✓ Demo vygenerováno do {stats['demo_dir']} "
        f"({stats['documents']} listin, {stats['rag_questions']} RAG dotazů, "
        f"{stats['corpus']['edges']} hran grafu)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
