"""Volitelné čtení originálních fotografií ze sdílené složky na Google Disku přes Service Account.

Používá Google Drive REST API v3 přes `google.auth` a `AuthorizedSession` (bez dalších závislostí)
s minimálním oprávněním `drive.readonly`.
"""
from __future__ import annotations

import io
import mimetypes
import os
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

import google.auth
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account
from PIL import Image, ImageOps, UnidentifiedImageError

import gcs_store
import modely  # noqa: F401 - registruje HEIC/HEIF opener přes pillow_heif
import nahledy

DRIVE_READONLY_SCOPE = "https://www.googleapis.com/auth/drive.readonly"
DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
DRIVE_FOLDER_MIME = "application/vnd.google-apps.folder"
VALID_DRIVE_MODES = ("fallback", "original_only", "drive_only")
DEFAULT_DRIVE_MODE = "fallback"
DEFAULT_INDEX_TTL_SECONDS = 600
DEFAULT_MAX_IMAGE_BYTES = 30 * 1024 * 1024  # 30 MiB
DEFAULT_MAX_SUBFOLDER_DEPTH = 6
ALLOWED_ORIGINAL_IMAGE_MIME_TYPES = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/webp",
    }
)
_HEIF_MIME_TYPES = frozenset(
    {
        "image/heic",
        "image/heif",
        "image/heic-sequence",
        "image/heif-sequence",
    }
)
_PIL_FORMAT_TO_MIME = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "GIF": "image/gif",
    "WEBP": "image/webp",
}
_FOLDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,128}$")


def _sniff_raster_mime(data: bytes) -> str | None:
    """Ověří podle skutečného obsahu, zda jde o povolený rastrový obrázek."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt = (img.format or "").upper()
    except (UnidentifiedImageError, OSError):
        return None
    return _PIL_FORMAT_TO_MIME.get(fmt)


class DriveError(RuntimeError):
    """Chyba komunikace s Google Drive API."""


class DriveFileTooLargeError(DriveError):
    """Soubor na Google Disku překročil povolený velikostní limit."""


class DriveUnsupportedMediaTypeError(DriveError):
    """Soubor na Google Disku nemá povolený rastrový formát obrázku."""


def convert_image_bytes_to_jpeg(
    data: bytes,
    *,
    max_edge: int | None = None,
    quality: int = 92,
) -> bytes:
    """Převede bajty obrázku (včetně HEIC/HEIF) na JPEG se správnou EXIF orientací."""
    with Image.open(io.BytesIO(data)) as raw_img:
        img = ImageOps.exif_transpose(raw_img)
        if img.mode != "RGB":
            img = img.convert("RGB")
        if max_edge is not None and max(img.size) > max_edge:
            img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()


def _parse_bool(raw: str, *, default: bool) -> bool:
    val = str(raw or "").strip().lower()
    if not val:
        return default
    if val in ("1", "true", "yes", "on", "ano"):
        return True
    if val in ("0", "false", "no", "off", "ne"):
        return False
    raise ValueError(f"Neplatná logická hodnota: {raw!r}")


def _parse_int(raw: str, *, default: int, name: str, minimum: int = 0) -> int:
    val = str(raw or "").strip()
    if not val:
        return default
    try:
        parsed = int(val)
    except ValueError as exc:
        raise ValueError(f"Proměnná {name} musí být celé číslo (získáno {raw!r}).") from exc
    if parsed < minimum:
        raise ValueError(f"Proměnná {name} musí být alespoň {minimum} (získáno {parsed}).")
    return parsed


class DriveStore:
    """Read-only klient pro načítání originálních fotografií ze sdílené složky na Google Disku."""

    def __init__(
        self,
        folder_id: str,
        *,
        mode: str = DEFAULT_DRIVE_MODE,
        credentials_file: str = "",
        include_subfolders: bool = True,
        index_ttl_seconds: int = DEFAULT_INDEX_TTL_SECONDS,
        max_image_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
        max_depth: int = DEFAULT_MAX_SUBFOLDER_DEPTH,
        session: Any = None,
        timeout: float = 45.0,
    ):
        clean_folder = str(folder_id or "").strip()
        if not _FOLDER_ID_RE.fullmatch(clean_folder):
            raise ValueError(
                f"Neplatné GDRIVE_FOLDER_ID ({folder_id!r}): povoleny jsou jen znaky A-Z, a-z, 0-9, '_' a '-'."
            )
        clean_mode = str(mode or DEFAULT_DRIVE_MODE).strip().lower()
        if clean_mode not in VALID_DRIVE_MODES:
            raise ValueError(
                f"Neplatný GDRIVE_MODE ({mode!r}): povoleno {', '.join(VALID_DRIVE_MODES)}."
            )
        if int(index_ttl_seconds) < 0:
            raise ValueError("GDRIVE_INDEX_TTL_SECONDS nesmí být záporné.")
        if int(max_image_bytes) < 1024:
            raise ValueError("GDRIVE_MAX_IMAGE_BYTES musí být alespoň 1024 bajtů.")
        if int(max_depth) < 0:
            raise ValueError("Maximální hloubka podsložek nesmí být záporná.")

        self.folder_id = clean_folder
        self.mode = clean_mode
        self.credentials_file = str(credentials_file or "").strip()
        self.include_subfolders = bool(include_subfolders)
        self.index_ttl_seconds = int(index_ttl_seconds)
        self.max_image_bytes = int(max_image_bytes)
        self.max_depth = int(max_depth)
        self._session = session
        self._session_lock = threading.Lock()
        self._index_lock = threading.Lock()
        self._index: dict[str, dict[str, Any]] | None = None
        self._index_loaded_at: float = 0.0
        self.timeout = float(timeout)

    def _get_session(self):
        if self._session is not None:
            return self._session
        with self._session_lock:
            if self._session is None:
                if self.credentials_file:
                    creds_path = Path(self.credentials_file)
                    if not creds_path.is_file():
                        raise DriveError(f"Soubor s klíčem Service Accountu neexistuje: {creds_path}")
                    credentials = service_account.Credentials.from_service_account_file(
                        str(creds_path),
                        scopes=[DRIVE_READONLY_SCOPE],
                    )
                else:
                    credentials, _ = google.auth.default(scopes=[DRIVE_READONLY_SCOPE])
                self._session = AuthorizedSession(credentials)
        return self._session

    def _list_folder_children(self, folder_id: str) -> list[dict[str, Any]]:
        if not _FOLDER_ID_RE.fullmatch(folder_id):
            return []
        url = f"{DRIVE_API_BASE}/files"
        session = self._get_session()
        items: list[dict[str, Any]] = []
        page_token: str | None = None

        while True:
            params: dict[str, Any] = {
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": "nextPageToken, files(id, name, mimeType, size, modifiedTime)",
                "pageSize": 1000,
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if page_token:
                params["pageToken"] = page_token
            resp = session.get(url, params=params, timeout=self.timeout)
            if resp.status_code >= 400:
                raise DriveError(
                    f"Chyba při výpisu Google Disku ({resp.status_code}): {getattr(resp, 'text', '')}"
                )
            payload = resp.json() or {}
            items.extend(payload.get("files") or [])
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        return items

    def invalidate_index(self) -> None:
        """Zneplatní lokální index názvů souborů na Google Disku."""
        with self._index_lock:
            self._index = None
            self._index_loaded_at = 0.0

    def refresh_index(self, *, force: bool = False) -> dict[str, dict[str, Any]]:
        """Načte a nacachuje mapování název souboru -> metadata ze sdílené složky na Disku."""
        with self._index_lock:
            if (
                not force
                and self._index is not None
                and self.index_ttl_seconds > 0
                and (time.monotonic() - self._index_loaded_at) < self.index_ttl_seconds
            ):
                return dict(self._index)

            new_index: dict[str, dict[str, Any]] = {}
            visited_folders: set[str] = {self.folder_id}
            queue: deque[tuple[str, int]] = deque([(self.folder_id, 0)])

            while queue:
                cur_folder, depth = queue.popleft()
                for raw in self._list_folder_children(cur_folder):
                    fid = str(raw.get("id") or "").strip()
                    name = str(raw.get("name") or "")
                    mime = str(raw.get("mimeType") or "")
                    if not fid:
                        continue
                    if mime == DRIVE_FOLDER_MIME:
                        if self.include_subfolders and depth < self.max_depth and fid not in visited_folders:
                            visited_folders.add(fid)
                            queue.append((fid, depth + 1))
                        continue
                    if mime.startswith("application/vnd.google-apps."):
                        continue
                    if not gcs_store._is_safe_flat_name(name):
                        continue

                    raw_size = raw.get("size")
                    size_val = int(raw_size) if raw_size not in (None, "") else None
                    modified = str(raw.get("modifiedTime") or "")
                    entry = {
                        "id": fid,
                        "name": name,
                        "mimeType": mime,
                        "size": size_val,
                        "modifiedTime": modified,
                        "depth": depth,
                    }
                    prev = new_index.get(name)
                    if prev is None:
                        new_index[name] = entry
                    elif depth < prev["depth"] or (depth == prev["depth"] and modified > prev["modifiedTime"]):
                        new_index[name] = entry

            self._index = new_index
            self._index_loaded_at = time.monotonic()
            return dict(new_index)

    def list_image_names(self) -> set[str]:
        """Vrátí množinu názvů souborů dostupných ve sdílené složce na Google Disku."""
        return set(self.refresh_index().keys())

    def _find_entry(self, candidates: tuple[str, ...]) -> dict[str, Any] | None:
        index = self.refresh_index()
        for name in candidates:
            if name in index:
                return index[name]
        with self._index_lock:
            age = time.monotonic() - self._index_loaded_at
        if age >= 15.0:
            index = self.refresh_index(force=True)
            for name in candidates:
                if name in index:
                    return index[name]
        return None

    def _download_file_bytes(self, file_meta: dict[str, Any]) -> tuple[bytes, str] | None:
        meta_size = file_meta.get("size")
        if meta_size is not None and int(meta_size) > self.max_image_bytes:
            raise DriveFileTooLargeError(
                f"Soubor '{file_meta['name']}' má {int(meta_size)} B (limit {self.max_image_bytes} B)."
            )
        url = f"{DRIVE_API_BASE}/files/{quote(file_meta['id'], safe='')}"
        resp = self._get_session().get(
            url,
            params={"alt": "media", "supportsAllDrives": "true"},
            timeout=self.timeout,
            stream=True,
        )
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise DriveError(
                f"Chyba při stahování souboru '{file_meta['name']}' z Google Disku ({resp.status_code}): "
                f"{getattr(resp, 'text', '')}"
            )

        iter_content = getattr(resp, "iter_content", None)
        if callable(iter_content):
            buf = bytearray()
            try:
                for chunk in iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    if len(buf) + len(chunk) > self.max_image_bytes:
                        raise DriveFileTooLargeError(
                            f"Soubor '{file_meta['name']}' překročil velikostní limit {self.max_image_bytes} B."
                        )
                    buf.extend(chunk)
            finally:
                close_fn = getattr(resp, "close", None)
                if callable(close_fn):
                    close_fn()
            data = bytes(buf)
        else:
            data = bytes(resp.content)
            if len(data) > self.max_image_bytes:
                raise DriveFileTooLargeError(
                    f"Soubor '{file_meta['name']}' překročil velikostní limit {self.max_image_bytes} B."
                )

        headers = getattr(resp, "headers", None) or {}
        content_type = str(headers.get("Content-Type") or "").split(";", 1)[0].strip()
        if not content_type or content_type == "application/octet-stream":
            meta_mime = str(file_meta.get("mimeType") or "").strip()
            guessed, _ = mimetypes.guess_type(file_meta["name"])
            content_type = meta_mime or guessed or "application/octet-stream"
        return data, content_type

    def fetch_original_image(self, filename: str) -> tuple[bytes, str] | None:
        """Stáhne originální fotografii z Google Disku (HEIC/HEIF převede na plnorozlišovací JPEG)."""
        if not gcs_store._is_safe_flat_name(filename):
            return None
        entry = self._find_entry((filename,))
        if entry is None:
            return None
        dl = self._download_file_bytes(entry)
        if dl is None:
            return None
        data, content_type = dl
        suffix = Path(entry["name"]).suffix.lower()
        ct_lower = content_type.split(";", 1)[0].strip().lower()
        if ct_lower == "image/jpg":
            ct_lower = "image/jpeg"
        if suffix in (".heic", ".heif") or ct_lower in _HEIF_MIME_TYPES:
            if ct_lower not in _HEIF_MIME_TYPES and ct_lower not in ALLOWED_ORIGINAL_IMAGE_MIME_TYPES and ct_lower != "application/octet-stream":
                raise DriveUnsupportedMediaTypeError(
                    f"Nepovolený typ obsahu '{content_type or 'neznámý'}' u souboru '{entry['name']}'. "
                    "Originály musí být rastrový obrázek (JPEG, PNG, GIF, WebP nebo HEIC/HEIF)."
                )
            try:
                return convert_image_bytes_to_jpeg(data, max_edge=None, quality=92), "image/jpeg"
            except (UnidentifiedImageError, OSError) as exc:
                raise DriveUnsupportedMediaTypeError(
                    f"Soubor '{entry['name']}' není platný obrázek HEIC/HEIF."
                ) from exc
        if ct_lower == "application/octet-stream":
            sniffed = _sniff_raster_mime(data)
            if sniffed is not None:
                return data, sniffed
        if ct_lower not in ALLOWED_ORIGINAL_IMAGE_MIME_TYPES:
            raise DriveUnsupportedMediaTypeError(
                f"Nepovolený typ obsahu '{content_type or 'neznámý'}' u souboru '{entry['name']}'. "
                "Originály musí být rastrový obrázek (JPEG, PNG, GIF, WebP nebo HEIC/HEIF)."
            )
        return data, ct_lower

    def fetch_preview_image(
        self,
        filename: str,
        *,
        max_edge: int = nahledy.DEFAULT_MAX_EDGE,
        quality: int = nahledy.DEFAULT_QUALITY,
    ) -> tuple[bytes, str] | None:
        """Stáhne fotografii z Google Disku a zmenší ji na webový JPEG náhled."""
        if not gcs_store._is_safe_flat_name(filename):
            return None
        candidates = (filename, filename[:-4]) if filename.lower().endswith(".jpg") else (filename,)
        entry = self._find_entry(candidates)
        if entry is None:
            return None
        dl = self._download_file_bytes(entry)
        if dl is None:
            return None
        data, _ = dl
        return convert_image_bytes_to_jpeg(data, max_edge=max_edge, quality=quality), "image/jpeg"


def create_drive_store_from_env(env: Mapping[str, str] | None = None) -> DriveStore | None:
    """Pokud je nastaveno GDRIVE_FOLDER_ID, vrátí nakonfigurovanou instanci DriveStore, jinak None."""
    source = os.environ if env is None else env
    folder_id = str(source.get("GDRIVE_FOLDER_ID") or "").strip()
    if not folder_id:
        return None
    mode = str(source.get("GDRIVE_MODE") or DEFAULT_DRIVE_MODE).strip().lower()
    credentials_file = str(source.get("GDRIVE_CREDENTIALS_FILE") or "").strip()
    include_subfolders = _parse_bool(source.get("GDRIVE_INCLUDE_SUBFOLDERS", ""), default=True)
    ttl = _parse_int(
        source.get("GDRIVE_INDEX_TTL_SECONDS", ""),
        default=DEFAULT_INDEX_TTL_SECONDS,
        name="GDRIVE_INDEX_TTL_SECONDS",
        minimum=0,
    )
    max_bytes = _parse_int(
        source.get("GDRIVE_MAX_IMAGE_BYTES", ""),
        default=DEFAULT_MAX_IMAGE_BYTES,
        name="GDRIVE_MAX_IMAGE_BYTES",
        minimum=1024,
    )
    return DriveStore(
        folder_id,
        mode=mode,
        credentials_file=credentials_file,
        include_subfolders=include_subfolders,
        index_ttl_seconds=ttl,
        max_image_bytes=max_bytes,
    )
