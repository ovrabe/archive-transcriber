"""Bezpečná synchronizace dat do Google Cloud Storage pro soukromý Cloud Run.

Postup nasazení:
1. Inkrementálně doplní webové náhledy do web_nahledy/ (max 2000 px, pod 5 GB Always Free).
2. Stáhne aktuální hotovo/aliasy.json z GCS a sloučí ho s lokálním (úpravy z UI v cloudu vyhrávají).
3. Přestaví hotovo/korpus.db a inkrementálně dopočítá embeddingy (rag.py --jen-index).
4. Zkontroluje celkový objem dat a nahraje web_nahledy/ i hotovo/ do GCS přes gcloud storage rsync.

Spuštění:  python nasad_data.py --bucket gs://muj-archiv-bucket [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from dotenv import load_dotenv

import korpus
import nahledy
import rag

PROJECT_DIR = Path(__file__).parent
GCS_RSYNC_HOTOVO_EXCLUDE = r"(^|/)(\.DS_Store|_nahledy/.*|prohlizec\.html|_davka\.json|.*\.md|.*\.csv|.*\.tmp|.*\.db-(wal|shm|journal))$"
GCS_RSYNC_HOTOVO_GENERATION_EXCLUDE = (
    r"(^|/)(\.DS_Store|_nahledy/.*|prohlizec\.html|_davka\.json|"
    r"aliasy\.json|svazky\.json|.*\.md|.*\.csv|.*\.tmp|.*\.db-(wal|shm|journal))$"
)
GCS_RSYNC_NAHLEDY_EXCLUDE = r"(^|/)(\.DS_Store|.*\.tmp)$"


class GcsError(RuntimeError):
    """Chyba komunikace s Google Cloud Storage."""


class GcsNotFoundError(GcsError):
    """Požadovaný objekt v Google Cloud Storage neexistuje."""


class GcsPreconditionError(GcsError):
    """Objekt v Google Cloud Storage byl mezitím změněn (nesouhlasí generace objektu)."""


def normalize_gcs_uri(bucket: str) -> str:
    """Normalizuje název bucketu nebo URI na tvar gs://bucket[/prefix] bez koncového lomítka."""
    raw = str(bucket or "").strip()
    if not raw:
        raise ValueError("Chybí název GCS bucketu (zadejte --bucket nebo proměnnou GCS_BUCKET).")
    body = raw[5:] if raw.startswith("gs://") else raw
    body = body.strip("/")
    if not body:
        raise ValueError(f"Neplatná adresa GCS bucketu: {bucket!r}")
    return f"gs://{body}"


def parse_aliases_payload(raw: dict) -> dict[str, dict[str, str]]:
    """Vyčistí a normalizuje JSON objekt aliasů do kanonického členěného slovníku."""
    if not isinstance(raw, dict):
        raise ValueError("aliasy.json musí obsahovat JSON objekt.")
    result = {t: {} for t in korpus.ENTITY_TYPES}
    for entity_type in korpus.ENTITY_TYPES:
        bucket = raw.get(entity_type)
        if not isinstance(bucket, dict):
            continue
        for src, dst in bucket.items():
            s = korpus.clean_text(src)
            d = korpus.clean_text(dst)
            if s and d:
                result[entity_type][s] = d
    return result


def load_aliases_file(path: Path) -> dict[str, dict[str, str]]:
    """Načte aliasy.json ze zadané cesty; neexistující soubor vrátí jako prázdný slovník."""
    path = Path(path)
    if not path.exists():
        return {t: {} for t in korpus.ENTITY_TYPES}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Neplatný JSON v {path.name}: {exc}") from exc
    return parse_aliases_payload(raw)


def _normalize_bucket_entries(entries: dict | None) -> dict[str, tuple[str, str]]:
    """Převede bucket aliasů na mapu folded_source -> (source, target) bez sebereferencí."""
    cleaned: dict[str, tuple[str, str]] = {}
    if not isinstance(entries, dict):
        return cleaned
    for src, dst in entries.items():
        s = korpus.clean_text(src)
        d = korpus.clean_text(dst)
        sf = korpus.fold_text(s)
        df = korpus.fold_text(d)
        if not s or not d or not sf or not df or sf == df:
            continue
        cleaned[sf] = (s, d)
    return cleaned


def _sorted_bucket(entries: dict[str, str]) -> dict[str, str]:
    return dict(sorted(entries.items(), key=lambda kv: (korpus.fold_text(kv[0]), kv[0])))


def merge_aliases(local_aliases: dict, remote_aliases: dict) -> tuple[dict[str, dict[str, str]], dict]:
    """Sloučí lokální a vzdálený aliasy.json tak, aby úpravy ze vzdáleného UI vždy vyhrály."""
    merged: dict[str, dict[str, str]] = {}
    conflicts: list[dict] = []
    kept_local = 0
    added_from_remote = 0
    unchanged = 0
    normalized_local: dict[str, dict[str, str]] = {}

    for entity_type in korpus.ENTITY_TYPES:
        local_map = _normalize_bucket_entries((local_aliases or {}).get(entity_type))
        remote_map = _normalize_bucket_entries((remote_aliases or {}).get(entity_type))
        normalized_local[entity_type] = _sorted_bucket({s: d for s, d in local_map.values()})

        # edges: folded_src -> (orig_src, dst, is_remote)
        edges: dict[str, tuple[str, str, bool]] = {
            rf: (r_src, r_dst, True) for rf, (r_src, r_dst) in remote_map.items()
        }

        for lf, (l_src, l_dst) in local_map.items():
            if lf in edges:
                r_src, r_dst, _ = edges[lf]
                if korpus.fold_text(l_dst) == korpus.fold_text(r_dst):
                    unchanged += 1
                else:
                    conflicts.append(
                        {
                            "entity_type": entity_type,
                            "source": r_src,
                            "local_target": l_dst,
                            "remote_target": r_dst,
                            "reason": "konflikt cíle (ponecháno vzdálené UI)",
                        }
                    )
            else:
                edges[lf] = (l_src, l_dst, False)

        # Odstranění lokálních hran, které by vytvořily cyklus (vzdálené hrany mají vždy přednost).
        for lf in [k for k, v in list(edges.items()) if not v[2]]:
            if lf not in edges:
                continue
            l_src, l_dst, _ = edges[lf]
            visited = {lf}
            cur = korpus.fold_text(l_dst)
            creates_cycle = False
            while cur in edges:
                if cur == lf:
                    creates_cycle = True
                    break
                if cur in visited:
                    break
                visited.add(cur)
                cur = korpus.fold_text(edges[cur][1])
            if creates_cycle:
                del edges[lf]
                conflicts.append(
                    {
                        "entity_type": entity_type,
                        "source": l_src,
                        "local_target": l_dst,
                        "remote_target": "",
                        "reason": "cyklus vůči vzdálenému aliasu",
                    }
                )

        # Tranzitivní zploštění řetězců (např. lokálně A → B a vzdáleně B → C dá A → C).
        flattened: dict[str, str] = {}
        for k in sorted(edges.keys(), key=lambda key: (key, edges[key][0])):
            src, dst, is_remote = edges[k]
            visited = {k}
            final_dst = dst
            while True:
                next_key = korpus.fold_text(final_dst)
                if not next_key or next_key in visited or next_key not in edges:
                    break
                visited.add(next_key)
                final_dst = edges[next_key][1]
            if korpus.fold_text(src) == korpus.fold_text(final_dst):
                continue
            flattened[src] = final_dst
            if is_remote:
                if k not in local_map:
                    added_from_remote += 1
            else:
                kept_local += 1

        merged[entity_type] = _sorted_bucket(flattened)

    total = sum(len(merged[t]) for t in korpus.ENTITY_TYPES)
    changed_local = merged != normalized_local
    report = {
        "kept_local": kept_local,
        "added_from_remote": added_from_remote,
        "unchanged": unchanged,
        "conflicts": conflicts,
        "total": total,
        "changed_local": changed_local,
    }
    return merged, report


def parse_bundles_payload(raw: dict) -> dict:
    """Vyčistí a normalizuje JSON objekt svazků do kanonické podoby."""
    return korpus.normalize_bundles_config(raw)


def load_bundles_file(path: Path) -> dict:
    """Načte svazky.json ze zadané cesty; neexistující soubor vrátí jako prázdnou konfiguraci."""
    path = Path(path)
    if not path.exists():
        return korpus._empty_bundles()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Neplatný JSON v {path.name}: {exc}") from exc
    return parse_bundles_payload(raw)


def merge_bundles(local_bundles: dict | None, remote_bundles: dict | None) -> tuple[dict, dict]:
    """Sloučí lokální a vzdálený svazky.json tak, aby úpravy ze vzdáleného UI vždy vyhrály."""
    local_norm = korpus.normalize_bundles_config(local_bundles)
    remote_norm = korpus.normalize_bundles_config(remote_bundles)

    remote_group_pages: set[str] = set()
    for grp in remote_norm["groups"]:
        remote_group_pages.update(grp["pages"])
    remote_unlinked = set(remote_norm["unlinked"])
    remote_taken = remote_group_pages | remote_unlinked

    local_by_pages = {tuple(g["pages"]): g for g in local_norm["groups"]}
    remote_by_pages = {tuple(g["pages"]): g for g in remote_norm["groups"]}

    merged_groups: list[dict] = list(remote_norm["groups"])
    used_ids = {g["id"] for g in merged_groups}
    conflicts: list[dict] = []
    kept_local = 0
    added_from_remote = 0
    unchanged = 0

    for rg in remote_norm["groups"]:
        lg = local_by_pages.get(tuple(rg["pages"]))
        if lg is not None and lg["title"] == rg["title"] and lg["note"] == rg["note"]:
            unchanged += 1
        else:
            added_from_remote += 1

    for lg in local_norm["groups"]:
        key = tuple(lg["pages"])
        if key in remote_by_pages:
            continue
        if any(p in remote_taken for p in lg["pages"]):
            conflicts.append(
                {
                    "bundle_id": lg["id"],
                    "pages": list(lg["pages"]),
                    "reason": "konflikt se vzdáleným UI (ponecháno vzdálené)",
                }
            )
            continue
        gid = lg["id"]
        if gid in used_ids:
            suffix = 2
            while f"{gid}-{suffix}" in used_ids:
                suffix += 1
            gid = f"{gid}-{suffix}"
        used_ids.add(gid)
        merged_groups.append({**lg, "id": gid})
        kept_local += 1

    merged_unlinked = sorted(
        (remote_unlinked | set(local_norm["unlinked"])),
        key=korpus._natural_image_key,
    )
    merged = korpus.normalize_bundles_config(
        {"version": 1, "groups": merged_groups, "unlinked": merged_unlinked}
    )
    changed_local = merged != local_norm
    report = {
        "kept_local": kept_local,
        "added_from_remote": added_from_remote,
        "unchanged": unchanged,
        "conflicts": conflicts,
        "total_groups": len(merged["groups"]),
        "total_unlinked": len(merged["unlinked"]),
        "changed_local": changed_local,
    }
    return merged, report


class GcloudStorageBackend:
    """Přenos dat přes oficiální CLI `gcloud storage`."""

    def __init__(self, runner=subprocess.run, which=shutil.which):
        self.runner = runner
        self.which = which

    def _run(self, args: list[str]) -> subprocess.CompletedProcess:
        if not self.which("gcloud"):
            raise GcsError(
                "Příkaz 'gcloud' nebyl nalezen. Nainstalujte Google Cloud CLI a přihlaste se přes 'gcloud auth login'."
            )
        cmd = ["gcloud", "storage", *args]
        try:
            return self.runner(cmd, capture_output=True, text=True, check=False)
        except OSError as exc:
            raise GcsError(f"Nepodařilo se spustit gcloud storage: {exc}") from exc

    def _download_hotovo_json(self, base_uri: str, filename: str, dest: Path) -> bool:
        """Stáhne hotovo/<filename> z GCS. Vrátí False jen pokud soubor ještě neexistuje."""
        bucket_name = base_uri.removeprefix("gs://").split("/", 1)[0]
        bucket_root = f"gs://{bucket_name}"

        desc = self._run(["buckets", "describe", bucket_root, "--format=value(name)"])
        if desc.returncode != 0:
            detail = (desc.stderr or desc.stdout or "").strip()
            raise GcsError(f"Nelze přistoupit k bucketu {bucket_root}: {detail or 'neznámá chyba'}")

        remote_obj = f"{base_uri}/hotovo/{filename}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        cp = self._run(["cp", remote_obj, str(dest)])
        if cp.returncode == 0:
            return True

        err_text = f"{cp.stderr or ''}\n{cp.stdout or ''}".strip()
        lowered = err_text.lower()
        if any(marker in lowered for marker in ("matched no objects", "not found", "404")):
            return False
        raise GcsError(f"Chyba při stahování {remote_obj}: {err_text or 'neznámá chyba'}")

    def download_alias_file(self, base_uri: str, dest: Path) -> bool:
        """Stáhne hotovo/aliasy.json z GCS. Vrátí False jen pokud soubor ještě neexistuje."""
        return self._download_hotovo_json(base_uri, korpus.ALIASES_FILENAME, dest)

    def download_bundles_file(self, base_uri: str, dest: Path) -> bool:
        """Stáhne hotovo/svazky.json z GCS. Vrátí False jen pokud soubor ještě neexistuje."""
        return self._download_hotovo_json(base_uri, korpus.BUNDLES_FILENAME, dest)

    def download_hotovo_json_with_generation(self, base_uri: str, filename: str, dest: Path) -> tuple[bool, str]:
        """Stáhne hotovo/<filename> z GCS v konkrétní generaci; vrátí (nalezeno, generace_nebo_'0')."""
        bucket_name = base_uri.removeprefix("gs://").split("/", 1)[0]
        bucket_root = f"gs://{bucket_name}"

        desc = self._run(["buckets", "describe", bucket_root, "--format=value(name)"])
        if desc.returncode != 0:
            detail = (desc.stderr or desc.stdout or "").strip()
            raise GcsError(f"Nelze přistoupit k bucketu {bucket_root}: {detail or 'neznámá chyba'}")

        remote_obj = f"{base_uri}/hotovo/{filename}"
        obj_desc = self._run(["objects", "describe", remote_obj, "--format=value(generation)"])
        if obj_desc.returncode != 0:
            err_text = f"{obj_desc.stderr or ''}\n{obj_desc.stdout or ''}".strip()
            lowered = err_text.lower()
            if any(marker in lowered for marker in ("matched no objects", "not found", "404")):
                return False, "0"
            raise GcsError(f"Chyba při zjišťování generace {remote_obj}: {err_text or 'neznámá chyba'}")

        raw_gen = (obj_desc.stdout or "").strip()
        generation = raw_gen.splitlines()[0].strip() if raw_gen else ""
        if not generation or not generation.isdigit():
            raise GcsError(f"Neplatná generace GCS objektu {remote_obj}: {obj_desc.stdout!r}")

        dest.parent.mkdir(parents=True, exist_ok=True)
        versioned_obj = f"{remote_obj}#{generation}"
        cp = self._run(["cp", versioned_obj, str(dest)])
        if cp.returncode != 0:
            err_text = f"{cp.stderr or ''}\n{cp.stdout or ''}".strip()
            raise GcsError(f"Chyba při stahování {versioned_obj}: {err_text or 'neznámá chyba'}")
        return True, generation

    def upload_hotovo_if_generation_match(
        self,
        base_uri: str,
        filename: str,
        local_path: Path,
        expected_generation: str,
    ) -> None:
        """Podmíněně nahraje hotovo/<filename> do GCS pouze pokud se vzdálená generace nezměnila."""
        gen = str(expected_generation).strip()
        if not gen.isdigit():
            raise ValueError(f"Neplatná očekávaná generace GCS objektu: {expected_generation!r}")
        remote_obj = f"{base_uri}/hotovo/{filename}"
        res = self._run(["cp", f"--if-generation-match={gen}", str(local_path), remote_obj])
        if res.returncode == 0:
            return
        err_text = f"{res.stderr or ''}\n{res.stdout or ''}".strip()
        lowered = err_text.lower()
        if any(marker in lowered for marker in ("412", "precondition", "conditionnotmet", "if-generation-match")):
            raise GcsPreconditionError(
                f"Vzdálený soubor {remote_obj} byl během nasazení změněn z webu (očekávána generace {gen})."
            )
        raise GcsError(f"Chyba při nahrávání {remote_obj}: {err_text or 'neznámá chyba'}")

    def rsync_dir(
        self,
        local_dir: Path,
        remote_uri: str,
        *,
        exclude_regex: str = "",
        delete_unmatched: bool = False,
    ) -> None:
        """Synchronizuje lokální složku do GCS pomocí `gcloud storage rsync`."""
        args = ["rsync", "-r"]
        if exclude_regex:
            args.append(f"--exclude={exclude_regex}")
        if delete_unmatched:
            args.append("--delete-unmatched-destination-objects")
        args.extend([str(local_dir), remote_uri])

        res = self._run(args)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "").strip()
            raise GcsError(f"Chyba při nahrávání do {remote_uri}: {detail or 'neznámá chyba'}")


def _output_upload_size_bytes(output_dir: Path) -> int:
    """Spočítá velikost souborů z hotovo/, které se skutečně nahrávají do GCS."""
    if not output_dir.exists():
        return 0
    total = 0
    for item in output_dir.rglob("*"):
        if not item.is_file():
            continue
        rel = item.relative_to(output_dir)
        parts = rel.parts
        if parts and parts[0] == "_nahledy":
            continue
        if any(part.startswith(".") for part in parts):
            continue
        if item.name in ("prohlizec.html", "_davka.json") or item.name.endswith(
            (".md", ".csv", ".tmp", ".db-wal", ".db-shm", ".db-journal")
        ):
            continue
        total += item.stat().st_size
    return total


def deploy_data(
    *,
    bucket: str,
    inbox_dir: Path,
    previews_dir: Path,
    output_dir: Path,
    backend=None,
    max_edge: int = nahledy.DEFAULT_MAX_EDGE,
    quality: int = nahledy.DEFAULT_QUALITY,
    skip_previews: bool = False,
    skip_embeddings: bool = False,
    delete_unmatched: bool = False,
    dry_run: bool = False,
    limit_gb: float = nahledy.DEFAULT_LIMIT_GB,
    embed_fn=None,
) -> dict:
    """Provede bezpečnou synchronizaci náhledů, aliasů, korpus.db a nahrání do GCS."""
    output_dir = Path(output_dir)
    inbox_dir = Path(inbox_dir)
    previews_dir = Path(previews_dir)

    if not output_dir.is_dir():
        raise FileNotFoundError(f"Výstupní složka {output_dir} neexistuje – nejdřív spusťte prepis.py.")
    base_uri = normalize_gcs_uri(bucket)
    gcs = backend or GcloudStorageBackend()

    # 1. Webové náhledy
    preview_stats: dict | None = None
    if not skip_previews:
        if dry_run:
            preview_bytes = nahledy.dir_size_bytes(previews_dir, ignore_hidden=True)
            preview_stats = {
                "created": 0,
                "skipped": 0,
                "ignored": 0,
                "failed": 0,
                "removed": 0,
                "total_files": sum(
                    1 for p in previews_dir.iterdir() if p.is_file() and not p.name.startswith(".")
                ) if previews_dir.is_dir() else 0,
                "total_bytes": preview_bytes,
                "source_bytes": 0,
                "limit_gb": limit_gb,
                "over_limit": preview_bytes > int(limit_gb * (1024 ** 3)),
            }
        else:
            if not inbox_dir.is_dir():
                raise FileNotFoundError(f"Složka s originály {inbox_dir} neexistuje.")
            preview_stats = nahledy.build_previews(
                inbox_dir,
                previews_dir,
                max_edge=max_edge,
                quality=quality,
                limit_gb=limit_gb,
            )
            if preview_stats["failed"]:
                raise RuntimeError(f"Generování náhledů selhalo u {preview_stats['failed']} souborů.")

    # 2. Stažení vzdáleného aliasy.json a svazky.json a bezpečné sloučení (vzdálené UI vyhrává)
    download_with_gen_fn = getattr(gcs, "download_hotovo_json_with_generation", None)
    upload_if_gen_fn = getattr(gcs, "upload_hotovo_if_generation_match", None)
    use_generation_sync = callable(download_with_gen_fn) and callable(upload_if_gen_fn)

    def _sync_remote_metadata(base_local_aliases: dict, base_local_bundles: dict) -> tuple[dict, str | None, dict, str | None]:
        with tempfile.TemporaryDirectory(prefix="archiv_aliasy_") as tmp_dir:
            tmp_remote = Path(tmp_dir) / korpus.ALIASES_FILENAME
            if use_generation_sync:
                rem_found, al_gen = download_with_gen_fn(base_uri, korpus.ALIASES_FILENAME, tmp_remote)
            else:
                rem_found = gcs.download_alias_file(base_uri, tmp_remote)
                al_gen = None
            rem_aliases = load_aliases_file(tmp_remote) if rem_found else {t: {} for t in korpus.ENTITY_TYPES}

            tmp_remote_bundles = Path(tmp_dir) / korpus.BUNDLES_FILENAME
            if use_generation_sync:
                bnd_found, bnd_gen = download_with_gen_fn(base_uri, korpus.BUNDLES_FILENAME, tmp_remote_bundles)
            else:
                download_bundles_fn = getattr(gcs, "download_bundles_file", None)
                bnd_found = bool(download_bundles_fn(base_uri, tmp_remote_bundles)) if callable(download_bundles_fn) else False
                bnd_gen = None
            rem_bundles = load_bundles_file(tmp_remote_bundles) if bnd_found else korpus._empty_bundles()

        m_aliases, al_rep = merge_aliases(base_local_aliases, rem_aliases)
        al_rep["remote_found"] = rem_found

        local_al_path = output_dir / korpus.ALIASES_FILENAME
        disk_aliases_differ = local_al_path.exists() and load_aliases_file(local_al_path) != m_aliases
        if not dry_run and (
            al_rep["changed_local"]
            or disk_aliases_differ
            or (rem_found and not local_al_path.exists())
            or (not local_al_path.exists() and al_rep["total"] > 0)
        ):
            korpus.save_aliases(output_dir, m_aliases)

        m_bundles, bnd_rep = merge_bundles(base_local_bundles, rem_bundles)
        bnd_rep["remote_found"] = bnd_found

        local_bnd_path = output_dir / korpus.BUNDLES_FILENAME
        disk_bundles_differ = local_bnd_path.exists() and load_bundles_file(local_bnd_path) != m_bundles
        if not dry_run and (
            bnd_rep["changed_local"]
            or disk_bundles_differ
            or (bnd_found and not local_bnd_path.exists())
            or (not local_bnd_path.exists() and (bnd_rep["total_groups"] > 0 or bnd_rep["total_unlinked"] > 0))
        ):
            korpus.save_bundles(output_dir, m_bundles)

        return al_rep, al_gen, bnd_rep, bnd_gen

    local_aliases = parse_aliases_payload(korpus.load_aliases(output_dir))
    local_bundles = korpus.load_bundles(output_dir)
    alias_report, alias_gen, bundle_report, bundles_gen = _sync_remote_metadata(local_aliases, local_bundles)

    # 3. Přestavba korpus.db + inkrementální embeddingy
    def _rebuild_corpus_and_embeddings() -> tuple[dict | None, dict | None]:
        c_stats = korpus.build_corpus(output_dir)
        e_stats = None
        if not skip_embeddings:
            db_path = output_dir / korpus.DB_FILENAME
            e_stats = rag.sync_embeddings(db_path, embed_fn=embed_fn)
        return c_stats, e_stats

    corpus_stats = None
    embedding_stats = None
    if not dry_run:
        corpus_stats, embedding_stats = _rebuild_corpus_and_embeddings()

    # 4. Kontrola souhrnného objemu pro GCS Always Free (5 GB)
    previews_bytes = nahledy.dir_size_bytes(previews_dir, ignore_hidden=True) if not skip_previews else 0
    hotovo_bytes = _output_upload_size_bytes(output_dir)
    total_upload_bytes = previews_bytes + hotovo_bytes
    over_limit = total_upload_bytes > int(limit_gb * (1024 ** 3))

    # 5. Nahrání do GCS (nejdřív náhledy, potom podmíněný zápis aliasy.json/svazky.json a rsync korpusu)
    if not dry_run:
        if not skip_previews:
            gcs.rsync_dir(
                previews_dir,
                f"{base_uri}/web_nahledy",
                exclude_regex=GCS_RSYNC_NAHLEDY_EXCLUDE,
                delete_unmatched=delete_unmatched,
            )

        if use_generation_sync:
            local_alias_path = output_dir / korpus.ALIASES_FILENAME
            local_bundles_path = output_dir / korpus.BUNDLES_FILENAME
            for attempt in range(2):
                try:
                    if local_alias_path.is_file():
                        upload_if_gen_fn(base_uri, korpus.ALIASES_FILENAME, local_alias_path, alias_gen or "0")
                    if local_bundles_path.is_file():
                        upload_if_gen_fn(base_uri, korpus.BUNDLES_FILENAME, local_bundles_path, bundles_gen or "0")
                    break
                except GcsPreconditionError:
                    if attempt >= 1:
                        raise
                    alias_report, alias_gen, bundle_report, bundles_gen = _sync_remote_metadata(
                        local_aliases, local_bundles
                    )
                    corpus_stats, embedding_stats = _rebuild_corpus_and_embeddings()
                    hotovo_bytes = _output_upload_size_bytes(output_dir)
                    total_upload_bytes = previews_bytes + hotovo_bytes
                    over_limit = total_upload_bytes > int(limit_gb * (1024 ** 3))

        hotovo_exclude = GCS_RSYNC_HOTOVO_GENERATION_EXCLUDE if use_generation_sync else GCS_RSYNC_HOTOVO_EXCLUDE
        gcs.rsync_dir(
            output_dir,
            f"{base_uri}/hotovo",
            exclude_regex=hotovo_exclude,
            delete_unmatched=delete_unmatched,
        )

    return {
        "bucket_uri": base_uri,
        "dry_run": dry_run,
        "uploaded": not dry_run,
        "previews": preview_stats,
        "aliases": alias_report,
        "bundles": bundle_report,
        "corpus": corpus_stats,
        "embeddings": embedding_stats,
        "previews_bytes": previews_bytes,
        "hotovo_bytes": hotovo_bytes,
        "total_upload_bytes": total_upload_bytes,
        "limit_gb": limit_gb,
        "over_limit": over_limit,
    }


def _format_size(num_bytes: int) -> str:
    mb = num_bytes / (1024 ** 2)
    if mb >= 1024:
        return f"{num_bytes / (1024 ** 3):.2f} GB"
    return f"{mb:.1f} MB"


def main(argv: list[str] | None = None) -> int:
    load_dotenv(PROJECT_DIR / ".env")
    parser = argparse.ArgumentParser(description="Bezpečně sladí aliasy, přestaví korpus.db a nahraje data do GCS.")
    parser.add_argument("--bucket", default=os.environ.get("GCS_BUCKET", ""), help="GCS bucket nebo gs://bucket[/prefix] (výchozí env GCS_BUCKET)")
    parser.add_argument("--inbox", type=Path, default=PROJECT_DIR / "inbox", help="složka s originály (výchozí inbox/)")
    parser.add_argument("--nahledy", type=Path, default=PROJECT_DIR / "web_nahledy", help="složka s webovými náhledy (výchozí web_nahledy/)")
    parser.add_argument("--vystup", type=Path, default=PROJECT_DIR / "hotovo", help="složka s výsledky a korpus.db (výchozí hotovo/)")
    parser.add_argument("--max-hrana", type=int, default=nahledy.DEFAULT_MAX_EDGE, help=f"max. delší hrana náhledu v px (výchozí {nahledy.DEFAULT_MAX_EDGE})")
    parser.add_argument("--kvalita", type=int, default=nahledy.DEFAULT_QUALITY, help=f"JPEG kvalita náhledů 1–95 (výchozí {nahledy.DEFAULT_QUALITY})")
    parser.add_argument("--limit-gb", type=float, default=nahledy.DEFAULT_LIMIT_GB, help=f"varovný limit celkové velikosti v GB (výchozí {nahledy.DEFAULT_LIMIT_GB})")
    parser.add_argument("--bez-nahledu", action="store_true", help="přeskočí generování i nahrávání web_nahledy/")
    parser.add_argument("--bez-embeddingu", action="store_true", help="přeskočí dopočítání embeddingů přes rag.py")
    parser.add_argument("--smazat-vzdalene", action="store_true", help="odstraní v GCS soubory, které už lokálně nejsou")
    parser.add_argument("--dry-run", action="store_true", help="stáhne aliasy a zkontroluje sloučení a velikost bez zápisu a nahrání")
    args = parser.parse_args(argv)

    try:
        report = deploy_data(
            bucket=args.bucket,
            inbox_dir=args.inbox,
            previews_dir=args.nahledy,
            output_dir=args.vystup,
            max_edge=args.max_hrana,
            quality=args.kvalita,
            skip_previews=args.bez_nahledu,
            skip_embeddings=args.bez_embeddingu,
            delete_unmatched=args.smazat_vzdalene,
            dry_run=args.dry_run,
            limit_gb=args.limit_gb,
        )
    except (ValueError, FileNotFoundError, GcsError, RuntimeError) as exc:
        print(f"✗ Nasazení dat selhalo: {exc}")
        return 1

    al = report["aliases"]
    mode_label = "DRY-RUN (bez zápisu a nahrání)" if report["dry_run"] else "Synchronizace dokončena"
    print(f"✓ {mode_label} → {report['bucket_uri']}")
    print(
        f"  Aliasy: {'staženy z GCS' if al['remote_found'] else 'v GCS zatím nejsou (první nasazení)'} | "
        f"celkem {al['total']} (z GCS +{al['added_from_remote']}, lokálních {al['kept_local']}, "
        f"shodných {al['unchanged']}, konfliktů {len(al['conflicts'])})"
    )
    for conflict in al["conflicts"]:
        print(
            f"  ⚠ Konflikt aliasu [{conflict['entity_type']}] '{conflict['source']}': "
            f"{conflict['reason']} (lokálně '{conflict['local_target']}', v GCS '{conflict['remote_target']}')"
        )
    bn = report.get("bundles")
    if bn:
        print(
            f"  Svazky: {'staženy z GCS' if bn['remote_found'] else 'v GCS zatím nejsou'} | "
            f"ručních skupin {bn['total_groups']}, rozpojených stran {bn['total_unlinked']}"
        )
    if report["corpus"]:
        c = report["corpus"]
        print(f"  Korpus: {c['documents']} listin, {c['entities']} entit, {c['edges']} hran, {c['chunks']} bloků")
    if report["embeddings"]:
        e = report["embeddings"]
        print(f"  Embeddingy ({e['model']}): {e['computed']} nových, {e['cached']} z cache")
    print(
        f"  Objem pro GCS: {_format_size(report['total_upload_bytes'])} "
        f"(náhledy {_format_size(report['previews_bytes'])}, hotovo {_format_size(report['hotovo_bytes'])})"
    )
    if report["over_limit"]:
        print(
            f"⚠ POZOR: Celkový objem ({_format_size(report['total_upload_bytes'])}) "
            f"překročil limit {report['limit_gb']:.2f} GB pro bezplatný GCS limit (5 GB)!"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
