"""Prohlížeč výsledků: ze všech .json v hotovo/ vygeneruje jednu stránku hotovo/prohlizec.html.

Stránka se otevře dvojklikem v prohlížeči, funguje bez internetu a nic nikam neposílá.
Fotky do ní nekopírujeme, jen na ně odkazuje (relativní cestou do inbox/).
Spuštění:  python prohlizec.py
"""
import argparse
import json
import os
import sys
import webbrowser
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import modely
import rejstrik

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


def _safe_photo_path(inbox_dir: Path, image_name: str):
    """Ochrana proti podvržené cestě mimo složku inbox/ (path traversal v JSONu)."""
    if not image_name:
        return None
    inbox_root = inbox_dir.resolve()
    candidate = (inbox_dir / image_name).resolve()
    if not candidate.is_relative_to(inbox_root) or candidate == inbox_root:
        return None
    return candidate


def load_records(output_dir: Path, inbox_dir: Path) -> list:
    records = rejstrik.load_records(output_dir)
    for record in records:
        photo = _safe_photo_path(inbox_dir, str(record.get("image", "")))
        if photo is not None and photo.exists():
            display_photo = _heic_preview(photo, output_dir) if photo.suffix.lower() in (".heic", ".heif") else photo
            # Cesta relativně k výstupní složce, aby stránka fungovala i po přesunutí celého projektu.
            record["photo_url"] = quote(os.path.relpath(display_photo.resolve(), output_dir.resolve()))
        else:
            record["photo_url"] = ""
    return records


def render_page(records: list) -> str:
    data = json.dumps(records, ensure_ascii=False)
    # Text listiny by mohl obsahovat "</script>" nebo "<!--" a rozbít blok s daty. Znak < se v JSONu
    # vyskytuje jen uvnitř textů, takže ho můžeme všude zapsat jako \u003c – JSON to přečte stejně.
    data = data.replace("<", "\\u003c")
    return TEMPLATE_PATH.read_text(encoding="utf-8").replace("__DATA__", data)


def write_viewer(output_dir: Path, inbox_dir: Path) -> tuple[Path, list]:
    records = load_records(output_dir, inbox_dir)
    page_path = output_dir / "prohlizec.html"
    rejstrik.atomic_write_text(page_path, render_page(records), encoding="utf-8")
    return page_path, records


def _web_root_and_rel(output_dir: Path, inbox_dir: Path) -> tuple[Path, str]:
    """Vrátí společný kořen pro lokální HTTP server a relativní cestu k prohlizec.html."""
    out_resolved = output_dir.resolve()
    inbox_resolved = inbox_dir.resolve()
    root = Path(os.path.commonpath([out_resolved, inbox_resolved]))
    page_rel = quote((out_resolved / "prohlizec.html").relative_to(root).as_posix())
    return root, page_rel


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


def serve_viewer(output_dir: Path, inbox_dir: Path, port: int = 8765, open_browser: bool = True) -> None:
    """Spustí lokální HTTP server pro prohlížeč tak, aby fungovaly i obrázky v inbox/."""
    root, page_rel = _web_root_and_rel(output_dir, inbox_dir)
    handler = partial(_QuietHandler, directory=str(root))
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/{page_rel}"
    print(f"Webový prohlížeč běží na: {url}  (ukončíš přes Ctrl+C)", flush=True)
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv: list = None) -> int:
    parser = argparse.ArgumentParser(description="Vygeneruje prohlížeč výsledků hotovo/prohlizec.html.")
    parser.add_argument("--inbox", type=Path, default=PROJECT_DIR / "inbox", help="složka s fotkami")
    parser.add_argument("--vystup", type=Path, default=PROJECT_DIR / "hotovo", help="složka s výsledky .json")
    parser.add_argument("--web", action="store_true", help="spustí lokální webový server a otevře prohlížeč")
    parser.add_argument("--port", type=int, default=8765, help="port pro --web (výchozí 8765, 0 = automatický)")
    parser.add_argument("--neotvirej", action="store_true", help="u --web jen vypíše URL a neotevře okno prohlížeče")
    args = parser.parse_args(argv)

    if not args.vystup.is_dir():
        print(f"Složka {args.vystup} neexistuje – nejdřív spusť prepis.py.")
        return 1
    page_path, records = write_viewer(args.vystup, args.inbox)
    missing_photos = sum(1 for record in records if not record["photo_url"])
    print(f"✓ {page_path} ({len(records)} stran)"
          + (f", u {missing_photos} chybí fotka v {args.inbox.name}/" if missing_photos else ""))
    if args.web:
        serve_viewer(args.vystup, args.inbox, port=args.port, open_browser=not args.neotvirej)
    return 0


if __name__ == "__main__":
    sys.exit(main())
