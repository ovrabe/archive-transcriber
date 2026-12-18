"""Načítání a synchronizace dat z Google Cloud Storage přes JSON API v1 (bez google-cloud-storage)."""
from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

import google.auth
from google.auth.transport.requests import AuthorizedSession

import korpus
import nasad_data

GCS_SCOPE = "https://www.googleapis.com/auth/devstorage.read_write"
GCS_API_BASE = "https://storage.googleapis.com/storage/v1"
GCS_UPLOAD_BASE = "https://storage.googleapis.com/upload/storage/v1"


def parse_gcs_uri(uri: str) -> tuple[str, str]:
    """Rozdělí GCS URI nebo název bucketu na dvojici (bucket, prefix)."""
    normalized = nasad_data.normalize_gcs_uri(uri)
    body = normalized.removeprefix("gs://")
    if "/" in body:
        bucket, prefix = body.split("/", 1)
        return bucket, prefix.strip("/")
    return body, ""


def _is_safe_flat_name(name: str) -> bool:
    """Povolí jen plochý název souboru bez lomítek, traversalů a skrytých souborů."""
    if not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name or ".." in name:
        return False
    if name.startswith("."):
        return False
    return True


def _local_md5_b64(path: Path) -> str:
    """Spočítá base64 MD5 kontrolní součet lokálního souboru (shodný formát jako GCS md5Hash)."""
    digest = hashlib.md5()
    with path.open("rb") as fh:
        while chunk := fh.read(65536):
            digest.update(chunk)
    return base64.b64encode(digest.digest()).decode("ascii")


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_path, dest)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _is_allowed_hotovo_file(name: str) -> bool:
    if not _is_safe_flat_name(name):
        return False
    if name in ("prohlizec.html", "_davka.json"):
        return False
    if name.endswith((".tmp", ".db-wal", ".db-shm", ".db-journal")):
        return False
    return name == korpus.DB_FILENAME or name.endswith(".json")


class GcsStore:
    """Klient pro čtení listin, korpus.db, náhledů a ukládání aliasů v Google Cloud Storage."""

    def __init__(self, bucket_uri: str, *, session: Any = None, timeout: float = 30.0):
        self.bucket_uri = nasad_data.normalize_gcs_uri(bucket_uri)
        self.bucket_name, self.prefix = parse_gcs_uri(self.bucket_uri)
        self._session = session
        self._session_lock = threading.Lock()
        self.timeout = float(timeout)

    def _get_session(self):
        if self._session is not None:
            return self._session
        with self._session_lock:
            if self._session is None:
                credentials, _ = google.auth.default(scopes=[GCS_SCOPE])
                self._session = AuthorizedSession(credentials)
        return self._session

    def _obj(self, subdir: str, filename: str = "") -> str:
        parts = [p for p in (self.prefix, subdir.strip("/"), filename.lstrip("/")) if p]
        return "/".join(parts)

    def list_objects(self, subdir: str) -> list[dict[str, Any]]:
        """Vrátí seznam objektů v podsložce bucketu včetně relativního názvu."""
        dir_prefix = f"{self._obj(subdir)}/"
        url = f"{GCS_API_BASE}/b/{self.bucket_name}/o"
        session = self._get_session()
        items: list[dict[str, Any]] = []
        page_token: str | None = None

        while True:
            params: dict[str, Any] = {"prefix": dir_prefix}
            if page_token:
                params["pageToken"] = page_token
            resp = session.get(url, params=params, timeout=self.timeout)
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"Chyba při výpisu GCS objektů ({resp.status_code}): {getattr(resp, 'text', '')}"
                )
            payload = resp.json() or {}
            for raw in payload.get("items") or []:
                full_name = str(raw.get("name") or "")
                if not full_name.startswith(dir_prefix):
                    continue
                rel_name = full_name[len(dir_prefix):]
                if not rel_name:
                    continue
                items.append(
                    {
                        "name": full_name,
                        "rel_name": rel_name,
                        "size": int(raw.get("size") or 0),
                        "md5Hash": str(raw.get("md5Hash") or ""),
                        "contentType": str(raw.get("contentType") or ""),
                    }
                )
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        return items

    def download_bytes(self, object_name: str) -> tuple[bytes, str] | None:
        """Stáhne objekt z GCS; pokud neexistuje (404), vrátí None."""
        encoded = quote(object_name, safe="")
        url = f"{GCS_API_BASE}/b/{self.bucket_name}/o/{encoded}"
        resp = self._get_session().get(url, params={"alt": "media"}, timeout=self.timeout)
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise RuntimeError(
                f"Chyba při stahování GCS objektu '{object_name}' ({resp.status_code}): "
                f"{getattr(resp, 'text', '')}"
            )
        headers = getattr(resp, "headers", None) or {}
        content_type = str(headers.get("Content-Type") or "application/octet-stream")
        return bytes(resp.content), content_type

    def upload_bytes(
        self,
        object_name: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ) -> None:
        """Nahraje bajty do zadaného objektu v GCS."""
        url = f"{GCS_UPLOAD_BASE}/b/{self.bucket_name}/o"
        resp = self._get_session().post(
            url,
            params={"uploadType": "media", "name": object_name},
            data=data,
            headers={"Content-Type": content_type},
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            raise RuntimeError(
                f"Chyba při nahrávání GCS objektu '{object_name}' ({resp.status_code}): "
                f"{getattr(resp, 'text', '')}"
            )

    def sync_hotovo_to_local(self, output_dir: Path) -> dict[str, int]:
        """Stáhne JSON záznamy, aliasy.json a korpus.db z GCS do lokální složky."""
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        downloaded = 0
        skipped = 0
        for item in self.list_objects("hotovo"):
            rel_name = item["rel_name"]
            if not _is_allowed_hotovo_file(rel_name):
                continue
            dest = output_dir / rel_name
            remote_md5 = item.get("md5Hash") or ""
            if dest.is_file() and remote_md5 and _local_md5_b64(dest) == remote_md5:
                skipped += 1
                continue
            result = self.download_bytes(item["name"])
            if result is None:
                continue
            _atomic_write_bytes(dest, result[0])
            downloaded += 1
        return {"downloaded": downloaded, "skipped": skipped, "total": downloaded + skipped}

    def list_preview_names(self) -> set[str]:
        """Vrátí množinu dostupných webových náhledů ve složce web_nahledy/."""
        return {
            item["rel_name"]
            for item in self.list_objects("web_nahledy")
            if _is_safe_flat_name(item["rel_name"])
        }

    def sync_previews_to_local(self, inbox_dir: Path) -> dict[str, int]:
        """Volitelně stáhne všechny webové náhledy do lokální složky."""
        inbox_dir = Path(inbox_dir)
        inbox_dir.mkdir(parents=True, exist_ok=True)
        downloaded = 0
        skipped = 0
        for item in self.list_objects("web_nahledy"):
            rel_name = item["rel_name"]
            if not _is_safe_flat_name(rel_name):
                continue
            dest = inbox_dir / rel_name
            remote_md5 = item.get("md5Hash") or ""
            if dest.is_file() and remote_md5 and _local_md5_b64(dest) == remote_md5:
                skipped += 1
                continue
            result = self.download_bytes(item["name"])
            if result is None:
                continue
            _atomic_write_bytes(dest, result[0])
            downloaded += 1
        return {"downloaded": downloaded, "skipped": skipped, "total": downloaded + skipped}

    def fetch_preview_image(self, filename: str) -> tuple[bytes, str] | None:
        """Stáhne jeden webový náhled z GCS pro on-demand HTTP odpověď."""
        if not _is_safe_flat_name(filename):
            return None
        result = self.download_bytes(self._obj("web_nahledy", filename))
        if result is None:
            return None
        data, content_type = result
        if not content_type or content_type == "application/octet-stream":
            guessed, _ = mimetypes.guess_type(filename)
            content_type = guessed or "image/jpeg"
        return data, content_type

    def _upload_hotovo_json(self, output_dir: Path, filename: str) -> None:
        file_path = Path(output_dir) / filename
        if not file_path.is_file():
            raise FileNotFoundError(f"Soubor {file_path} neexistuje.")
        self.upload_bytes(
            self._obj("hotovo", filename),
            file_path.read_bytes(),
            content_type="application/json; charset=utf-8",
        )

    def upload_aliases(self, output_dir: Path) -> None:
        """Nahraje lokální aliasy.json zpět do GCS, aby se úpravy z UI neztratily."""
        self._upload_hotovo_json(output_dir, korpus.ALIASES_FILENAME)

    def upload_bundles(self, output_dir: Path) -> None:
        """Nahraje lokální svazky.json zpět do GCS, aby se úpravy z UI neztratily."""
        self._upload_hotovo_json(output_dir, korpus.BUNDLES_FILENAME)


def create_gcs_store_from_env(env: Mapping[str, str] | None = None) -> GcsStore | None:
    """Pokud je nastaveno GCS_BUCKET, vrátí instanci GcsStore, jinak None."""
    source = os.environ if env is None else env
    raw = str(source.get("GCS_BUCKET") or "").strip()
    if not raw:
        return None
    return GcsStore(raw)
