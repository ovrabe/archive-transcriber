"""Prohlížeč výsledků: ze všech .json v hotovo/ vygeneruje jednu stránku hotovo/prohlizec.html.

Stránka se otevře dvojklikem v prohlížeči, funguje bez internetu a nic nikam neposílá.
V režimu --web spustí lokální HTTP server s JSON API nad databází korpus.db (fulltext, síť vztahů, časová osa, aliasy).
Fotky do ní nekopírujeme, jen na ně odkazuje (relativní cestou do inbox/).
Spuštění:  python prohlizec.py [--web]
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
import threading
import webbrowser
from contextlib import nullcontext
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from dotenv import load_dotenv

import export_docx
import korpus
import modely
import rag
import rejstrik

PROJECT_DIR = Path(__file__).parent
TEMPLATE_PATH = PROJECT_DIR / "sablony" / "prohlizec.html"
GRAPH_LIB_PATH = PROJECT_DIR / "sablony" / "graph_lib.js"
MAX_API_BODY_BYTES = 65536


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


def _resolve_display_photo(inbox_dir: Path, output_dir: Path, image_name: str) -> Path | None:
    """Najde obrázek v inbox/ nebo jeho předvygenerovaný JPEG náhled (<název>.jpg)."""
    photo = _safe_photo_path(inbox_dir, image_name)
    if photo is not None and photo.is_file():
        return _heic_preview(photo, output_dir) if photo.suffix.lower() in (".heic", ".heif") else photo
    jpg_preview = _safe_photo_path(inbox_dir, f"{image_name}.jpg")
    if jpg_preview is not None and jpg_preview.is_file():
        return jpg_preview
    return None


def load_records(output_dir: Path, inbox_dir: Path) -> list:
    records = rejstrik.load_records(output_dir)
    for record in records:
        display_photo = _resolve_display_photo(inbox_dir, output_dir, str(record.get("image", "")))
        if display_photo is not None:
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
    graph_lib = GRAPH_LIB_PATH.read_text(encoding="utf-8")
    return (
        TEMPLATE_PATH.read_text(encoding="utf-8")
        .replace("/*__GRAPH_LIB__*/", graph_lib)
        .replace("__DATA__", data)
    )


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


def _parse_int_param(params: dict, name: str, default: int | None = None) -> int | None:
    raw = (params.get(name) or [""])[0].strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Neplatný číselný parametr '{name}': {raw}") from exc


def _parse_csv_param(params: dict, name: str) -> tuple[str, ...] | None:
    raw = (params.get(name) or [""])[0].strip()
    if not raw:
        return None
    values = tuple(part.strip() for part in raw.split(",") if part.strip())
    return values or None


class _QuietHandler(SimpleHTTPRequestHandler):
    def __init__(
        self,
        *args,
        output_dir: Path | None = None,
        db_path: Path | None = None,
        db_lock: threading.Lock | None = None,
        allowed_roots: tuple[Path, ...] = (),
        viewer_rel: str = "",
        **kwargs,
    ):
        self.output_dir = output_dir
        self.db_path = db_path
        self.db_lock = db_lock
        self.allowed_roots = allowed_roots
        self.viewer_rel = viewer_rel
        super().__init__(*args, **kwargs)

    def log_message(self, format, *args):
        pass

    def _is_allowed_static_file(self, target: Path) -> bool:
        try:
            resolved = target.resolve()
        except OSError:
            return False
        if not resolved.is_file():
            return False
        return any(resolved.is_relative_to(root) for root in self.allowed_roots)

    def _guard_static_request(self) -> bool:
        parsed = urlsplit(self.path)
        if parsed.path == "/" and self.viewer_rel:
            self.send_response(302)
            self.send_header("Location", f"/{self.viewer_rel}")
            self.end_headers()
            return False
        local_path = Path(self.translate_path(self.path))
        if not self._is_allowed_static_file(local_path):
            self.send_error(403, "Pristup odepren")
            return False
        return True

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_docx(self, params: dict) -> None:
        assert self.output_dir is not None
        records = rejstrik.load_records(self.output_dir)
        image_filter = (params.get("image") or [""])[0].strip()
        filename = "archivni_listiny.docx"
        if image_filter:
            records = [r for r in records if r.get("image") == image_filter]
            ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(image_filter).stem).strip("._") or "listina"
            filename = f"{ascii_stem}.docx"
        if not records:
            self._send_json(404, {"error": "Žádný záznam pro export do Wordu."})
            return
        buf = io.BytesIO()
        export_docx.render_docx(records).save(buf)
        data = buf.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_HEAD(self):
        parsed = urlsplit(self.path)
        if parsed.path.startswith("/api/"):
            self._send_json(405, {"error": "Použij GET nebo POST."})
            return
        if self._guard_static_request():
            super().do_HEAD()

    def do_GET(self):
        parsed = urlsplit(self.path)
        if not parsed.path.startswith("/api/"):
            if self._guard_static_request():
                super().do_GET()
            return
        if self.output_dir is None or self.db_path is None:
            self._send_json(503, {"error": "Korpusové API není inicializované."})
            return

        params = parse_qs(parsed.query)
        try:
            if parsed.path == "/api/export.docx":
                self._send_docx(params)
                return
            if parsed.path == "/api/search":
                payload = korpus.search_corpus(
                    self.db_path,
                    query=(params.get("q") or [""])[0],
                    lang=(params.get("lang") or [""])[0],
                    doc_type=(params.get("type") or [""])[0],
                    year_from=_parse_int_param(params, "year_from"),
                    year_to=_parse_int_param(params, "year_to"),
                    limit=_parse_int_param(params, "limit", 100) or 100,
                )
                self._send_json(200, payload)
            elif parsed.path == "/api/graph":
                payload = korpus.get_graph(
                    self.db_path,
                    lang=(params.get("lang") or [""])[0],
                    year_from=_parse_int_param(params, "year_from"),
                    year_to=_parse_int_param(params, "year_to"),
                    types=_parse_csv_param(params, "types"),
                    relations=_parse_csv_param(params, "relations"),
                    predicate=(params.get("predicate") or [""])[0],
                    min_weight=_parse_int_param(params, "min_weight", 1) or 1,
                    query=(params.get("q") or [""])[0],
                    limit_edges=_parse_int_param(params, "limit_edges", 300) or 300,
                )
                self._send_json(200, payload)
            elif parsed.path == "/api/timeline":
                payload = korpus.get_timeline(
                    self.db_path,
                    lang=(params.get("lang") or [""])[0],
                    year_from=_parse_int_param(params, "year_from"),
                    year_to=_parse_int_param(params, "year_to"),
                    currency=(params.get("currency") or [""])[0],
                )
                self._send_json(200, payload)
            elif parsed.path == "/api/aliases":
                aliases = korpus.load_aliases(self.output_dir)
                self._send_json(200, {t: aliases[t] for t in korpus.ENTITY_TYPES})
            else:
                self._send_json(404, {"error": "Neznámý endpoint."})
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})

    def do_POST(self):
        parsed = urlsplit(self.path)
        if parsed.path not in ("/api/alias", "/api/ask"):
            self._send_json(404, {"error": "Neznámý endpoint."})
            return
        if self.output_dir is None or self.db_path is None:
            self._send_json(503, {"error": "Korpusové API není inicializované."})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"error": "Neplatná hlavička Content-Length."})
            return
        if length <= 0 or length > MAX_API_BODY_BYTES:
            self._send_json(400, {"error": "Neplatná velikost požadavku."})
            return

        try:
            raw_body = self.rfile.read(length).decode("utf-8")
            body = json.loads(raw_body)
            if not isinstance(body, dict):
                raise ValueError("Tělo požadavku musí být JSON objekt.")

            lock_ctx = self.db_lock if self.db_lock is not None else nullcontext()
            if parsed.path == "/api/alias":
                entity_type = str(body.get("entity_type") or body.get("type") or "")
                sources = body.get("sources")
                if sources is None and "source" in body:
                    sources = [body["source"]]
                if not isinstance(sources, list):
                    raise ValueError("Pole 'sources' musí být seznam názvů.")
                target = str(body.get("target") or "")

                with lock_ctx:
                    result = korpus.add_alias(
                        self.output_dir,
                        entity_type=entity_type,
                        sources=[str(s) for s in sources],
                        target=target,
                        db_path=self.db_path,
                    )
                self._send_json(200, result)
                return

            # POST /api/ask
            question = str(body.get("question") or body.get("q") or "")
            lang = str(body.get("lang") or "")
            doc_type = str(body.get("doc_type") or body.get("type") or "")
            raw_yf = body.get("year_from")
            raw_yt = body.get("year_to")
            year_from = int(raw_yf) if raw_yf not in (None, "") else None
            year_to = int(raw_yt) if raw_yt not in (None, "") else None
            top_k = int(body.get("top_k") or 8)

            with lock_ctx:
                result = rag.ask_archive(
                    self.db_path,
                    question,
                    lang=lang,
                    doc_type=doc_type,
                    year_from=year_from,
                    year_to=year_to,
                    top_k=top_k,
                )
            self._send_json(200, result)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            self._send_json(400, {"error": f"Neplatný JSON: {exc}"})
        except (ValueError, TypeError) as exc:
            self._send_json(400, {"error": str(exc)})
        except modely.QuotaExhausted as exc:
            self._send_json(429, {"error": str(exc)})
        except Exception as exc:
            self._send_json(503, {"error": f"Chyba RAG dotazu: {exc}"})


def create_web_server(
    output_dir: Path,
    inbox_dir: Path,
    port: int = 8765,
    host: str = "127.0.0.1",
) -> tuple[ThreadingHTTPServer, str]:
    """Sestaví korpus.db a vytvoří lokální HTTP server s JSON API."""
    load_dotenv()
    out_resolved = output_dir.resolve()
    inbox_resolved = inbox_dir.resolve()
    db_path = out_resolved / korpus.DB_FILENAME
    korpus.build_corpus(out_resolved, db_path=db_path)

    root, page_rel = _web_root_and_rel(output_dir, inbox_dir)
    db_lock = threading.Lock()
    handler = partial(
        _QuietHandler,
        directory=str(root),
        output_dir=out_resolved,
        db_path=db_path,
        db_lock=db_lock,
        allowed_roots=(out_resolved, inbox_resolved),
        viewer_rel=page_rel,
    )
    server = ThreadingHTTPServer((host, port), handler)
    actual_port = server.server_address[1]
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{display_host}:{actual_port}/{page_rel}"
    return server, url


def serve_viewer(
    output_dir: Path,
    inbox_dir: Path,
    port: int = 8765,
    open_browser: bool = True,
    host: str = "127.0.0.1",
) -> None:
    """Spustí lokální HTTP server pro prohlížeč tak, aby fungovaly i obrázky v inbox/ a JSON API."""
    server, url = create_web_server(output_dir, inbox_dir, port=port, host=host)
    bind_note = f" (naslouchá na {host})" if host != "127.0.0.1" else ""
    print(f"Webový prohlížeč běží na: {url}{bind_note}  (ukončíš přes Ctrl+C)", flush=True)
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
    parser.add_argument("--host", default="127.0.0.1", help="adresa pro --web (výchozí 127.0.0.1, pro síť 0.0.0.0)")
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
        serve_viewer(args.vystup, args.inbox, port=args.port, open_browser=not args.neotvirej, host=args.host)
    return 0


if __name__ == "__main__":
    sys.exit(main())
