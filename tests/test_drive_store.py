"""Offline testy pro drive_store.py a bezpečné napojení originálů z Google Disku v prohlizec.py."""
from __future__ import annotations

import io
import json
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pillow_heif
import pytest
from PIL import Image

import auth
import drive_store
import gcs_store
import prohlizec
from conftest import sample_analysis, sample_entities

SECRET = "tajny-testovaci-retezec-pro-hmac-256"


def _make_jpeg_bytes(width: int = 80, height: int = 60, color: tuple[int, int, int] = (140, 90, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _make_heic_bytes(width: int = 80, height: int = 60) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), (30, 110, 80))
    heif_file = pillow_heif.from_pillow(img)
    heif_file.save(buf, quality=85)
    return buf.getvalue()


def _write_record(folder: Path, image: str) -> None:
    record = {
        "image": image,
        "processed": "2026-12-17",
        "gemini_model": "g",
        "claude_model": "c",
        "entity_model": "h",
        "prompt_version": "abc",
        "language_hint": "auto",
        "context": "",
        "gemini_transcription": "SUROVÝ",
        "usage": [],
        "analysis": sample_analysis().model_dump(),
        "entities": sample_entities().model_dump(),
    }
    stem = Path(image).stem
    (folder / f"{stem}.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


def _make_firebase_config() -> auth.AuthConfig:
    return auth.AuthConfig(
        mode=auth.AUTH_MODE_FIREBASE,
        firebase_project_id="archiv-proj",
        firebase_api_key="fake-api-key",
        firebase_auth_domain="archiv-proj.firebaseapp.com",
        firebase_app_id="1:123:web:abc",
        allowed_emails=frozenset({"anna@example.com"}),
        session_secret=SECRET,
        session_ttl_seconds=3600,
        cookie_secure=True,
    )


class _FakeResponse:
    def __init__(self, status_code: int, *, json_data=None, content: bytes = b"", headers=None, text: str = ""):
        self.status_code = status_code
        self._json = json_data
        self.content = content
        self.headers = headers or {}
        self.text = text
        self.closed = False

    def json(self):
        return self._json

    def iter_content(self, chunk_size: int = 65536):
        for start in range(0, len(self.content), chunk_size):
            yield self.content[start : start + chunk_size]

    def close(self):
        self.closed = True


class _FakeDriveSession:
    """Mockovaný AuthorizedSession pro Google Drive API v3 (výpis složek + stahování)."""

    def __init__(self, folders: dict[str, list[dict]], contents: dict[str, tuple[bytes, str]]):
        self.folders = folders
        self.contents = contents
        self.list_calls: list[tuple[str, str | None]] = []
        self.download_calls: list[str] = []

    def get(self, url: str, params=None, timeout=None, stream=False):
        params = params or {}
        if url == f"{drive_store.DRIVE_API_BASE}/files":
            q = str(params.get("q") or "")
            m = re.search(r"'([^']+)' in parents", q)
            folder_id = m.group(1) if m else ""
            token = params.get("pageToken")
            self.list_calls.append((folder_id, token))
            items = list(self.folders.get(folder_id, []))
            # Simulace stránkování po 2 položkách, pokud má složka klíč s stránkami nebo >= 3 položky
            if len(items) > 2:
                idx = int(token) if token else 0
                page = items[idx : idx + 2]
                next_tok = str(idx + 2) if idx + 2 < len(items) else None
                return _FakeResponse(200, json_data={"files": page, "nextPageToken": next_tok})
            return _FakeResponse(200, json_data={"files": items})

        prefix = f"{drive_store.DRIVE_API_BASE}/files/"
        if url.startswith(prefix) and params.get("alt") == "media":
            fid = url[len(prefix) :]
            self.download_calls.append(fid)
            if fid not in self.contents:
                return _FakeResponse(404, text="not found")
            data, ctype = self.contents[fid]
            return _FakeResponse(200, content=data, headers={"Content-Type": ctype})

        return _FakeResponse(404, text="unknown url")


class _FakeGcsSession:
    def __init__(self, objects: dict[str, tuple[bytes, str]]):
        self.objects = dict(objects)

    def get(self, url: str, params=None, timeout=None):
        params = params or {}
        if url.endswith("/o") and "prefix" in params:
            prefix = params["prefix"]
            items = [
                {"name": k, "size": str(len(v[0])), "contentType": v[1]}
                for k, v in sorted(self.objects.items())
                if k.startswith(prefix)
            ]
            return _FakeResponse(200, json_data={"items": items})
        marker = "/o/"
        if marker in url and params.get("alt") == "media":
            obj_name = urllib.request.unquote(url.split(marker, 1)[1])
            if obj_name not in self.objects:
                return _FakeResponse(404, text="not found")
            data, ctype = self.objects[obj_name]
            return _FakeResponse(200, content=data, headers={"Content-Type": ctype})
        return _FakeResponse(404, text="unknown")


def test_drive_store_validation_and_env():
    assert drive_store.create_drive_store_from_env({}) is None

    with pytest.raises(ValueError, match="GDRIVE_FOLDER_ID"):
        drive_store.DriveStore("abc' or 1=1")

    with pytest.raises(ValueError, match="GDRIVE_MODE"):
        drive_store.DriveStore("folder1234", mode="invalid")

    with pytest.raises(ValueError, match="GDRIVE_INDEX_TTL_SECONDS"):
        drive_store.create_drive_store_from_env({"GDRIVE_FOLDER_ID": "folder1234", "GDRIVE_INDEX_TTL_SECONDS": "abc"})

    store = drive_store.create_drive_store_from_env(
        {
            "GDRIVE_FOLDER_ID": "folder_1234",
            "GDRIVE_MODE": "drive_only",
            "GDRIVE_INCLUDE_SUBFOLDERS": "false",
            "GDRIVE_INDEX_TTL_SECONDS": "120",
            "GDRIVE_MAX_IMAGE_BYTES": "4096",
        }
    )
    assert store is not None
    assert store.folder_id == "folder_1234"
    assert store.mode == "drive_only"
    assert store.include_subfolders is False
    assert store.index_ttl_seconds == 120
    assert store.max_image_bytes == 4096


def test_drive_store_index_subfolders_cycles_ttl_and_collisions():
    session = _FakeDriveSession(
        folders={
            "root_1": [
                {"id": "f_doc", "name": "Poznamky", "mimeType": "application/vnd.google-apps.document"},
                {"id": "f_hidden", "name": ".DS_Store", "mimeType": "image/jpeg", "size": "100"},
                {"id": "f_trav", "name": "../tajne.jpg", "mimeType": "image/jpeg", "size": "100"},
                {"id": "sub_a", "name": "Krabice_1", "mimeType": drive_store.DRIVE_FOLDER_MIME},
                {"id": "f_root_dup", "name": "stejne.jpg", "mimeType": "image/jpeg", "size": "500", "modifiedTime": "2026-01-01T00:00:00Z"},
            ],
            "sub_a": [
                # Cyklus zpět na root_1 + podsložka + kolize jména s rootem a novější verze v téže hloubce
                {"id": "root_1", "name": "Zpet", "mimeType": drive_store.DRIVE_FOLDER_MIME},
                {"id": "f_sub_dup", "name": "stejne.jpg", "mimeType": "image/jpeg", "size": "500", "modifiedTime": "2026-12-01T00:00:00Z"},
                {"id": "f_ver_old", "name": "listina.jpg", "mimeType": "image/jpeg", "size": "500", "modifiedTime": "2026-01-01T00:00:00Z"},
                {"id": "f_ver_new", "name": "listina.jpg", "mimeType": "image/jpeg", "size": "600", "modifiedTime": "2026-05-01T00:00:00Z"},
            ],
        },
        contents={},
    )
    store = drive_store.DriveStore("root_1", include_subfolders=True, index_ttl_seconds=600, session=session)
    idx = store.refresh_index()

    # Google Doc, skryté soubory a traversal musí být ignorovány
    assert set(idx.keys()) == {"stejne.jpg", "listina.jpg"}
    # Kořenová složka má přednost před podsložkou, ve stejné hloubce vyhrává novější modifiedTime
    assert idx["stejne.jpg"]["id"] == "f_root_dup"
    assert idx["listina.jpg"]["id"] == "f_ver_new"

    # TTL cache zabrání dalšímu výpisu
    calls_after_first = len(session.list_calls)
    store.refresh_index()
    assert len(session.list_calls) == calls_after_first

    # invalidate_index() vynutí nový výpis
    store.invalidate_index()
    store.refresh_index()
    assert len(session.list_calls) > calls_after_first

    # Bez podsložek vidí jen kořen
    store_flat = drive_store.DriveStore("root_1", include_subfolders=False, session=session)
    assert store_flat.list_image_names() == {"stejne.jpg"}


def test_drive_store_original_heic_preview_resize_and_size_limit():
    big_jpg = _make_jpeg_bytes(2400, 1200)
    heic_bytes = _make_heic_bytes(120, 80)
    oversized_bytes = b"X" * 5000

    session = _FakeDriveSession(
        folders={
            "root_1": [
                {"id": "id_big", "name": "velka.jpg", "mimeType": "image/jpeg", "size": str(len(big_jpg))},
                {"id": "id_heic", "name": "mobil.HEIC", "mimeType": "image/heic", "size": str(len(heic_bytes))},
                {"id": "id_meta_huge", "name": "obri_meta.jpg", "mimeType": "image/jpeg", "size": "99999999"},
                {"id": "id_stream_huge", "name": "obri_stream.jpg", "mimeType": "image/jpeg", "size": "100"},
            ]
        },
        contents={
            "id_big": (big_jpg, "image/jpeg"),
            "id_heic": (heic_bytes, "image/heic"),
            "id_meta_huge": (b"small", "image/jpeg"),
            "id_stream_huge": (oversized_bytes, "image/jpeg"),
        },
    )
    store = drive_store.DriveStore("root_1", max_image_bytes=max(len(big_jpg) + 1024, 4096), session=session)
    # Nastavíme limit pod 5000 B? Vytvořme samostatný store pro limit test, aby prošel velka.jpg (který má >4096 B).
    data_orig, ctype_orig = store.fetch_original_image("velka.jpg")
    assert data_orig == big_jpg
    assert ctype_orig == "image/jpeg"

    # Náhled z velkého obrázku zmenší delší hranu na max_edge (2000 px)
    prev_data, prev_ctype = store.fetch_preview_image("velka.jpg", max_edge=1000)
    assert prev_ctype == "image/jpeg"
    with Image.open(io.BytesIO(prev_data)) as img:
        assert max(img.size) == 1000

    # HEIC originál se převede na plnorozlišovací JPEG
    heic_orig, heic_ctype = store.fetch_original_image("mobil.HEIC")
    assert heic_ctype == "image/jpeg"
    with Image.open(io.BytesIO(heic_orig)) as himg:
        assert himg.format == "JPEG"
        assert himg.size == (120, 80)

    # Náhled pro HEIC funguje i přes požadavek mobil.HEIC.jpg
    heic_prev, _ = store.fetch_preview_image("mobil.HEIC.jpg", max_edge=60)
    with Image.open(io.BytesIO(heic_prev)) as hpimg:
        assert max(hpimg.size) == 60

    # Limit velikosti (metadata i stream)
    small_limit_store = drive_store.DriveStore("root_1", max_image_bytes=2048, session=session)
    with pytest.raises(drive_store.DriveFileTooLargeError):
        small_limit_store.fetch_original_image("obri_meta.jpg")
    with pytest.raises(drive_store.DriveFileTooLargeError):
        small_limit_store.fetch_original_image("obri_stream.jpg")


def test_web_server_drive_auth_whitelist_modes_and_demo_off(tmp_path, monkeypatch):
    inbox = tmp_path / "web_nahledy"
    output = tmp_path / "hotovo"
    inbox.mkdir()
    output.mkdir()
    _write_record(output, "v_gcs.jpg")
    _write_record(output, "jen_disk.jpg")

    gcs_preview = _make_jpeg_bytes(400, 300, (10, 20, 30))
    orig_v_gcs = _make_jpeg_bytes(1200, 900, (90, 10, 10))
    orig_jen_disk = _make_jpeg_bytes(2200, 1100, (10, 90, 10))
    secret_drive_file = _make_jpeg_bytes(100, 100, (250, 250, 0))

    fake_gcs_session = _FakeGcsSession(
        {
            "hotovo/v_gcs.json": ((output / "v_gcs.json").read_bytes(), "application/json"),
            "hotovo/jen_disk.json": ((output / "jen_disk.json").read_bytes(), "application/json"),
            "web_nahledy/v_gcs.jpg": (gcs_preview, "image/jpeg"),
        }
    )
    fake_gcs = gcs_store.GcsStore("gs://archiv-bucket", session=fake_gcs_session)

    drive_folders = {
        "drv_root": [
            {"id": "d_1", "name": "v_gcs.jpg", "mimeType": "image/jpeg", "size": str(len(orig_v_gcs))},
            {"id": "d_2", "name": "jen_disk.jpg", "mimeType": "image/jpeg", "size": str(len(orig_jen_disk))},
            # Soubor na Disku, který NENÍ v hotovo/*.json -> nesmí být vydán!
            {"id": "d_secret", "name": "cizi_soubor.jpg", "mimeType": "image/jpeg", "size": str(len(secret_drive_file))},
        ]
    }
    drive_contents = {
        "d_1": (orig_v_gcs, "image/jpeg"),
        "d_2": (orig_jen_disk, "image/jpeg"),
        "d_secret": (secret_drive_file, "image/jpeg"),
    }
    fake_drive_session = _FakeDriveSession(drive_folders, drive_contents)
    fake_drive = drive_store.DriveStore("drv_root", mode="fallback", session=fake_drive_session)

    cfg = _make_firebase_config()
    server, url = prohlizec.create_web_server(
        output,
        inbox,
        port=0,
        auth_config=cfg,
        gcs=fake_gcs,
        drive=fake_drive,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = url.rsplit("/", 2)[0]
    session_cookie = f"{auth.SESSION_COOKIE_NAME}={auth.sign_session('anna@example.com', 'sub-1', cfg)}"

    def req(path: str, *, method: str = "GET", cookie: str | None = None):
        headers = {"Cookie": cookie} if cookie else {}
        r = urllib.request.Request(f"{base_url}{path}", headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    try:
        # 1. /api/auth/config hlásí originals_available=True (ale bez úniku interních ID)
        st, _, raw_cfg = req("/api/auth/config")
        assert st == 200
        cfg_json = json.loads(raw_cfg.decode("utf-8"))
        assert cfg_json["originals_available"] is True
        assert "drv_root" not in raw_cfg.decode("utf-8")

        # 2. Bez přihlášení -> 401
        st_unauth, _, _ = req("/api/photo/original?image=v_gcs.jpg")
        assert st_unauth == 401

        # 3. Přihlášený uživatel dostane originál bez zápisu na disk v inbox/
        st_orig, hdr_orig, data_orig = req("/api/photo/original?image=v_gcs.jpg", cookie=session_cookie)
        assert st_orig == 200
        assert data_orig == orig_v_gcs
        assert hdr_orig["X-Content-Type-Options"] == "nosniff"
        assert "private" in hdr_orig["Cache-Control"]
        assert not (inbox / "v_gcs.jpg").exists()

        # 4. Whitelist ochrana: soubor na Disku mimo korpus -> 404 (ani přes preview ani přes original)
        st_sec1, _, _ = req("/api/photo/original?image=cizi_soubor.jpg", cookie=session_cookie)
        assert st_sec1 == 404
        st_sec2, _, _ = req("/web_nahledy/cizi_soubor.jpg", cookie=session_cookie)
        assert st_sec2 == 404
        st_trav, _, _ = req("/api/photo/original?image=../.env", cookie=session_cookie)
        assert st_trav == 400

        # 5. Režim fallback: jen_disk.jpg chybí v GCS -> vrátí 200 náhled z Disku (bez zápisu do inbox/)
        st_fb, _, data_fb = req("/web_nahledy/jen_disk.jpg", cookie=session_cookie)
        assert st_fb == 200
        with Image.open(io.BytesIO(data_fb)) as fb_img:
            assert max(fb_img.size) == 2000
        assert not (inbox / "jen_disk.jpg").exists()

        # 6. Nový soubor přidaný na Disk i do korpusu se promítne po POST /api/sync
        _write_record(output, "nova_strana.jpg")
        nova_bytes = _make_jpeg_bytes(300, 200, (5, 5, 5))
        fake_gcs_session.objects["hotovo/nova_strana.json"] = ((output / "nova_strana.json").read_bytes(), "application/json")
        drive_folders["drv_root"].append({"id": "d_nova", "name": "nova_strana.jpg", "mimeType": "image/jpeg", "size": str(len(nova_bytes))})
        drive_contents["d_nova"] = (nova_bytes, "image/jpeg")

        st_sync, _, sync_raw = req("/api/sync", method="POST", cookie=session_cookie)
        assert st_sync == 200
        sync_data = json.loads(sync_raw.decode("utf-8"))
        assert sync_data["previews"]["drive_available"] == 4

        st_nova, _, data_nova = req("/api/photo/original?image=nova_strana.jpg", cookie=session_cookie)
        assert st_nova == 200
        assert data_nova == nova_bytes
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    # 7. DEMO=1 musí Google Disk vždy ignorovat i při nastaveném GDRIVE_FOLDER_ID
    monkeypatch.setenv("GDRIVE_FOLDER_ID", "drv_root")
    demo_server, demo_url = prohlizec.create_web_server(output, inbox, port=0, demo_mode=True)
    demo_thread = threading.Thread(target=demo_server.serve_forever, daemon=True)
    demo_thread.start()
    demo_base = demo_url.rsplit("/", 2)[0]
    try:
        with urllib.request.urlopen(f"{demo_base}/api/auth/config", timeout=5) as resp:
            d_cfg = json.loads(resp.read().decode("utf-8"))
            assert d_cfg["originals_available"] is False
        try:
            urllib.request.urlopen(f"{demo_base}/api/photo/original?image=v_gcs.jpg", timeout=5)
            pytest.fail("V DEMO=1 nesmí být /api/photo/original dostupné")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        demo_server.shutdown()
        demo_server.server_close()
        demo_thread.join(timeout=2)


def test_drive_modes_original_only_and_drive_only(tmp_path):
    inbox = tmp_path / "web_nahledy"
    output = tmp_path / "hotovo"
    inbox.mkdir()
    output.mkdir()
    _write_record(output, "v_gcs.jpg")
    _write_record(output, "jen_disk.jpg")

    gcs_preview = _make_jpeg_bytes(400, 300, (10, 20, 30))
    drive_orig = _make_jpeg_bytes(1400, 700, (50, 80, 20))

    fake_gcs_session = _FakeGcsSession(
        {
            "hotovo/v_gcs.json": ((output / "v_gcs.json").read_bytes(), "application/json"),
            "hotovo/jen_disk.json": ((output / "jen_disk.json").read_bytes(), "application/json"),
            "web_nahledy/v_gcs.jpg": (gcs_preview, "image/jpeg"),
        }
    )
    fake_gcs = gcs_store.GcsStore("gs://archiv-bucket", session=fake_gcs_session)
    drive_folders = {
        "drv_root": [
            {"id": "d_1", "name": "v_gcs.jpg", "mimeType": "image/jpeg", "size": str(len(drive_orig))},
            {"id": "d_2", "name": "jen_disk.jpg", "mimeType": "image/jpeg", "size": str(len(drive_orig))},
        ]
    }
    drive_contents = {
        "d_1": (drive_orig, "image/jpeg"),
        "d_2": (drive_orig, "image/jpeg"),
    }

    # 1) original_only: preview pro jen_disk.jpg se z Disku NEBERE (vrátí 404), ale /api/photo/original funguje
    drv_orig_only = drive_store.DriveStore("drv_root", mode="original_only", session=_FakeDriveSession(drive_folders, drive_contents))
    srv1, url1 = prohlizec.create_web_server(output, inbox, port=0, gcs=fake_gcs, drive=drv_orig_only)
    t1 = threading.Thread(target=srv1.serve_forever, daemon=True)
    t1.start()
    base1 = url1.rsplit("/", 2)[0]
    try:
        try:
            urllib.request.urlopen(f"{base1}/web_nahledy/jen_disk.jpg", timeout=5)
            pytest.fail("V režimu original_only nesmí být náhled brán z Disku")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
        with urllib.request.urlopen(f"{base1}/api/photo/original?image=jen_disk.jpg", timeout=5) as resp:
            assert resp.status == 200
            assert resp.read() == drive_orig
    finally:
        srv1.shutdown()
        srv1.server_close()
        t1.join(timeout=2)

    # 2) drive_only: ignoruje GCS náhledy (v_gcs.jpg z GCS) a vždy generuje náhled z Disku
    drv_only = drive_store.DriveStore("drv_root", mode="drive_only", session=_FakeDriveSession(drive_folders, drive_contents))
    srv2, url2 = prohlizec.create_web_server(output, inbox, port=0, gcs=fake_gcs, drive=drv_only)
    t2 = threading.Thread(target=srv2.serve_forever, daemon=True)
    t2.start()
    base2 = url2.rsplit("/", 2)[0]
    try:
        with urllib.request.urlopen(f"{base2}/web_nahledy/v_gcs.jpg", timeout=5) as resp:
            assert resp.status == 200
            data = resp.read()
            assert data != gcs_preview
            with Image.open(io.BytesIO(data)) as img:
                assert img.size == (1400, 700)
    finally:
        srv2.shutdown()
        srv2.server_close()
        t2.join(timeout=2)


def test_drive_store_rejects_non_raster_original_types(tmp_path):
    inbox = tmp_path / "web_nahledy"
    output = tmp_path / "hotovo"
    inbox.mkdir()
    output.mkdir()
    _write_record(output, "podvrzene_html.jpg")

    valid_jpg = _make_jpeg_bytes(40, 30)
    valid_heic = _make_heic_bytes(40, 30)
    png_buf = io.BytesIO()
    Image.new("RGB", (20, 20), (10, 20, 30)).save(png_buf, format="PNG")
    valid_png = png_buf.getvalue()
    webp_buf = io.BytesIO()
    Image.new("RGB", (20, 20), (30, 20, 10)).save(webp_buf, format="WEBP")
    valid_webp = webp_buf.getvalue()
    gif_buf = io.BytesIO()
    Image.new("RGB", (20, 20), (20, 30, 10)).save(gif_buf, format="GIF")
    valid_gif = gif_buf.getvalue()

    session = _FakeDriveSession(
        folders={
            "root_1": [
                {"id": "f_html_hdr", "name": "podvrzene_html.jpg", "mimeType": "image/jpeg", "size": "40"},
                {"id": "f_svg_hdr", "name": "vektor.jpg", "mimeType": "image/jpeg", "size": "40"},
                {"id": "f_html_meta", "name": "meta_html.jpg", "mimeType": "text/html", "size": "40"},
                {"id": "f_svg_meta", "name": "meta_svg.jpg", "mimeType": "image/svg+xml", "size": "40"},
                {"id": "f_html_heic", "name": "falesny.heic", "mimeType": "image/heic", "size": "40"},
                {"id": "f_bin_html", "name": "bin_html.jpg", "mimeType": "application/octet-stream", "size": "40"},
                {"id": "f_bin_jpg", "name": "bin_ok.jpg", "mimeType": "application/octet-stream", "size": str(len(valid_jpg))},
                {"id": "f_heic_as_jpg", "name": "mobil_spatne_mime.heic", "mimeType": "image/jpeg", "size": str(len(valid_heic))},
                {"id": "f_jpg_alias", "name": "alias.jpg", "mimeType": "image/jpg", "size": str(len(valid_jpg))},
                {"id": "f_png", "name": "ok.png", "mimeType": "image/png", "size": str(len(valid_png))},
                {"id": "f_webp", "name": "ok.webp", "mimeType": "image/webp", "size": str(len(valid_webp))},
                {"id": "f_gif", "name": "ok.gif", "mimeType": "image/gif", "size": str(len(valid_gif))},
            ]
        },
        contents={
            "f_html_hdr": (b"<script>alert(1)</script>", "text/html; charset=utf-8"),
            "f_svg_hdr": (b"<svg onload=alert(1)></svg>", "image/svg+xml"),
            "f_html_meta": (b"<script>alert(2)</script>", "application/octet-stream"),
            "f_svg_meta": (b"<svg onload=alert(2)></svg>", "application/octet-stream"),
            "f_html_heic": (b"<script>alert(3)</script>", "image/heic"),
            "f_bin_html": (b"<html><body>x</body></html>", "application/octet-stream"),
            "f_bin_jpg": (valid_jpg, "application/octet-stream"),
            "f_heic_as_jpg": (valid_heic, "image/jpeg"),
            "f_jpg_alias": (valid_jpg, "image/jpg"),
            "f_png": (valid_png, "image/png"),
            "f_webp": (valid_webp, "image/webp"),
            "f_gif": (valid_gif, "image/gif"),
        },
    )
    store = drive_store.DriveStore("root_1", session=session)

    for bad_name in ("podvrzene_html.jpg", "vektor.jpg", "meta_html.jpg", "meta_svg.jpg", "falesny.heic", "bin_html.jpg"):
        with pytest.raises(drive_store.DriveUnsupportedMediaTypeError):
            store.fetch_original_image(bad_name)

    assert store.fetch_original_image("bin_ok.jpg") == (valid_jpg, "image/jpeg")
    converted_data, converted_ctype = store.fetch_original_image("mobil_spatne_mime.heic")
    assert converted_ctype == "image/jpeg"
    with Image.open(io.BytesIO(converted_data)) as img:
        assert img.format == "JPEG"
        assert img.size == (40, 30)
    assert store.fetch_original_image("alias.jpg") == (valid_jpg, "image/jpeg")
    assert store.fetch_original_image("ok.png") == (valid_png, "image/png")
    assert store.fetch_original_image("ok.webp") == (valid_webp, "image/webp")
    assert store.fetch_original_image("ok.gif") == (valid_gif, "image/gif")

    srv, url = prohlizec.create_web_server(output, inbox, port=0, drive=store)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = url.rsplit("/", 2)[0]
    try:
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"{base}/api/photo/original?image=podvrzene_html.jpg", timeout=5)
        assert exc_info.value.code == 415
        body = exc_info.value.read()
        assert b"<script>" not in body
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=2)


