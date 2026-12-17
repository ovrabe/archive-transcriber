"""Čitelná podoba výsledku: z uloženého záznamu strany (JSON) sestaví Markdown.

Markdown je jen pohled na data. Zdrojem je JSON, takže se .md dá kdykoli vygenerovat znovu bez placení API.
Spuštění pro přegenerování všech .md:  python export_md.py
"""
import argparse
import sys
from pathlib import Path

import rejstrik

PROJECT_DIR = Path(__file__).parent


def _uncertain(item: dict) -> str:
    # Značku [?] přidáme jen tam, kde ji zápis nemá už sám.
    written = item.get("name_as_written", item.get("as_written", ""))
    return " [?]" if item.get("uncertain") and "[?]" not in written else ""


def _date(date: dict) -> str:
    if not date.get("as_written"):
        return "neuvedeno"
    return f"{date['as_written']} ({date.get('normalized') or '?'}){_uncertain(date)}"


def _place(place: dict) -> str:
    if not place.get("name_as_written"):
        return "neuvedeno"
    modern = f" → {place['name_modern']}" if place.get("name_modern") else ""
    return f"{place['name_as_written']}{modern}{_uncertain(place)}"


def _table(header: list, rows: list) -> str:
    if not rows:
        return "žádné\n"
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for row in rows:
        # Svislá čára by rozbila tabulku, nový řádek taky.
        cells = [str(cell if cell not in (None, "") else "—").replace("|", "/").replace("\n", " ") for cell in row]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def render(record: dict) -> str:
    analysis = record["analysis"]
    entities = record["entities"]
    archival = analysis["visible_archival_data"]
    physical = analysis["physical_features"]
    quality = analysis["photo_quality"]
    usage = "; ".join(f"{u['model']}: {u['cost_usd']:.4f} USD" if u.get("cost_usd") is not None
                      else f"{u['model']}: cena neznámá" for u in record["usage"])

    parts = [
        f"# {record['image']}\n",
        f"- **Typ listiny:** {analysis['document_type']}",
        f"- **Datum:** {_date(entities['document_date'])}",
        f"- **Místo vydání:** {_place(entities['place_of_issue'])}",
        f"- **Jazyk a písmo:** {analysis['language']}, {analysis['script']}",
        f"- **Rozsah na stránce:** {analysis['continuity']}",
        f"- **Témata:** {', '.join(entities['topics']) or '—'}",
        f"- **Archivní údaje na fotce:** razítko {archival.get('archive_stamp') or '—'}, "
        f"signatura {archival.get('call_number') or '—'}, folio {archival.get('folio') or '—'}",
        f"- **Kvalita fotky:** {quality['readability']}"
        + (f" ({', '.join(quality['issues'])})" if quality["issues"] else "")
        + (f" – {quality['note']}" if quality.get("note") else ""),
        f"- **Zpracováno:** {record['processed']}, {record['gemini_model']} + {record['claude_model']} "
        f"+ {record['entity_model']}, "
        f"prompty {record['prompt_version']}",
        f"- **Spotřeba:** {usage}\n",
        f"## Regest\n\n{analysis['summary_cs'] or '*(přeskočeno v režimu --jen-prepis)*'}\n",
        f"## Opravený doslovný přepis\n\n```\n{analysis['corrected_transcription']}\n```\n",
        f"## Rozepsaná verze\n\n```\n{analysis['expanded_transcription']}\n```\n",
        f"## Překlad do češtiny\n\n{analysis['translation_cs'] or '*(přeskočeno v režimu --jen-prepis)*'}\n",
        "## Sporná místa\n",
        _table(["řádek", "Gemini", "Claude", "proč"],
               [[d["line"], d["gemini_reading"], d["claude_reading"], d["reason"]]
                for d in analysis["disputed_readings"]]),
        "## Osoby\n",
        _table(["v listině", "rejstříková podoba", "role", "titul / funkce", "citace"],
               [[p["name_as_written"] + _uncertain(p), p["name_normalized"], p["role"],
                 p.get("title_or_function"), p["quote"]] for p in entities["persons"]]),
        "## Místa\n",
        _table(["v listině", "dnes", "role", "citace"],
               [[p["name_as_written"] + _uncertain(p), p.get("name_modern"), p["role"], p["quote"]]
                for p in entities["places"]]),
        "## Instituce\n",
        _table(["v listině", "sjednoceně", "citace"],
               [[o["name_as_written"], o["name_normalized"], o["quote"]] for o in entities["organizations"]]),
        "## Zmíněná data\n",
        _table(["v listině", "ISO", "význam", "citace"],
               [[d["as_written"] + _uncertain(d), d.get("normalized"), d["meaning"], d["quote"]]
                for d in entities["dates_mentioned"]]),
        "## Částky\n",
        _table(["v listině", "hodnota", "měna", "význam", "citace"],
               [[a["as_written"] + _uncertain(a), a.get("value"), a.get("currency"), a["meaning"], a["quote"]]
                for a in entities["amounts"]]),
        "## Vztahy\n",
        _table(["podmět", "vztah", "předmět", "citace"],
               [[r["subject"],
                 r["predicate"] + (" [?]" if r.get("uncertain") and "[?]" not in r["predicate"] else ""),
                 r["object"], r["quote"]]
                for r in (entities.get("relations") or [])]),
        "## Fyzické a diplomatické znaky\n",
        _table(["znak", "hodnota"],
               [["forma", physical["document_form"]],
                ["vlastnoruční podpis", physical["autograph_signature"]],
                ["počet rukou", physical["hands_count"] or "nelze určit"],
                ["pečeť, marginálie, poznámky, škrty", physical["other_features"]]]),
        f"## Surový přepis (Gemini)\n\n```\n{record['gemini_transcription']}\n```",
    ]
    return "\n".join(parts) + "\n"


def main(argv: list = None) -> int:
    parser = argparse.ArgumentParser(description="Přegeneruje .md soubory ze všech .json v hotovo/.")
    parser.add_argument("--vystup", type=Path, default=PROJECT_DIR / "hotovo", help="složka s výsledky .json")
    args = parser.parse_args(argv)

    if not args.vystup.is_dir():
        print(f"Složka {args.vystup} neexistuje – nejdřív spusť prepis.py.")
        return 1
    records = rejstrik.load_records(args.vystup)
    for record in records:
        stem = Path(record["image"]).stem
        rejstrik.atomic_write_text(args.vystup / f"{stem}.md", render(record), encoding="utf-8")
    print(f"✓ přegenerováno {len(records)} .md souborů v {args.vystup}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
