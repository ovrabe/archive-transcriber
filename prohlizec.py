"""Prohlížeč výsledků: ze všech .json v hotovo/ vygeneruje jednu stránku hotovo/prohlizec.html.

Stránka se otevře dvojklikem v prohlížeči, funguje bez internetu a nic nikam neposílá.
Fotky do ní nekopírujeme, jen na ně odkazuje (relativní cestou do inbox/).
Spuštění:  python prohlizec.py
"""
import argparse
import json
import os
import sys
from pathlib import Path
from urllib.parse import quote

import modely

PROJECT_DIR = Path(__file__).parent
TEMPLATE_PATH = PROJECT_DIR / "sablony" / "prohlizec.html"


def _heic_preview(photo: Path, output_dir: Path) -> Path:
    """Prohlížeče mimo Safari neumí HEIC zobrazit přímo, proto do výstupu uložíme JPEG náhled."""
    preview_dir = output_dir / "_nahledy"
    preview_dir.mkdir(exist_ok=True)
    preview = preview_dir / f"{photo.name}.jpg"
    if not preview.exists() or preview.stat().st_mtime < photo.stat().st_mtime:
        preview.write_bytes(modely.resize_to_jpeg(photo))
    return preview


def load_records(output_dir: Path, inbox_dir: Path) -> list:
    records = []
    for record_path in sorted(output_dir.glob("*.json")):
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
            record["analysis"], record["entities"]  # záznam starého či cizího tvaru přeskočíme
        except (json.JSONDecodeError, KeyError, TypeError):
            print(f"– {record_path.name}: není záznam strany, přeskakuji")
            continue
        photo = inbox_dir / record["image"]
        if photo.exists():
            display_photo = _heic_preview(photo, output_dir) if photo.suffix.lower() in (".heic", ".heif") else photo
            # Cesta relativně k výstupní složce, aby stránka fungovala i po přesunutí celého projektu.
            record["photo_url"] = quote(os.path.relpath(display_photo, output_dir))
        else:
            record["photo_url"] = ""
        records.append(record)
    return records


def render_page(records: list) -> str:
    data = json.dumps(records, ensure_ascii=False)
    # Text listiny by mohl obsahovat "</script>" nebo "<!--" a rozbít blok s daty. Znak < se v JSONu
    # vyskytuje jen uvnitř textů, takže ho můžeme všude zapsat jako \u003c – JSON to přečte stejně.
    data = data.replace("<", "\\u003c")
    return TEMPLATE_PATH.read_text(encoding="utf-8").replace("__DATA__", data)


def main(argv: list = None) -> int:
    parser = argparse.ArgumentParser(description="Vygeneruje prohlížeč výsledků hotovo/prohlizec.html.")
    parser.add_argument("--inbox", type=Path, default=PROJECT_DIR / "inbox", help="složka s fotkami")
    parser.add_argument("--vystup", type=Path, default=PROJECT_DIR / "hotovo", help="složka s výsledky .json")
    args = parser.parse_args(argv)

    if not args.vystup.is_dir():
        print(f"Složka {args.vystup} neexistuje – nejdřív spusť prepis.py.")
        return 1
    records = load_records(args.vystup, args.inbox)
    page_path = args.vystup / "prohlizec.html"
    page_path.write_text(render_page(records), encoding="utf-8")
    missing_photos = sum(1 for record in records if not record["photo_url"])
    print(f"✓ {page_path} ({len(records)} stran)"
          + (f", u {missing_photos} chybí fotka v {args.inbox.name}/" if missing_photos else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
