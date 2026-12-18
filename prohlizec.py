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
import shutil
import sqlite3
import sys
import tempfile
import threading
import webbrowser
from contextlib import nullcontext
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from dotenv import load_dotenv

import auth
import drive_store
import export_docx
import gcs_store
import korpus
import modely
import rag
import rejstrik

PROJECT_DIR = Path(__file__).parent
TEMPLATE_PATH = PROJECT_DIR / "sablony" / "prohlizec.html"
GRAPH_LIB_PATH = PROJECT_DIR / "sablony" / "graph_lib.js"
MAX_API_BODY_BYTES = 65536
DEFAULT_DEMO_ASK_DAILY_LIMIT = 20


def is_demo_mode(demo: bool | None = None) -> bool:
    """Vrátí True, pokud běží veřejná portfolio verze (DEMO=1)."""
    if demo is not None:
        return bool(demo)
    val = os.environ.get("DEMO", "").strip().lower()
    return val in ("1", "true", "yes", "on")


def _load_demo_rag(output_dir: Path) -> list[dict]:
    """Načte předpočítané RAG odpovědi z demo_rag.json (pokud existuje)."""
    path = output_dir / "demo_rag.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _match_demo_rag(entries: list[dict], question: str) -> dict | None:
    """Najde předpočítanou odpověď podle přesné shody nebo klíčových slov."""
    if not entries:
        return None
    q_fold = korpus.fold_text(question)
    for entry in entries:
        if korpus.fold_text(entry.get("question", "")) == q_fold:
            return dict(entry)
    best_entry = None
    best_score = 0
    for entry in entries:
        keywords = [korpus.fold_text(k) for k in (entry.get("keywords") or []) if k]
        hits = sum(1 for kw in keywords if kw in q_fold)
        if hits >= 2 and hits > best_score:
            best_score = hits
            best_entry = entry
    return dict(best_entry) if best_entry is not None else None


def _demo_fts_fallback(
    db_path: Path,
    question: str,
    *,
    lang: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    limit: int = 8,
) -> dict:
    """Bezplatná lokální FTS5 odpověď pro vlastní dotazy v DEMO=1 bez volání placených API."""
    clean_q = korpus.clean_text(question)
    search_res = korpus.search_corpus(
        db_path,
        query=clean_q,
        lang=lang,
        year_from=year_from,
        year_to=year_to,
        limit=limit,
    )
    results = search_res.get("results") or []
    if not results:
        return {
            "question": clean_q,
            "answer": (
                "V ukázkovém korpusu se pro tento dotaz nenašla přímá shoda. "
                "Vyzkoušejte prosím některý z předpočítaných ukázkových dotazů výše nebo klíčová slova "
                "(např. Kocourkov, Sevilla, Vídeň, sůl, reálů, Bílková)."
            ),
            "citations": [],
            "passages": [],
            "model": "demo-fts5",
            "used_embeddings": False,
            "demo_precomputed": True,
        }

    passages = []
    lines = ["Nalezené zmínky v ukázkovém demo korpusu (fulltext FTS5 bez volání externího LLM):"]
    citations = []
    for idx, item in enumerate(results[:4], start=1):
        image = str(item.get("image") or "")
        summary = str(item.get("summary_cs") or item.get("snippet") or "").strip()
        lines.append(f"• [{image}:ř.1] {summary}")
        citations.append({"image": image, "line_start": 1, "line_end": 1})
        passages.append(
            {
                "chunk_id": idx,
                "image": image,
                "chunk_kind": "summary_cs",
                "line_start": 1,
                "line_end": 1,
                "text": summary,
                "score": 0.85,
                "graph_links": [],
            }
        )
    return {
        "question": clean_q,
        "answer": "\n".join(lines),
        "citations": citations,
        "passages": passages,
        "model": "demo-fts5",
        "used_embeddings": False,
        "demo_precomputed": True,
    }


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


def _resolve_remote_photo_url(
    inbox_dir: Path,
    output_dir: Path,
    image_name: str,
    remote_images: set[str] | None,
) -> str:
    """Najde relativní URL pro webový náhled uložený v GCS (bez lokální kopie na disku)."""
    if not remote_images or not image_name:
        return ""
    for candidate in (image_name, f"{image_name}.jpg"):
        safe_path = _safe_photo_path(inbox_dir, candidate)
        if safe_path is not None and safe_path.name in remote_images:
            return quote(os.path.relpath(safe_path, output_dir.resolve()))
    return ""


def load_records(
    output_dir: Path,
    inbox_dir: Path,
    remote_images: set[str] | None = None,
    *,
    bundles_config: dict | None = None,
    aliases: dict | None = None,
) -> list:
    records = rejstrik.load_records(output_dir)
    cfg = bundles_config if bundles_config is not None else korpus.load_bundles(output_dir)
    alias_map = aliases if aliases is not None else korpus.load_aliases(output_dir)
    _, page_meta = korpus.resolve_bundles(
        records,
        cfg,
        alias_lookup=korpus._build_alias_lookup(alias_map),
    )
    for record in records:
        image_name = str(record.get("image", ""))
        display_photo = _resolve_display_photo(inbox_dir, output_dir, image_name)
        if display_photo is not None:
            # Cesta relativně k výstupní složce, aby stránka fungovala i po přesunutí celého projektu.
            record["photo_url"] = quote(os.path.relpath(display_photo.resolve(), output_dir.resolve()))
        else:
            record["photo_url"] = _resolve_remote_photo_url(inbox_dir, output_dir, image_name, remote_images)
        meta = page_meta.get(image_name)
        if meta is not None:
            record.update(meta)
    return records


def render_page(records: list, auth_config: dict | None = None) -> str:
    data = json.dumps(records, ensure_ascii=False)
    # Text listiny by mohl obsahovat "</script>" nebo "<!--" a rozbít blok s daty. Znak < se v JSONu
    # vyskytuje jen uvnitř textů, takže ho můžeme všude zapsat jako \u003c – JSON to přečte stejně.
    data = data.replace("<", "\\u003c")
    auth_json = json.dumps(auth_config or {"mode": auth.AUTH_MODE_NONE}, ensure_ascii=False).replace("<", "\\u003c")
    graph_lib = GRAPH_LIB_PATH.read_text(encoding="utf-8")
    return (
        TEMPLATE_PATH.read_text(encoding="utf-8")
        .replace("/*__GRAPH_LIB__*/", graph_lib)
        .replace("__AUTH_CONFIG__", auth_json)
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
        inbox_dir: Path | None = None,
        db_path: Path | None = None,
        db_lock: threading.Lock | None = None,
        allowed_roots: tuple[Path, ...] = (),
        viewer_rel: str = "",
        auth_config: auth.AuthConfig | None = None,
        token_verifier=None,
        ask_limiter: auth.DailyAskLimiter | None = None,
        gcs: gcs_store.GcsStore | None = None,
        drive: drive_store.DriveStore | None = None,
        remote_images: set[str] | None = None,
        remote_images_lock: threading.Lock | None = None,
        demo_mode: bool = False,
        demo_rag_entries: list[dict] | None = None,
        demo_aliases: dict | None = None,
        demo_bundles: dict | None = None,
        public_auth_config: dict | None = None,
        **kwargs,
    ):
        self.output_dir = output_dir
        self.inbox_dir = inbox_dir
        self.db_path = db_path
        self.db_lock = db_lock
        self.allowed_roots = allowed_roots
        self.viewer_rel = viewer_rel
        self.auth_config = auth_config or auth.AuthConfig()
        self.token_verifier = token_verifier
        self.ask_limiter = ask_limiter
        self.gcs = gcs
        self.drive = drive
        self.remote_images = remote_images
        self.remote_images_lock = remote_images_lock
        self.demo_mode = demo_mode
        self.demo_rag_entries = demo_rag_entries or []
        self.demo_aliases = demo_aliases
        self.demo_bundles = demo_bundles
        self.public_auth_config = public_auth_config
        self._has_cache_control = False
        super().__init__(*args, **kwargs)

    def log_message(self, format, *args):
        pass

    def send_header(self, keyword, value):
        if str(keyword).lower() == "cache-control":
            self._has_cache_control = True
        super().send_header(keyword, value)

    def end_headers(self):
        if self._is_firebase_auth() and not self._has_cache_control:
            self.send_header("Cache-Control", "private, max-age=300")
        self._has_cache_control = False
        super().end_headers()

    def _is_firebase_auth(self) -> bool:
        return self.auth_config.mode == auth.AUTH_MODE_FIREBASE

    def _current_session(self) -> auth.SessionInfo | None:
        if not self._is_firebase_auth():
            return None
        return auth.get_session_from_headers(self.headers, self.auth_config)

    def _require_auth(self, *, send_body: bool = True) -> tuple[bool, auth.SessionInfo | None]:
        if not self._is_firebase_auth():
            return True, None
        session = self._current_session()
        if session is None:
            self._send_json(401, {"error": "Vyžadováno přihlášení."}, send_body=send_body)
            return False, None
        return True, session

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
            self.path = f"/{self.viewer_rel}"
        local_path = Path(self.translate_path(self.path))
        if not self._is_allowed_static_file(local_path):
            self.send_error(403, "Pristup odepren")
            return False
        return True

    def _is_corpus_image(self, image_name: str, *, allow_preview_jpg_suffix: bool = False) -> bool:
        """Ověří proti korpusu, že požadovaný soubor skutečně patří mezi zpracované listiny."""
        if not gcs_store._is_safe_flat_name(image_name):
            return False
        candidates = (image_name, image_name[:-4]) if (allow_preview_jpg_suffix and image_name.lower().endswith(".jpg")) else (image_name,)
        if self.db_path is not None and self.db_path.is_file():
            try:
                conn = korpus._connect_readonly(self.db_path)
                try:
                    placeholders = ",".join("?" for _ in candidates)
                    row = conn.execute(
                        f"SELECT 1 FROM documents WHERE image IN ({placeholders}) LIMIT 1",
                        candidates,
                    ).fetchone()
                    return row is not None
                finally:
                    conn.close()
            except Exception:
                pass
        if self.output_dir is not None and self.output_dir.is_dir():
            known = {str(r.get("image") or "") for r in rejstrik.load_records(self.output_dir)}
            return any(c in known for c in candidates)
        return False

    def _try_serve_remote_preview(self, *, send_body: bool = True) -> bool:
        if (self.gcs is None and self.drive is None) or self.inbox_dir is None:
            return False
        try:
            inbox_root = self.inbox_dir.resolve()
            target = Path(self.translate_path(self.path)).resolve()
        except OSError:
            return False
        if not target.is_relative_to(inbox_root) or target == inbox_root:
            return False
        rel = target.relative_to(inbox_root)
        if len(rel.parts) != 1 or not gcs_store._is_safe_flat_name(rel.name):
            return False
        if target.is_file():
            return False

        drive_only = self.drive is not None and self.drive.mode == "drive_only"
        has_gcs = self.gcs is not None and not drive_only
        has_drive = self.drive is not None and self.drive.mode in ("fallback", "drive_only")
        if (has_gcs or has_drive) and not self._is_corpus_image(rel.name, allow_preview_jpg_suffix=True):
            self._send_json(404, {"error": "Soubor nepatří do korpusu."}, send_body=send_body)
            return True

        if has_gcs:
            result = self.gcs.fetch_preview_image(rel.name)
            if result is not None:
                data, content_type = result
                if send_body:
                    try:
                        gcs_store._atomic_write_bytes(target, data)
                    except OSError:
                        pass
                self._send_bytes(200, data, content_type, send_body=send_body)
                return True

        if has_drive:
            try:
                result = self.drive.fetch_preview_image(rel.name)
            except drive_store.DriveFileTooLargeError as exc:
                self._send_json(413, {"error": str(exc)}, send_body=send_body)
                return True
            except drive_store.DriveError as exc:
                self._send_json(503, {"error": str(exc)}, send_body=send_body)
                return True
            if result is None:
                self._send_json(404, {"error": "Náhled na Google Disku nebyl nalezen."}, send_body=send_body)
                return True
            data, content_type = result
            self._send_bytes(200, data, content_type, send_body=send_body)
            return True

        if self.gcs is not None:
            self._send_json(404, {"error": "Náhled v GCS nebyl nalezen."}, send_body=send_body)
            return True
        return False

    def _send_json(
        self,
        status: int,
        payload: dict,
        *,
        extra_headers: list[tuple[str, str]] | None = None,
        send_body: bool = True,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for key, value in extra_headers or ():
            self.send_header(key, value)
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def _send_html(self, status: int, html: str, *, send_body: bool = True) -> None:
        body = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        *,
        cache_control: str = "private, max-age=3600",
        send_body: bool = True,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if send_body:
            self.wfile.write(data)

    def _send_docx(self, params: dict) -> None:
        assert self.output_dir is not None
        records = rejstrik.load_records(self.output_dir)
        image_filter = (params.get("image") or [""])[0].strip()
        bundle_filter = (params.get("bundle") or [""])[0].strip()
        grouped_param = (params.get("grouped") or ["1"])[0].strip().lower()
        group_by_bundle = grouped_param not in ("0", "false", "no")

        if self.demo_mode and self.demo_bundles is not None:
            with (self.db_lock if self.db_lock is not None else nullcontext()):
                bundles_cfg = dict(self.demo_bundles)
        else:
            bundles_cfg = korpus.load_bundles(self.output_dir)

        filename = "archivni_listiny.docx"
        if image_filter:
            records = [r for r in records if r.get("image") == image_filter]
            ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(image_filter).stem).strip("._") or "listina"
            filename = f"{ascii_stem}.docx"
            group_by_bundle = False
        elif bundle_filter:
            bundles_list, _ = korpus.resolve_bundles(records, bundles_cfg)
            target_bundle = next((b for b in bundles_list if b["id"] == bundle_filter), None)
            if target_bundle is None:
                self._send_json(404, {"error": "Svazek nebyl nalezen."})
                return
            page_set = set(target_bundle["pages"])
            records = [r for r in records if r.get("image") in page_set]
            ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", target_bundle["id"]).strip("._") or "svazek"
            filename = f"{ascii_stem}.docx"
        if not records:
            self._send_json(404, {"error": "Žádný záznam pro export do Wordu."})
            return
        buf = io.BytesIO()
        export_docx.render_docx(records, bundles_config=bundles_cfg, group_by_bundle=group_by_bundle).save(buf)
        data = buf.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _auth_public_payload(self, session: auth.SessionInfo | None) -> dict:
        if self.demo_mode and self.public_auth_config is not None:
            payload = dict(self.public_auth_config)
        else:
            payload = self.auth_config.public_config(session)
        payload["originals_available"] = bool(not self.demo_mode and self.drive is not None)
        return payload

    def _handle_get_or_head(self, *, send_body: bool) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/healthz":
            self._send_json(200, {"status": "ok"}, send_body=send_body)
            return
        if parsed.path == "/api/auth/config":
            session = self._current_session()
            self._send_json(200, self._auth_public_payload(session), send_body=send_body)
            return

        is_viewer_path = parsed.path == "/" or (bool(self.viewer_rel) and parsed.path == f"/{self.viewer_rel}")
        if self.demo_mode and is_viewer_path:
            if self.output_dir is not None and self.inbox_dir is not None:
                with (self.db_lock if self.db_lock is not None else nullcontext()):
                    recs = load_records(
                        self.output_dir,
                        self.inbox_dir,
                        bundles_config=self.demo_bundles,
                        aliases=self.demo_aliases,
                    )
                html = render_page(recs, auth_config=self._auth_public_payload(None))
                self._send_html(200, html, send_body=send_body)
                return

        if self._is_firebase_auth():
            if is_viewer_path:
                session = self._current_session()
                shell = render_page([], auth_config=self._auth_public_payload(session))
                self._send_html(200, shell, send_body=send_body)
                return
            ok, _ = self._require_auth(send_body=send_body)
            if not ok:
                return

        if not send_body:
            if parsed.path.startswith("/api/"):
                self._send_json(405, {"error": "Použij GET nebo POST."}, send_body=False)
                return
            if self._try_serve_remote_preview(send_body=False):
                return
            if self._guard_static_request():
                super().do_HEAD()
            return

        if not parsed.path.startswith("/api/"):
            if self._try_serve_remote_preview(send_body=True):
                return
            if self._guard_static_request():
                super().do_GET()
            return
        if self.output_dir is None or self.db_path is None:
            self._send_json(503, {"error": "Korpusové API není inicializované."})
            return

        params = parse_qs(parsed.query)
        try:
            if parsed.path == "/api/records":
                lock_ctx = self.remote_images_lock if self.remote_images_lock is not None else nullcontext()
                with lock_ctx:
                    remote_copy = set(self.remote_images) if self.remote_images is not None else None
                if self.demo_mode:
                    with (self.db_lock if self.db_lock is not None else nullcontext()):
                        records = load_records(
                            self.output_dir,
                            self.inbox_dir if self.inbox_dir is not None else self.output_dir,
                            remote_images=remote_copy,
                            bundles_config=self.demo_bundles,
                            aliases=self.demo_aliases,
                        )
                else:
                    records = load_records(
                        self.output_dir,
                        self.inbox_dir if self.inbox_dir is not None else self.output_dir,
                        remote_images=remote_copy,
                    )
                self._send_json(200, {"records": records})
                return
            if parsed.path == "/api/bundles":
                if self.demo_mode and self.demo_bundles is not None:
                    with (self.db_lock if self.db_lock is not None else nullcontext()):
                        bundles = korpus.get_bundles(self.db_path)
                        cfg_payload = korpus.normalize_bundles_config(self.demo_bundles)
                else:
                    bundles = korpus.get_bundles(self.db_path)
                    cfg_payload = korpus.load_bundles(self.output_dir)
                self._send_json(200, {"bundles": bundles, "config": cfg_payload})
                return
            if parsed.path == "/api/photo/original":
                if self.demo_mode or self.drive is None:
                    self._send_json(404, {"error": "Originály z Google Disku nejsou aktivní."})
                    return
                image_name = (params.get("image") or [""])[0].strip()
                if not image_name or not gcs_store._is_safe_flat_name(image_name):
                    self._send_json(400, {"error": "Neplatný název souboru."})
                    return
                if not self._is_corpus_image(image_name):
                    self._send_json(404, {"error": "Soubor nepatří do korpusu."})
                    return
                try:
                    result = self.drive.fetch_original_image(image_name)
                except drive_store.DriveFileTooLargeError as exc:
                    self._send_json(413, {"error": str(exc)})
                    return
                except drive_store.DriveError as exc:
                    self._send_json(503, {"error": str(exc)})
                    return
                if result is None:
                    self._send_json(404, {"error": "Originální fotografie nebyla na Google Disku nalezena."})
                    return
                data, content_type = result
                self._send_bytes(200, data, content_type, cache_control="private, max-age=3600", send_body=send_body)
                return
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
                if self.demo_mode and self.demo_aliases is not None:
                    with (self.db_lock if self.db_lock is not None else nullcontext()):
                        payload = {t: dict(self.demo_aliases.get(t) or {}) for t in korpus.ENTITY_TYPES}
                    self._send_json(200, payload)
                else:
                    aliases = korpus.load_aliases(self.output_dir)
                    self._send_json(200, {t: aliases[t] for t in korpus.ENTITY_TYPES})
            else:
                self._send_json(404, {"error": "Neznámý endpoint."})
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except sqlite3.Error as exc:
            print(f"[archivni-prepis] Chyba databáze při GET {parsed.path}: {exc}", file=sys.stderr)
            self._send_json(503, {"error": "Databáze korpusu není momentálně dostupná."})

    def do_HEAD(self):
        self._handle_get_or_head(send_body=False)

    def do_GET(self):
        self._handle_get_or_head(send_body=True)

    def _read_json_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("Neplatná hlavička Content-Length.") from exc
        if length <= 0 or length > MAX_API_BODY_BYTES:
            raise ValueError("Neplatná velikost požadavku.")
        raw_body = self.rfile.read(length).decode("utf-8")
        body = json.loads(raw_body)
        if not isinstance(body, dict):
            raise ValueError("Tělo požadavku musí být JSON objekt.")
        return body

    def do_POST(self):
        parsed = urlsplit(self.path)
        if parsed.path == "/api/logout":
            self._send_json(
                200,
                {"authenticated": False},
                extra_headers=[
                    ("Set-Cookie", auth.build_clear_cookie_header(secure=self.auth_config.cookie_secure))
                ],
            )
            return

        if parsed.path not in ("/api/session", "/api/alias", "/api/bundles", "/api/ask", "/api/sync"):
            self._send_json(404, {"error": "Neznámý endpoint."})
            return

        if parsed.path != "/api/session":
            ok, _ = self._require_auth()
            if not ok:
                return
            if self.output_dir is None or self.db_path is None:
                self._send_json(503, {"error": "Korpusové API není inicializované."})
                return

        lock_ctx = self.db_lock if self.db_lock is not None else nullcontext()

        if parsed.path == "/api/sync":
            if self.gcs is None and self.drive is None:
                self._send_json(400, {"error": "Synchronizace vyžaduje proměnnou GCS_BUCKET nebo GDRIVE_FOLDER_ID."})
                return
            try:
                raw_len = self.headers.get("Content-Length")
                if raw_len:
                    length = int(raw_len)
                    if length < 0 or length > MAX_API_BODY_BYTES:
                        raise ValueError("Neplatná velikost požadavku.")
                    if length > 0:
                        self.rfile.read(length)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return
            try:
                with lock_ctx:
                    hotovo_stats = (
                        self.gcs.sync_hotovo_to_local(self.output_dir)
                        if self.gcs is not None
                        else {"downloaded": 0, "skipped": 0, "total": 0}
                    )
                    sync_images_mode = os.environ.get("GCS_SYNC_IMAGES", "lazy").strip().lower()
                    drive_only = self.drive is not None and self.drive.mode == "drive_only"
                    gcs_names: set[str] = set()
                    if self.gcs is not None and not drive_only:
                        if sync_images_mode == "all" and self.inbox_dir is not None:
                            preview_stats = self.gcs.sync_previews_to_local(self.inbox_dir)
                        else:
                            gcs_names = self.gcs.list_preview_names()
                            preview_stats = {"available": len(gcs_names)}
                    else:
                        preview_stats = {"available": 0}

                    drive_names: set[str] = set()
                    if self.drive is not None:
                        self.drive.invalidate_index()
                        if self.drive.mode in ("fallback", "drive_only"):
                            drive_names = self.drive.list_image_names()
                            preview_stats["drive_available"] = len(drive_names)

                    if (self.gcs is not None and sync_images_mode != "all") or (
                        self.drive is not None and self.drive.mode in ("fallback", "drive_only")
                    ):
                        combined = gcs_names | drive_names
                        img_lock = self.remote_images_lock if self.remote_images_lock is not None else nullcontext()
                        with img_lock:
                            if self.remote_images is not None:
                                self.remote_images.clear()
                                self.remote_images.update(combined)
                    corpus_stats = korpus.build_corpus(self.output_dir, db_path=self.db_path)
                self._send_json(
                    200,
                    {"synced": True, "hotovo": hotovo_stats, "previews": preview_stats, "corpus": corpus_stats},
                )
            except Exception as exc:
                print(f"[archivni-prepis] Synchronizace selhala: {exc}", file=sys.stderr)
                self._send_json(503, {"error": "Synchronizace dat ze vzdáleného úložiště selhala."})
            return

        try:
            body = self._read_json_body()
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            self._send_json(400, {"error": f"Neplatný JSON: {exc}"})
            return
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
        except sqlite3.Error as exc:
            print(f"[archivni-prepis] Chyba databáze při GET {parsed.path}: {exc}", file=sys.stderr)
            self._send_json(503, {"error": "Databáze korpusu není momentálně dostupná."})
            return

        if parsed.path == "/api/session":
            if not self._is_firebase_auth():
                self._send_json(400, {"error": "Přihlašování přes Firebase není aktivní (AUTH_MODE != firebase)."})
                return
            id_token = str(body.get("id_token") or body.get("idToken") or "")
            try:
                user = auth.verify_firebase_id_token(
                    id_token,
                    self.auth_config,
                    verifier=self.token_verifier,
                )
            except auth.InvalidTokenError as exc:
                self._send_json(401, {"error": str(exc)})
                return
            except auth.EmailNotAllowedError as exc:
                self._send_json(403, {"error": str(exc)})
                return
            session_token = auth.sign_session(user["email"], user["sub"], self.auth_config)
            cookie_hdr = auth.build_set_cookie_header(
                session_token,
                max_age=self.auth_config.session_ttl_seconds,
                secure=self.auth_config.cookie_secure,
            )
            self._send_json(
                200,
                {"authenticated": True, "email": user["email"]},
                extra_headers=[("Set-Cookie", cookie_hdr)],
            )
            return

        if parsed.path == "/api/alias":
            try:
                entity_type = str(body.get("entity_type") or body.get("type") or "")
                sources = body.get("sources")
                if sources is None and "source" in body:
                    sources = [body["source"]]
                if not isinstance(sources, list):
                    raise ValueError("Pole 'sources' musí být seznam názvů.")
                target = str(body.get("target") or "")

                with lock_ctx:
                    if self.demo_mode and self.demo_aliases is not None:
                        updated, target_clean, cleaned_sources = korpus.merge_aliases(
                            self.demo_aliases,
                            entity_type,
                            [str(s) for s in sources],
                            target,
                        )
                        self.demo_aliases.clear()
                        self.demo_aliases.update(updated)
                        stats = korpus.build_corpus(
                            self.output_dir,
                            db_path=self.db_path,
                            aliases=self.demo_aliases,
                            bundles_config=self.demo_bundles,
                        )
                        result = {
                            "ok": True,
                            "entity_type": entity_type,
                            "target": target_clean,
                            "added": cleaned_sources,
                            "aliases": {t: dict(self.demo_aliases.get(t) or {}) for t in korpus.ENTITY_TYPES},
                            "stats": stats,
                            "demo": True,
                        }
                    else:
                        result = korpus.add_alias(
                            self.output_dir,
                            entity_type=entity_type,
                            sources=[str(s) for s in sources],
                            target=target,
                            db_path=self.db_path,
                        )
                        if self.gcs is not None:
                            try:
                                self.gcs.upload_aliases(self.output_dir)
                                result["gcs_synced"] = True
                            except Exception as exc:
                                self._send_json(
                                    503,
                                    {"error": f"Alias byl uložen lokálně, ale nahrání do GCS selhalo: {exc}"},
                                )
                                return
                self._send_json(200, result)
            except (ValueError, TypeError) as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if parsed.path == "/api/bundles":
            try:
                action = str(body.get("action") or "save").strip()
                pages = body.get("pages")
                if pages is not None and not isinstance(pages, list):
                    raise ValueError("Pole 'pages' musí být seznam názvů stran.")
                page_list = [str(p) for p in pages] if pages is not None else None
                bundle_id = str(body.get("bundle_id") or "")
                title = str(body.get("title") or "")
                note = str(body.get("note") or "")

                with lock_ctx:
                    if self.demo_mode and self.demo_bundles is not None:
                        updated_cfg, target_id = korpus.update_bundles_config(
                            self.demo_bundles,
                            action=action,
                            pages=page_list,
                            bundle_id=bundle_id,
                            title=title,
                            note=note,
                        )
                        self.demo_bundles.clear()
                        self.demo_bundles.update(updated_cfg)
                        stats = korpus.build_corpus(
                            self.output_dir,
                            db_path=self.db_path,
                            aliases=self.demo_aliases,
                            bundles_config=self.demo_bundles,
                        )
                        result = {
                            "ok": True,
                            "bundle_id": target_id,
                            "config": korpus.normalize_bundles_config(self.demo_bundles),
                            "bundles": korpus.get_bundles(self.db_path),
                            "stats": stats,
                            "demo": True,
                        }
                    else:
                        result = korpus.save_bundle_action(
                            self.output_dir,
                            action=action,
                            pages=page_list,
                            bundle_id=bundle_id,
                            title=title,
                            note=note,
                            db_path=self.db_path,
                        )
                        if self.gcs is not None:
                            try:
                                self.gcs.upload_bundles(self.output_dir)
                                result["gcs_synced"] = True
                            except Exception as exc:
                                print(f"[archivni-prepis] Nahrání svazků do GCS selhalo: {exc}", file=sys.stderr)
                                self._send_json(
                                    503,
                                    {"error": "Svazek byl uložen lokálně, ale nahrání do GCS selhalo."},
                                )
                                return
                self._send_json(200, result)
            except (ValueError, TypeError) as exc:
                self._send_json(400, {"error": str(exc)})
            return

        # POST /api/ask
        acquired_day: str | None = None
        quota: dict | None = None
        try:
            question = str(body.get("question") or body.get("q") or "")
            if not question.strip():
                raise ValueError("Otázka nesmí být prázdná.")
            lang = str(body.get("lang") or "")
            doc_type = str(body.get("doc_type") or body.get("type") or "")
            raw_yf = body.get("year_from")
            raw_yt = body.get("year_to")
            year_from = int(raw_yf) if raw_yf not in (None, "") else None
            year_to = int(raw_yt) if raw_yt not in (None, "") else None
            top_k = int(body.get("top_k") or 8)

            if self.ask_limiter is not None:
                allowed, quota = self.ask_limiter.try_acquire()
                if not allowed:
                    self._send_json(
                        429,
                        {
                            "error": (
                                f"Denní limit dotazů ({quota['limit']}/den) byl vyčerpán. "
                                "Zkuste to prosím zítra."
                            ),
                            "daily_limit": quota,
                        },
                    )
                    return
                acquired_day = quota["date"]

            if self.demo_mode:
                with lock_ctx:
                    matched = _match_demo_rag(self.demo_rag_entries, question)
                    if matched is not None:
                        result = dict(matched)
                        result["question"] = korpus.clean_text(question)
                    else:
                        result = _demo_fts_fallback(
                            self.db_path,
                            question,
                            lang=lang,
                            year_from=year_from,
                            year_to=year_to,
                            limit=top_k,
                        )
            else:
                result = rag.ask_archive(
                    self.db_path,
                    question,
                    lang=lang,
                    doc_type=doc_type,
                    year_from=year_from,
                    year_to=year_to,
                    top_k=top_k,
                    db_lock=self.db_lock,
                )
            if quota and quota.get("limit", 0) > 0:
                result["daily_limit"] = quota
            self._send_json(200, result)
        except (ValueError, TypeError) as exc:
            if acquired_day is not None and self.ask_limiter is not None:
                self.ask_limiter.refund(acquired_day)
            self._send_json(400, {"error": str(exc)})
        except modely.QuotaExhausted as exc:
            if acquired_day is not None and self.ask_limiter is not None:
                self.ask_limiter.refund(acquired_day)
            self._send_json(429, {"error": str(exc)})
        except Exception as exc:
            if acquired_day is not None and self.ask_limiter is not None:
                self.ask_limiter.refund(acquired_day)
            print(f"[archivni-prepis] Chyba RAG dotazu: {exc}", file=sys.stderr)
            self._send_json(503, {"error": "RAG dotaz se nepodařilo zpracovat."})


def create_web_server(
    output_dir: Path,
    inbox_dir: Path,
    port: int = 8765,
    host: str = "127.0.0.1",
    *,
    auth_config: auth.AuthConfig | None = None,
    token_verifier=None,
    ask_daily_limit: int | None = None,
    gcs: gcs_store.GcsStore | None = None,
    drive: drive_store.DriveStore | None = None,
    demo_mode: bool | None = None,
) -> tuple[ThreadingHTTPServer, str]:
    """Sestaví korpus.db, volitelně synchronizuje data z GCS/Disku a vytvoří HTTP server."""
    load_dotenv()
    demo = is_demo_mode(demo_mode)
    if demo:
        cfg = auth.AuthConfig(mode=auth.AUTH_MODE_NONE)
        store = None
        drive_client = None
    else:
        cfg = auth_config if auth_config is not None else auth.AuthConfig.from_env()
        store = gcs if gcs is not None else gcs_store.create_gcs_store_from_env()
        drive_client = drive if drive is not None else drive_store.create_drive_store_from_env()

    if ask_daily_limit is not None:
        limit = int(ask_daily_limit)
    else:
        limit = auth.daily_limit_from_env(auth_mode=cfg.mode)
        if demo and not os.environ.get("ASK_DAILY_LIMIT", "").strip():
            limit = DEFAULT_DEMO_ASK_DAILY_LIMIT
    ask_limiter = auth.DailyAskLimiter(limit)

    out_resolved = output_dir.resolve()
    inbox_resolved = inbox_dir.resolve()
    remote_images: set[str] | None = None
    gcs_names: set[str] | None = None
    drive_only = drive_client is not None and drive_client.mode == "drive_only"
    if store is not None:
        out_resolved.mkdir(parents=True, exist_ok=True)
        inbox_resolved.mkdir(parents=True, exist_ok=True)
        store.sync_hotovo_to_local(out_resolved)
        if not drive_only:
            sync_images_mode = os.environ.get("GCS_SYNC_IMAGES", "lazy").strip().lower()
            if sync_images_mode == "all":
                store.sync_previews_to_local(inbox_resolved)
            else:
                gcs_names = store.list_preview_names()

    drive_names: set[str] | None = None
    if drive_client is not None:
        inbox_resolved.mkdir(parents=True, exist_ok=True)
        if drive_client.mode in ("fallback", "drive_only"):
            try:
                drive_names = drive_client.list_image_names()
            except Exception as exc:
                print(f"⚠ Nepodařilo se načíst index Google Disku při startu: {exc}", file=sys.stderr)
                drive_names = set()

    if gcs_names is not None or drive_names is not None:
        remote_images = (gcs_names or set()) | (drive_names or set())

    demo_rag_entries: list[dict] = []
    demo_aliases: dict | None = None
    demo_bundles: dict | None = None
    demo_tmp: tempfile.TemporaryDirectory | None = None
    public_auth_config: dict | None = None

    if demo:
        demo_rag_entries = _load_demo_rag(out_resolved)
        demo_aliases = korpus.load_aliases(out_resolved)
        demo_bundles = korpus.load_bundles(out_resolved)
        demo_tmp = tempfile.TemporaryDirectory(prefix="archiv_demo_")
        db_path = Path(demo_tmp.name) / korpus.DB_FILENAME
        src_db = out_resolved / korpus.DB_FILENAME
        if src_db.is_file():
            shutil.copy2(src_db, db_path)
        else:
            korpus.build_corpus(out_resolved, db_path=db_path, aliases=demo_aliases, bundles_config=demo_bundles)
        public_auth_config = {
            "mode": auth.AUTH_MODE_NONE,
            "demo": True,
            "demo_questions": [str(e.get("question") or "") for e in demo_rag_entries if e.get("question")],
            "ask_limit": limit,
            "originals_available": False,
        }
    else:
        db_path = out_resolved / korpus.DB_FILENAME
        korpus.build_corpus(out_resolved, db_path=db_path)
        if (store is not None or drive_client is not None) and cfg.mode != auth.AUTH_MODE_FIREBASE:
            recs = load_records(out_resolved, inbox_resolved, remote_images=remote_images)
            static_auth_cfg = {**cfg.public_config(), "originals_available": bool(drive_client is not None)}
            rejstrik.atomic_write_text(
                out_resolved / "prohlizec.html",
                render_page(recs, auth_config=static_auth_cfg),
                encoding="utf-8",
            )

    root, page_rel = _web_root_and_rel(output_dir, inbox_dir)
    db_lock = threading.Lock()
    remote_images_lock = threading.Lock()
    handler = partial(
        _QuietHandler,
        directory=str(root),
        output_dir=out_resolved,
        inbox_dir=inbox_resolved,
        db_path=db_path,
        db_lock=db_lock,
        allowed_roots=(out_resolved, inbox_resolved),
        viewer_rel=page_rel,
        auth_config=cfg,
        token_verifier=token_verifier,
        ask_limiter=ask_limiter,
        gcs=store,
        drive=drive_client,
        remote_images=remote_images,
        remote_images_lock=remote_images_lock,
        demo_mode=demo,
        demo_rag_entries=demo_rag_entries,
        demo_aliases=demo_aliases,
        demo_bundles=demo_bundles,
        public_auth_config=public_auth_config,
    )
    class _ViewerHTTPServer(ThreadingHTTPServer):
        daemon_threads = True

        def finish_request(self, request, client_address):
            request.settimeout(30.0)
            super().finish_request(request, client_address)

    server = _ViewerHTTPServer((host, port), handler)
    if demo_tmp is not None:
        orig_close = server.server_close

        def _close_with_demo_cleanup():
            try:
                orig_close()
            finally:
                demo_tmp.cleanup()

        server.server_close = _close_with_demo_cleanup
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
    load_dotenv()
    demo = is_demo_mode()
    parser = argparse.ArgumentParser(description="Vygeneruje prohlížeč výsledků hotovo/prohlizec.html.")
    parser.add_argument("--inbox", type=Path, default=None, help="složka s fotkami")
    parser.add_argument("--vystup", type=Path, default=None, help="složka s výsledky .json")
    parser.add_argument("--web", action="store_true", help="spustí lokální webový server a otevře prohlížeč")
    parser.add_argument("--host", default="127.0.0.1", help="adresa pro --web (výchozí 127.0.0.1, pro síť 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8765, help="port pro --web (výchozí 8765, 0 = automatický)")
    parser.add_argument("--neotvirej", action="store_true", help="u --web jen vypíše URL a neotevře okno prohlížeče")
    args = parser.parse_args(argv)

    if args.inbox is None:
        args.inbox = (PROJECT_DIR / "demo" / "inbox") if demo else (PROJECT_DIR / "inbox")
    if args.vystup is None:
        args.vystup = (PROJECT_DIR / "demo" / "hotovo") if demo else (PROJECT_DIR / "hotovo")

    auth_cfg = auth.AuthConfig()
    if args.web and not demo:
        try:
            auth_cfg = auth.AuthConfig.from_env()
            auth.daily_limit_from_env(auth_mode=auth_cfg.mode)
            drive_store.create_drive_store_from_env()
        except ValueError as exc:
            print(f"✗ Chyba konfigurace: {exc}")
            return 1
        if (
            os.environ.get("GCS_BUCKET", "").strip()
            or os.environ.get("GDRIVE_FOLDER_ID", "").strip()
            or auth_cfg.mode == auth.AUTH_MODE_FIREBASE
        ):
            args.vystup.mkdir(parents=True, exist_ok=True)
            args.inbox.mkdir(parents=True, exist_ok=True)

    if not args.vystup.is_dir():
        print(f"Složka {args.vystup} neexistuje – nejdřív spusť prepis.py.")
        return 1
    if args.web and (demo or auth_cfg.mode == auth.AUTH_MODE_FIREBASE):
        serve_viewer(args.vystup, args.inbox, port=args.port, open_browser=not args.neotvirej, host=args.host)
        return 0

    page_path, records = write_viewer(args.vystup, args.inbox)
    missing_photos = sum(1 for record in records if not record["photo_url"])
    print(f"✓ {page_path} ({len(records)} stran)"
          + (f", u {missing_photos} chybí fotka v {args.inbox.name}/" if missing_photos else ""))
    if args.web:
        serve_viewer(args.vystup, args.inbox, port=args.port, open_browser=not args.neotvirej, host=args.host)
    return 0


if __name__ == "__main__":
    sys.exit(main())
