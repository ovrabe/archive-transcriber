"""Souhrnný rejstřík zpracovaných stran: ze všech .json v hotovo/ sestaví hotovo/index.csv.

Tabulka se hodí do Excelu nebo pro rychlé filtrování osob, dat, míst a témat napříč fondem.
Spuštění:  python rejstrik.py
"""
import argparse
import csv
import io
import json
import os
import sys
import tempfile
from pathlib import Path

import naklady

PROJECT_DIR = Path(__file__).parent
NON_RECORD_JSON = {"aliasy.json", "svazky.json", "demo_rag.json"}

CSV_HEADER = [
    "soubor",
    "datum_iso",
    "datum_v_listine",
    "datum_nejiste",
    "misto_vydani",
    "misto_dnes",
    "typ_listiny",
    "jazyk",
    "pismo",
    "rozsah",
    "signatura",
    "folio",
    "pisatel",
    "adresat",
    "osoby",
    "mista",
    "instituce",
    "temata",
    "regest",
    "spornych_mist",
    "citelnost",
    "znovu_vyfotit",
    "zpracovano",
]


def load_records(output_dir: Path) -> list[dict]:
    """Načte všechny platné JSON záznamy stran ze složky output_dir; cizí či rozbité přeskočí."""
    records = []
    for record_path in sorted(output_dir.glob("*.json")):
        if record_path.name.startswith("_") or record_path.name in NON_RECORD_JSON:
            continue
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
            record["analysis"], record["entities"]
        except (json.JSONDecodeError, KeyError, TypeError):
            print(f"– {record_path.name}: není záznam strany, přeskakuji")
            continue
        records.append(record)
    return records


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Zapíše text přes dočasný soubor ve stejné složce, aby přerušení nenechalo rozbitý soubor."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as handle:
            handle.write(content)
        tmp_path.replace(path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
def _clean(value) -> str:
    return " ".join(str(value or "").split())


def _join(items) -> str:
    return "; ".join(_clean(item) for item in items if _clean(item))


def _person_label(person: dict) -> str:
    return person.get("name_normalized") or person.get("name_as_written", "")


def _needs_retake(quality: dict) -> str:
    if quality.get("readability") != "dobrá" or "uříznutý text" in quality.get("issues", []):
        return "ano"
    return "ne"


def record_to_row(record: dict) -> list:
    """Převede jeden JSON záznam strany na řádek tabulky index.csv."""
    analysis = record["analysis"]
    entities = record["entities"]
    doc_date = entities["document_date"]
    issue_place = entities["place_of_issue"]
    archival = analysis["visible_archival_data"]
    quality = analysis["photo_quality"]
    persons = entities["persons"]

    row = [
        record["image"],
        _clean(doc_date.get("normalized")),
        _clean(doc_date.get("as_written")),
        "ano" if doc_date.get("uncertain") else "",
        _clean(issue_place.get("name_as_written")),
        _clean(issue_place.get("name_modern")),
        _clean(analysis.get("document_type")),
        _clean(analysis.get("language")),
        _clean(analysis.get("script")),
        _clean(analysis.get("continuity")),
        _clean(archival.get("call_number")),
        _clean(archival.get("folio")),
        _join(_person_label(p) for p in persons if p.get("role") == "pisatel"),
        _join(_person_label(p) for p in persons if p.get("role") == "adresát"),
        _join(_person_label(p) for p in persons),
        _join(p.get("name_modern") or p.get("name_as_written", "") for p in entities["places"]),
        _join(o.get("name_normalized") or o.get("name_as_written", "") for o in entities["organizations"]),
        _join(entities["topics"]),
        _clean(analysis.get("summary_cs")),
        len(analysis.get("disputed_readings", [])),
        _clean(quality.get("readability")),
        _needs_retake(quality),
        _clean(record.get("processed")),
    ]
    return [cell if isinstance(cell, int) else naklady.safe_csv_cell(cell) for cell in row]


def write_index(output_dir: Path) -> tuple[Path, int]:
    """Zapíše seřazený rejstřík index.csv ze všech záznamů v output_dir (chronologicky, bez data na konec)."""
    records = load_records(output_dir)
    records.sort(key=lambda r: (r["entities"]["document_date"].get("normalized") or "9999", r["image"]))
    index_path = output_dir / "index.csv"
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(CSV_HEADER)
    for record in records:
        writer.writerow(record_to_row(record))
    # UTF-8 s BOM, aby Excel na Windows i macOS správně načetl českou diakritiku.
    atomic_write_text(index_path, buf.getvalue(), encoding="utf-8-sig")
    return index_path, len(records)


def main(argv: list = None) -> int:
    parser = argparse.ArgumentParser(description="Vygeneruje souhrnný rejstřík hotovo/index.csv.")
    parser.add_argument("--vystup", type=Path, default=PROJECT_DIR / "hotovo", help="složka s výsledky .json")
    args = parser.parse_args(argv)

    if not args.vystup.is_dir():
        print(f"Složka {args.vystup} neexistuje – nejdřív spusť prepis.py.")
        return 1
    index_path, count = write_index(args.vystup)
    print(f"✓ {index_path} ({count} stran)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
