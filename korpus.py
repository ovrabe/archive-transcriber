"""Korpusová databáze hotovo/korpus.db: sestavení ze všech .json, aliasy, fulltext, graf a časová osa.

Zdroj pravdy zůstává v hotovo/*.json; databázi korpus.db lze kdykoli idempotentně přestavět.
Spuštění:  python korpus.py [--vystup hotovo]
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import rejstrik

PROJECT_DIR = Path(__file__).parent
DB_FILENAME = "korpus.db"
ALIASES_FILENAME = "aliasy.json"
BUNDLES_FILENAME = "svazky.json"
SCHEMA_VERSION = "4"
ENTITY_TYPES = ("person", "place", "organization")
MAX_COOCCURRENCE_ENTITIES = 40

RELATION_LABELS = {
    "semanticky": "sémantický vztah",
    "pisatel_adresat": "pisatel → adresát",
    "misto_vydani": "místo vydání",
    "ko_vyskyt": "společný výskyt",
}

DEFAULT_ROLE_BY_TYPE = {
    "person": "zmíněný",
    "place": "zmíněné",
    "organization": "zmíněná",
}


def clean_text(value) -> str:
    """Normalizuje bílé znaky v řetězci."""
    return " ".join(str(value or "").split())


def fold_text(text) -> str:
    """Převede text na malá písmena bez diakritiky pro fulltext a srovnávání názvů."""
    normalized = unicodedata.normalize("NFD", str(text or ""))
    stripped = "".join(ch for ch in normalized if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.lower().split())


def extract_year(iso_date) -> int | None:
    """Vytáhne čtyřmístný letopočet ze začátku ISO data, jinak vrátí None."""
    match = re.match(r"^(\d{4})\b", clean_text(iso_date))
    return int(match.group(1)) if match else None


def fts_query(query: str) -> str:
    """Převede uživatelský dotaz na bezpečný prefixový FTS5 dotaz bez diakritiky."""
    tokens = re.findall(r"[0-9a-z]+", fold_text(query))
    return " ".join(f'"{tok}"*' for tok in tokens)


def _empty_aliases() -> dict[str, dict[str, str]]:
    return {t: {} for t in ENTITY_TYPES} | {"_flat": {}}


def load_aliases(output_dir: Path) -> dict[str, dict[str, str]]:
    """Načte slovník variant jmen hotovo/aliasy.json (podporuje členěný i plochý formát)."""
    result = _empty_aliases()
    path = output_dir / ALIASES_FILENAME
    if not path.exists():
        return result
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Neplatný JSON v {path.name}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{path.name} musí obsahovat JSON objekt.")

    for key, val in raw.items():
        if key in ENTITY_TYPES and isinstance(val, dict):
            for src, dst in val.items():
                s, d = clean_text(src), clean_text(dst)
                if s and d:
                    result[key][s] = d
        elif isinstance(val, str):
            s, d = clean_text(key), clean_text(val)
            if s and d:
                result["_flat"][s] = d
    return result


def save_aliases(output_dir: Path, aliases: dict) -> Path:
    """Uloží hotovo/aliasy.json v kanonickém členěném tvaru (se zachováním plochých aliasů z _flat)."""
    payload = {}
    for entity_type in ENTITY_TYPES:
        entries = aliases.get(entity_type) or {}
        cleaned = {}
        for src, dst in entries.items():
            s, d = clean_text(src), clean_text(dst)
            if s and d:
                cleaned[s] = d
        payload[entity_type] = dict(sorted(cleaned.items(), key=lambda kv: (fold_text(kv[0]), kv[0])))

    flat_cleaned = {}
    flat_entries = aliases.get("_flat")
    if isinstance(flat_entries, dict):
        for src, dst in flat_entries.items():
            s, d = clean_text(src), clean_text(dst)
            if s and d and s not in ENTITY_TYPES and s != "_flat":
                flat_cleaned[s] = d
    for key, val in aliases.items():
        if key not in ENTITY_TYPES and key != "_flat" and isinstance(val, str):
            s, d = clean_text(key), clean_text(val)
            if s and d and s not in ENTITY_TYPES and s != "_flat":
                flat_cleaned[s] = d
    for s, d in sorted(flat_cleaned.items(), key=lambda kv: (fold_text(kv[0]), kv[0])):
        payload[s] = d

    path = output_dir / ALIASES_FILENAME
    rejstrik.atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _build_alias_lookup(aliases: dict) -> dict[str, dict[str, str]]:
    """Sestaví mapu pro rychlé vyhledávání aliasů podle folded klíče."""
    lookup = _empty_aliases()
    for bucket in (*ENTITY_TYPES, "_flat"):
        for src, dst in (aliases.get(bucket) or {}).items():
            key = fold_text(src)
            val = clean_text(dst)
            if key and val:
                lookup[bucket][key] = val
    return lookup


def resolve_alias(entity_type: str, canonical: str, as_written: str, lookup: dict) -> str:
    """Vrátí sjednocený název entity podle aliasy.json včetně tranzitivních řetězců."""
    canon = clean_text(canonical)
    raw = clean_text(as_written)
    base = canon or raw
    if not base:
        return ""

    if "_flat" not in lookup and not any(k in lookup for k in ENTITY_TYPES):
        return base
    # Podporuje předání syrového výstupu load_aliases() i předpřipravené lookup mapy.
    type_map = lookup.get(entity_type) or {}
    flat_map = lookup.get("_flat") or {}
    if any(k != fold_text(k) for k in type_map) or any(k != fold_text(k) for k in flat_map):
        lookup = _build_alias_lookup(lookup)
        type_map = lookup.get(entity_type) or {}
        flat_map = lookup.get("_flat") or {}

    def _find(text_key: str) -> str | None:
        return type_map.get(text_key) or flat_map.get(text_key)

    current = None
    visited = set()
    for candidate in (canon, raw):
        ckey = fold_text(candidate)
        if not ckey:
            continue
        mapped = _find(ckey)
        if mapped:
            visited.add(ckey)
            current = mapped
            break
    if current is None:
        return base

    while True:
        cur_key = fold_text(current)
        if not cur_key or cur_key in visited:
            break
        nxt = _find(cur_key)
        if not nxt:
            break
        visited.add(cur_key)
        current = nxt
    return clean_text(current) or base


def merge_aliases(
    aliases: dict,
    entity_type: str,
    sources: list[str],
    target: str,
) -> tuple[dict, str, list[str]]:
    """Sloučí varianty entit do kopie slovníku aliasů v paměti bez zápisu na disk."""
    if entity_type not in ENTITY_TYPES:
        raise ValueError(f"Neplatný typ entity: {entity_type}")
    target_clean = clean_text(target)
    if not target_clean:
        raise ValueError("Cílový název nesmí být prázdný.")
    target_folded = fold_text(target_clean)

    cleaned_sources = []
    seen_folded = set()
    for src in sources:
        s = clean_text(src)
        sf = fold_text(s)
        if not s or not sf or sf == target_folded or sf in seen_folded:
            continue
        seen_folded.add(sf)
        cleaned_sources.append(s)
    if not cleaned_sources:
        raise ValueError("Vyberte alespoň jeden zdrojový název odlišný od cílového názvu.")

    result = _empty_aliases()
    for t in ENTITY_TYPES:
        result[t] = dict((aliases or {}).get(t) or {})
    if isinstance((aliases or {}).get("_flat"), dict):
        result["_flat"] = dict(aliases["_flat"])

    bucket = result[entity_type]
    # Zploštění stávajících aliasů, které mířily na některý ze slučovaných zdrojů, a odstranění cyklu na cíl.
    updated_bucket = {}
    for existing_src, existing_dst in bucket.items():
        src_folded = fold_text(existing_src)
        dst_folded = fold_text(existing_dst)
        if src_folded == target_folded:
            continue
        if dst_folded in seen_folded or src_folded in seen_folded:
            updated_bucket[existing_src] = target_clean
        else:
            updated_bucket[existing_src] = existing_dst

    for src in cleaned_sources:
        # Odstraní starší variantu stejného klíče s jinou velikostí písmen.
        for k in [k for k in updated_bucket if fold_text(k) == fold_text(src)]:
            if k != src:
                del updated_bucket[k]
        updated_bucket[src] = target_clean

    result[entity_type] = updated_bucket
    return result, target_clean, cleaned_sources


def add_alias(
    output_dir: Path,
    entity_type: str,
    sources: list[str],
    target: str,
    db_path: Path | None = None,
) -> dict:
    """Přidá sloučení variant entit do aliasy.json a přestaví korpus.db."""
    aliases = load_aliases(output_dir)
    updated, target_clean, cleaned_sources = merge_aliases(aliases, entity_type, sources, target)
    save_aliases(output_dir, updated)
    stats = build_corpus(output_dir, db_path=db_path, aliases=updated)
    return {
        "ok": True,
        "entity_type": entity_type,
        "target": target_clean,
        "added": cleaned_sources,
        "aliases": {t: updated[t] for t in ENTITY_TYPES},
        "stats": stats,
    }


def _natural_image_key(image: str) -> tuple:
    """Přirozený klíč řazení názvů souborů (např. str_2 < str_10)."""
    text = str(image or "")
    stem = Path(text).stem
    parts = re.split(r"(\d+)", fold_text(stem))
    tokens = tuple((0, int(p)) if p.isdigit() else (1, p) for p in parts if p)
    return (tokens, text.lower(), text)


def _empty_bundles() -> dict:
    return {"version": 1, "groups": [], "unlinked": []}


def normalize_bundles_config(raw: dict | None) -> dict:
    """Vyčistí a validuje konfiguraci svazků (svazky.json) bez duplicit a prázdných skupin."""
    if raw is None:
        return _empty_bundles()
    if not isinstance(raw, dict):
        raise ValueError(f"{BUNDLES_FILENAME} musí obsahovat JSON objekt.")

    cleaned_groups: list[dict] = []
    seen_ids: set[str] = set()
    seen_pages_in_groups: set[str] = set()

    raw_groups = raw.get("groups") or []
    if not isinstance(raw_groups, list):
        raise ValueError(f"{BUNDLES_FILENAME}: pole 'groups' musí být seznam.")

    for item in raw_groups:
        if not isinstance(item, dict):
            continue
        raw_pages = item.get("pages") or []
        if not isinstance(raw_pages, list):
            continue
        pages: list[str] = []
        for p in raw_pages:
            pc = clean_text(p)
            if not pc or pc in seen_pages_in_groups or pc in pages:
                continue
            pages.append(pc)
        if len(pages) < 2:
            continue

        seen_pages_in_groups.update(pages)
        gid = clean_text(item.get("id"))
        if not gid or gid.startswith(("auto:", "page:")) or gid in seen_ids:
            base_gid = f"svazek-{hashlib.sha1(chr(10).join(pages).encode('utf-8')).hexdigest()[:10]}"
            gid = base_gid
            suffix = 2
            while gid in seen_ids:
                gid = f"{base_gid}-{suffix}"
                suffix += 1
        seen_ids.add(gid)
        cleaned_groups.append(
            {
                "id": gid,
                "title": clean_text(item.get("title")),
                "pages": pages,
                "note": clean_text(item.get("note")),
            }
        )

    raw_unlinked = raw.get("unlinked") or []
    if not isinstance(raw_unlinked, list):
        raise ValueError(f"{BUNDLES_FILENAME}: pole 'unlinked' musí být seznam.")
    unlinked_set: set[str] = set()
    for p in raw_unlinked:
        pc = clean_text(p)
        if pc and pc not in seen_pages_in_groups:
            unlinked_set.add(pc)

    return {
        "version": 1,
        "groups": cleaned_groups,
        "unlinked": sorted(unlinked_set, key=_natural_image_key),
    }


def load_bundles(output_dir: Path) -> dict:
    """Načte hotovo/svazky.json (pokud neexistuje, vrátí prázdnou konfiguraci)."""
    path = Path(output_dir) / BUNDLES_FILENAME
    if not path.exists():
        return _empty_bundles()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Neplatný JSON v {path.name}: {exc}") from exc
    return normalize_bundles_config(raw)


def save_bundles(output_dir: Path, config: dict) -> Path:
    """Uloží hotovo/svazky.json atomicky v kanonickém tvaru."""
    normalized = normalize_bundles_config(config)
    path = Path(output_dir) / BUNDLES_FILENAME
    rejstrik.atomic_write_text(path, json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def update_bundles_config(
    config: dict,
    *,
    action: str,
    pages: list[str] | None = None,
    bundle_id: str = "",
    title: str = "",
    note: str = "",
) -> tuple[dict, str]:
    """Upraví konfiguraci svazků čistě v paměti podle akce ('save', 'unlink', 'reset_auto')."""
    cfg = normalize_bundles_config(config)
    pages_clean: list[str] = []
    for p in pages or []:
        pc = clean_text(p)
        if pc and pc not in pages_clean:
            pages_clean.append(pc)
    bid = clean_text(bundle_id)
    title_clean = clean_text(title)
    note_clean = clean_text(note)

    if action == "save":
        if len(pages_clean) < 2:
            raise ValueError("Svazek musí obsahovat alespoň 2 různé strany.")
        page_set = set(pages_clean)
        remaining_groups = []
        insert_idx = None
        for grp in cfg["groups"]:
            is_target = bool(bid) and grp["id"] == bid
            filtered = [p for p in grp["pages"] if p not in page_set]
            if is_target:
                insert_idx = len(remaining_groups)
                continue
            if len(filtered) >= 2:
                remaining_groups.append({**grp, "pages": filtered})

        used_ids = {g["id"] for g in remaining_groups}
        if bid and not bid.startswith(("auto:", "page:")) and bid not in used_ids:
            target_id = bid
        else:
            base_id = f"svazek-{hashlib.sha1(chr(10).join(pages_clean).encode('utf-8')).hexdigest()[:10]}"
            target_id = base_id
            suffix = 2
            while target_id in used_ids:
                target_id = f"{base_id}-{suffix}"
                suffix += 1

        new_group = {"id": target_id, "title": title_clean, "pages": pages_clean, "note": note_clean}
        if insert_idx is not None:
            remaining_groups.insert(insert_idx, new_group)
        else:
            remaining_groups.append(new_group)
        new_unlinked = [p for p in cfg["unlinked"] if p not in page_set]
        return normalize_bundles_config({"version": 1, "groups": remaining_groups, "unlinked": new_unlinked}), target_id

    if action == "unlink":
        affected: set[str] = set(pages_clean)
        remaining_groups = []
        for grp in cfg["groups"]:
            if bid and grp["id"] == bid:
                affected.update(grp["pages"])
                continue
            if affected and any(p in affected for p in grp["pages"]):
                filtered = [p for p in grp["pages"] if p not in affected]
                if len(filtered) >= 2:
                    remaining_groups.append({**grp, "pages": filtered})
                else:
                    affected.update(grp["pages"])
                continue
            remaining_groups.append(grp)
        if not affected:
            raise ValueError("Vyberte svazek nebo alespoň jednu stranu k rozpojení.")
        new_unlinked = list(set(cfg["unlinked"]) | affected)
        return normalize_bundles_config({"version": 1, "groups": remaining_groups, "unlinked": new_unlinked}), ""

    if action == "reset_auto":
        if pages_clean:
            reset_set = set(pages_clean)
            new_unlinked = [p for p in cfg["unlinked"] if p not in reset_set]
        else:
            new_unlinked = []
        return normalize_bundles_config({"version": 1, "groups": cfg["groups"], "unlinked": new_unlinked}), ""

    raise ValueError(f"Neznámá akce pro svazky: {action}")


def resolve_bundles(
    records: list[dict],
    bundles_config: dict | None = None,
    *,
    alias_lookup: dict | None = None,
) -> tuple[list[dict], dict[str, dict]]:
    """Deterministicky seskupí strany do svazků (ruční `svazky.json` > auto `continuity` > samostatné)."""
    cfg = normalize_bundles_config(bundles_config)
    record_by_image: dict[str, dict] = {}
    for rec in records:
        img = str(rec.get("image") or "")
        if img and img not in record_by_image:
            record_by_image[img] = rec

    assigned: set[str] = set()
    raw_groups: list[tuple[str, str, str, list[dict], str]] = []

    # 1. Ruční svazky ze svazky.json
    for grp in cfg["groups"]:
        page_recs = []
        for img in grp["pages"]:
            rec = record_by_image.get(img)
            if rec is not None and img not in assigned:
                page_recs.append(rec)
        if len(page_recs) >= 2:
            for rec in page_recs:
                assigned.add(str(rec["image"]))
            raw_groups.append((grp["id"], "manual", grp["title"], page_recs, grp["note"]))

    # 2. Automatické spojení sousedících stran podle continuity
    unlinked_set = set(cfg["unlinked"])
    auto_candidates = sorted(
        (rec for img, rec in record_by_image.items() if img not in assigned and img not in unlinked_set),
        key=lambda r: _natural_image_key(str(r["image"])),
    )

    def _flush_auto(run: list[dict]) -> None:
        if len(run) < 2:
            return
        imgs = [str(r["image"]) for r in run]
        for img in imgs:
            assigned.add(img)
        auto_id = f"auto:{hashlib.sha1(chr(10).join(imgs).encode('utf-8')).hexdigest()[:12]}"
        raw_groups.append((auto_id, "auto", "", list(run), ""))

    current_run: list[dict] = []
    for rec in auto_candidates:
        curr_a = rec.get("analysis") or {}
        curr_cont = clean_text(curr_a.get("continuity"))
        if not current_run:
            if curr_cont in ("začátek", "pokračování"):
                current_run = [rec]
            continue

        prev = current_run[-1]
        prev_a = prev.get("analysis") or {}
        prev_cont = clean_text(prev_a.get("continuity"))
        prev_lang = fold_text(prev_a.get("language"))
        curr_lang = fold_text(curr_a.get("language"))
        prev_call = fold_text((prev_a.get("visible_archival_data") or {}).get("call_number"))
        curr_call = fold_text((curr_a.get("visible_archival_data") or {}).get("call_number"))

        can_merge = (
            prev_cont in ("začátek", "pokračování")
            and curr_cont in ("pokračování", "konec")
            and not (prev_lang and curr_lang and prev_lang != curr_lang)
            and not (prev_call and curr_call and prev_call != curr_call)
        )
        if can_merge:
            current_run.append(rec)
            if curr_cont == "konec":
                _flush_auto(current_run)
                current_run = []
        else:
            _flush_auto(current_run)
            current_run = [rec] if curr_cont in ("začátek", "pokračování") else []
    _flush_auto(current_run)

    # 3. Samostatné 1stránkové listiny
    for img, rec in sorted(record_by_image.items(), key=lambda kv: _natural_image_key(kv[0])):
        if img not in assigned:
            raw_groups.append((f"page:{img}", "single", "", [rec], ""))

    bundles_out: list[dict] = []
    for bid, source, custom_title, page_recs, note in raw_groups:
        pages = [str(r["image"]) for r in page_recs]
        doc_date_raw = ""
        doc_date_iso = ""
        for r in page_recs:
            dd = (r.get("entities") or {}).get("document_date") or {}
            if clean_text(dd.get("normalized")):
                doc_date_iso = clean_text(dd.get("normalized"))
                doc_date_raw = clean_text(dd.get("as_written"))
                break
        if not doc_date_iso and not doc_date_raw:
            for r in page_recs:
                dd = (r.get("entities") or {}).get("document_date") or {}
                if clean_text(dd.get("as_written")):
                    doc_date_raw = clean_text(dd.get("as_written"))
                    break
        doc_year = extract_year(doc_date_iso)

        poi_raw = ""
        poi_canon = ""
        for r in page_recs:
            ip = (r.get("entities") or {}).get("place_of_issue") or {}
            r_raw = clean_text(ip.get("name_as_written"))
            r_mod = clean_text(ip.get("name_modern"))
            if r_raw or r_mod:
                poi_raw = r_raw
                if alias_lookup is not None:
                    poi_canon = resolve_alias("place", r_mod or r_raw, r_raw, alias_lookup)
                else:
                    poi_canon = r_mod or r_raw
                break

        language = next(
            (clean_text((r.get("analysis") or {}).get("language")) for r in page_recs if clean_text((r.get("analysis") or {}).get("language"))),
            "",
        )
        document_type = next(
            (clean_text((r.get("analysis") or {}).get("document_type")) for r in page_recs if clean_text((r.get("analysis") or {}).get("document_type"))),
            "",
        )

        writer = ""
        for r in page_recs:
            for p in (r.get("entities") or {}).get("persons") or []:
                if clean_text(p.get("role")) == "pisatel":
                    w_norm = clean_text(p.get("name_normalized"))
                    w_raw = clean_text(p.get("name_as_written"))
                    if w_norm or w_raw:
                        writer = (
                            resolve_alias("person", w_norm or w_raw, w_raw, alias_lookup)
                            if alias_lookup is not None
                            else (w_norm or w_raw)
                        )
                        break
            if writer:
                break

        if len(page_recs) == 1:
            summary_cs = str((page_recs[0].get("analysis") or {}).get("summary_cs") or "").strip()
        else:
            summary_parts = []
            for idx, r in enumerate(page_recs, start=1):
                s = str((r.get("analysis") or {}).get("summary_cs") or "").strip()
                if s:
                    summary_parts.append((idx, s))
            if len(summary_parts) == 1:
                summary_cs = summary_parts[0][1]
            else:
                summary_cs = "\n".join(f"[s. {idx}] {s}" for idx, s in summary_parts)

        title = custom_title
        if not title:
            if document_type and writer:
                title = f"{document_type} – {writer}"
            elif document_type:
                title = document_type
            else:
                title = pages[0]

        bundles_out.append(
            {
                "id": bid,
                "title": title,
                "source": source,
                "page_count": len(pages),
                "pages": pages,
                "note": note,
                "doc_date_raw": doc_date_raw,
                "doc_date_iso": doc_date_iso,
                "doc_year": doc_year,
                "place_of_issue_raw": poi_raw,
                "place_of_issue_canonical": poi_canon,
                "language": language,
                "document_type": document_type,
                "summary_cs": summary_cs,
            }
        )

    bundles_out.sort(key=lambda b: (b["doc_date_iso"] or "9999", _natural_image_key(b["pages"][0])))

    page_meta_by_image: dict[str, dict] = {}
    for b in bundles_out:
        for idx, img in enumerate(b["pages"], start=1):
            page_meta_by_image[img] = {
                "bundle_id": b["id"],
                "bundle_title": b["title"],
                "bundle_source": b["source"],
                "bundle_note": b["note"],
                "page_order": idx,
                "page_count": b["page_count"],
                "bundle_pages": list(b["pages"]),
                "bundle_date_raw": b["doc_date_raw"],
                "bundle_date_iso": b["doc_date_iso"],
                "bundle_year": b["doc_year"],
                "bundle_place": b["place_of_issue_canonical"],
            }

    return bundles_out, page_meta_by_image


def save_bundle_action(
    output_dir: Path,
    *,
    action: str,
    pages: list[str] | None = None,
    bundle_id: str = "",
    title: str = "",
    note: str = "",
    db_path: Path | None = None,
    aliases: dict | None = None,
) -> dict:
    """Provede úpravu svazky.json a přestaví korpus.db."""
    output_dir = Path(output_dir)
    current_cfg = load_bundles(output_dir)
    updated_cfg, target_id = update_bundles_config(
        current_cfg,
        action=action,
        pages=pages,
        bundle_id=bundle_id,
        title=title,
        note=note,
    )
    save_bundles(output_dir, updated_cfg)
    stats = build_corpus(output_dir, db_path=db_path, aliases=aliases, bundles_config=updated_cfg)
    resolved_db = Path(stats["db_path"])
    return {
        "ok": True,
        "bundle_id": target_id,
        "config": updated_cfg,
        "bundles": get_bundles(resolved_db),
        "stats": stats,
    }


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        PRAGMA foreign_keys = ON;

        CREATE TABLE meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE bundles (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            source TEXT NOT NULL CHECK(source IN ('manual', 'auto', 'single')),
            page_count INTEGER NOT NULL,
            doc_date_raw TEXT NOT NULL,
            doc_date_iso TEXT NOT NULL,
            doc_year INTEGER,
            place_of_issue_canonical TEXT NOT NULL,
            language TEXT NOT NULL,
            document_type TEXT NOT NULL,
            summary_cs TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            image TEXT UNIQUE NOT NULL,
            stem TEXT NOT NULL,
            bundle_id TEXT NOT NULL REFERENCES bundles(id),
            page_order INTEGER NOT NULL DEFAULT 1,
            processed TEXT NOT NULL,
            language TEXT NOT NULL,
            language_folded TEXT NOT NULL,
            script TEXT NOT NULL,
            document_type TEXT NOT NULL,
            continuity TEXT NOT NULL,
            summary_cs TEXT NOT NULL,
            corrected_transcription TEXT NOT NULL,
            expanded_transcription TEXT NOT NULL,
            translation_cs TEXT NOT NULL,
            doc_date_raw TEXT NOT NULL,
            doc_date_iso TEXT NOT NULL,
            doc_year INTEGER,
            doc_date_uncertain INTEGER NOT NULL,
            place_of_issue_raw TEXT NOT NULL,
            place_of_issue_canonical TEXT NOT NULL,
            archive_stamp TEXT NOT NULL,
            call_number TEXT NOT NULL,
            folio TEXT NOT NULL,
            readability TEXT NOT NULL,
            disputed_count INTEGER NOT NULL
        );
        CREATE INDEX idx_documents_bundle ON documents(bundle_id, page_order);

        CREATE TABLE entities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            entity_type TEXT NOT NULL CHECK(entity_type IN ('person', 'place', 'organization')),
            normalized TEXT NOT NULL,
            normalized_folded TEXT NOT NULL,
            as_written TEXT NOT NULL,
            role TEXT NOT NULL,
            title_or_function TEXT NOT NULL,
            quote TEXT NOT NULL,
            uncertain INTEGER NOT NULL
        );
        CREATE INDEX idx_entities_doc ON entities(document_id);
        CREATE INDEX idx_entities_type_norm ON entities(entity_type, normalized_folded);

        CREATE TABLE amounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            as_written TEXT NOT NULL,
            value REAL,
            currency TEXT NOT NULL,
            currency_folded TEXT NOT NULL,
            meaning TEXT NOT NULL,
            quote TEXT NOT NULL,
            uncertain INTEGER NOT NULL
        );
        CREATE INDEX idx_amounts_doc ON amounts(document_id);
        CREATE INDEX idx_amounts_currency ON amounts(currency_folded);

        CREATE TABLE dates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            kind TEXT NOT NULL CHECK(kind IN ('document_date', 'mentioned')),
            as_written TEXT NOT NULL,
            normalized TEXT NOT NULL,
            year INTEGER,
            meaning TEXT NOT NULL,
            quote TEXT NOT NULL,
            uncertain INTEGER NOT NULL
        );
        CREATE INDEX idx_dates_doc ON dates(document_id);
        CREATE INDEX idx_dates_year ON dates(year);

        CREATE TABLE topics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            topic TEXT NOT NULL,
            topic_folded TEXT NOT NULL
        );
        CREATE INDEX idx_topics_doc ON topics(document_id);

        CREATE TABLE edges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            source_type TEXT NOT NULL,
            source_name TEXT NOT NULL,
            source_folded TEXT NOT NULL,
            target_type TEXT NOT NULL,
            target_name TEXT NOT NULL,
            target_folded TEXT NOT NULL,
            relation TEXT NOT NULL,
            predicate TEXT NOT NULL DEFAULT '',
            predicate_folded TEXT NOT NULL DEFAULT '',
            quote TEXT NOT NULL,
            uncertain INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX idx_edges_doc ON edges(document_id);
        CREATE INDEX idx_edges_rel ON edges(relation);
        CREATE INDEX idx_edges_pred ON edges(predicate_folded);
        CREATE INDEX idx_edges_pair ON edges(source_type, source_folded, target_type, target_folded);

        CREATE VIRTUAL TABLE documents_fts USING fts5(
            image UNINDEXED,
            summary_cs,
            translation_cs,
            expanded_transcription,
            corrected_transcription,
            entities_text,
            topics_text,
            tokenize = 'unicode61 remove_diacritics 2'
        );

        CREATE TABLE chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            image TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            chunk_kind TEXT NOT NULL CHECK(chunk_kind IN ('summary', 'translation', 'transcription')),
            text TEXT NOT NULL,
            text_folded TEXT NOT NULL,
            line_start INTEGER,
            line_end INTEGER,
            content_hash TEXT NOT NULL,
            embedding BLOB,
            embedding_model TEXT NOT NULL DEFAULT '',
            embedding_dim INTEGER NOT NULL DEFAULT 0,
            UNIQUE(image, chunk_index)
        );
        CREATE INDEX idx_chunks_doc ON chunks(document_id);
        CREATE INDEX idx_chunks_image ON chunks(image);
        CREATE INDEX idx_chunks_hash ON chunks(content_hash);
        """
    )


def _join_quotes(*quotes: str) -> str:
    parts = []
    seen = set()
    for q in quotes:
        cleaned = clean_text(q)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            parts.append(cleaned)
    return " | ".join(parts)


def compute_chunk_hash(chunk_kind: str, text: str) -> str:
    """Stabilní hash obsahu bloku pro inkrementální výpočet embeddingů."""
    return hashlib.sha256(f"{chunk_kind}\n{text}".encode("utf-8")).hexdigest()[:32]


def _split_long_paragraph(paragraph: str, max_chars: int = 850) -> list[str]:
    """Rozdělí příliš dlouhý odstavec na menší části bez ztráty kontextu."""
    text = paragraph.strip()
    if len(text) <= max_chars:
        return [text] if text else []
    parts = []
    current = []
    cur_len = 0
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", text):
        s = sentence.strip()
        if not s:
            continue
        if cur_len and cur_len + len(s) + 1 > max_chars:
            parts.append(" ".join(current))
            current = [s]
            cur_len = len(s)
        else:
            current.append(s)
            cur_len += len(s) + (1 if cur_len else 0)
    if current:
        parts.append(" ".join(current))
    return parts


def chunk_record(
    record: dict,
    resolved_entities: list[str] | None = None,
    resolved_place: str = "",
) -> list[dict]:
    """Rozseká záznam listiny na bloky (regest, odstavce překladu, úseky přepisu) s vazbou na řádky."""
    image = str(record.get("image") or "")
    analysis = record.get("analysis") or {}
    entities = record.get("entities") or {}
    doc_date = entities.get("document_date") or {}
    issue_place = entities.get("place_of_issue") or {}

    date_label = clean_text(doc_date.get("normalized")) or clean_text(doc_date.get("as_written")) or "bez data"
    place_label = clean_text(resolved_place) or clean_text(issue_place.get("name_modern")) or clean_text(issue_place.get("name_as_written"))
    lang_label = clean_text(analysis.get("language"))
    type_label = clean_text(analysis.get("document_type"))

    header_parts = [f"Listina: {image}", f"Datum: {date_label}"]
    if place_label:
        header_parts.append(f"Místo: {place_label}")
    if type_label:
        header_parts.append(f"Typ: {type_label}")
    if lang_label:
        header_parts.append(f"Jazyk: {lang_label}")
    header = " | ".join(header_parts)

    transcription_src = str(analysis.get("corrected_transcription") or analysis.get("expanded_transcription") or "").strip()
    trans_lines = transcription_src.splitlines() if transcription_src else []
    total_trans_lines = len(trans_lines)

    chunks: list[dict] = []

    def _push(kind: str, body: str, line_start: int | None, line_end: int | None) -> None:
        cleaned_body = body.strip()
        if not cleaned_body:
            return
        full_text = f"[{header}]\n{cleaned_body}"
        chunks.append(
            {
                "chunk_index": len(chunks),
                "chunk_kind": kind,
                "text": full_text,
                "text_folded": fold_text(full_text),
                "line_start": line_start,
                "line_end": line_end,
                "content_hash": compute_chunk_hash(kind, full_text),
            }
        )

    # 1. Regest + klíčové entity a témata
    summary = str(analysis.get("summary_cs") or "").strip()
    ent_list = sorted({clean_text(e) for e in (resolved_entities or []) if clean_text(e)})
    topics = [clean_text(t) for t in (entities.get("topics") or []) if clean_text(t)]
    summary_parts = [summary] if summary else []
    if ent_list:
        summary_parts.append("Entity: " + ", ".join(ent_list[:25]))
    if topics:
        summary_parts.append("Témata: " + ", ".join(topics))
    if summary_parts:
        _push("summary", "\n".join(summary_parts), 1 if total_trans_lines else None, 1 if total_trans_lines else None)

    # 2. Odstavce českého překladu s proporcionální vazbou na řádky přepisu
    translation = str(analysis.get("translation_cs") or "").strip()
    if translation:
        paragraphs = []
        for raw_para in re.split(r"\n\s*\n+", translation):
            paragraphs.extend(_split_long_paragraph(raw_para))
        total_chars = max(1, sum(len(p) for p in paragraphs))
        cursor = 0
        for para in paragraphs:
            start_ratio = cursor / total_chars
            cursor += len(para)
            end_ratio = cursor / total_chars
            if total_trans_lines > 0:
                l_start = max(1, min(total_trans_lines, round(start_ratio * (total_trans_lines - 1)) + 1))
                l_end = max(l_start, min(total_trans_lines, round(end_ratio * (total_trans_lines - 1)) + 1))
            else:
                l_start = None
                l_end = None
            _push("translation", para, l_start, l_end)

    # 3. Úseky přepisu po řádcích (s přesahem pro souvislý kontext)
    if trans_lines:
        window = 10
        step = 8
        start_idx = 0
        while start_idx < total_trans_lines:
            end_idx = min(total_trans_lines, start_idx + window)
            block = "\n".join(trans_lines[start_idx:end_idx]).strip()
            if block:
                _push("transcription", block, start_idx + 1, end_idx)
            if end_idx >= total_trans_lines:
                break
            start_idx += step

    return chunks


def _load_embedding_cache(db_path: Path) -> dict[str, tuple[bytes, str, int]]:
    """Načte existující embeddingy z předchozí korpus.db podle content_hash."""
    if not db_path.exists():
        return {}
    try:
        conn = _connect_readonly(db_path)
    except sqlite3.Error:
        return {}
    try:
        rows = conn.execute(
            "SELECT content_hash, embedding, embedding_model, embedding_dim "
            "FROM chunks WHERE embedding IS NOT NULL AND embedding_dim > 0"
        ).fetchall()
        return {
            r["content_hash"]: (bytes(r["embedding"]), str(r["embedding_model"] or ""), int(r["embedding_dim"]))
            for r in rows
            if r["content_hash"] and r["embedding"]
        }
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()


def build_corpus(
    output_dir: Path,
    db_path: Path | None = None,
    *,
    aliases: dict | None = None,
    bundles_config: dict | None = None,
) -> dict:
    """Idempotentně sestaví SQLite databázi korpus.db ze všech *.json v output_dir."""
    output_dir = Path(output_dir)
    db_path = Path(db_path) if db_path is not None else (output_dir / DB_FILENAME)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    records = rejstrik.load_records(output_dir)
    aliases = aliases if aliases is not None else load_aliases(output_dir)
    alias_lookup = _build_alias_lookup(aliases)
    aliases_count = sum(len(aliases.get(t) or {}) for t in ENTITY_TYPES) + len(aliases.get("_flat") or {})

    bundles_cfg = normalize_bundles_config(bundles_config) if bundles_config is not None else load_bundles(output_dir)
    bundles_list, page_meta = resolve_bundles(records, bundles_cfg, alias_lookup=alias_lookup)

    embedding_cache = _load_embedding_cache(db_path)

    fd, tmp_name = tempfile.mkstemp(prefix=f".{db_path.name}.", suffix=".tmp", dir=db_path.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)

    counts = {"documents": 0, "entities": 0, "edges": 0, "amounts": 0, "dates": 0, "topics": 0, "chunks": 0}
    try:
        conn = sqlite3.connect(tmp_path)
        try:
            _create_schema(conn)
            for bundle in bundles_list:
                conn.execute(
                    """
                    INSERT INTO bundles (
                        id, title, source, page_count, doc_date_raw, doc_date_iso, doc_year,
                        place_of_issue_canonical, language, document_type, summary_cs, note
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        bundle["id"],
                        bundle["title"],
                        bundle["source"],
                        bundle["page_count"],
                        bundle["doc_date_raw"],
                        bundle["doc_date_iso"],
                        bundle["doc_year"],
                        bundle["place_of_issue_canonical"],
                        bundle["language"],
                        bundle["document_type"],
                        bundle["summary_cs"],
                        bundle["note"],
                    ),
                )

            page_pa_info: dict[str, tuple[int, dict, dict, set[tuple[str, str]]]] = {}

            for record in records:
                image = str(record.get("image") or "")
                if not image:
                    continue
                bmeta = page_meta[image]
                stem = Path(image).stem
                analysis = record.get("analysis") or {}
                entities = record.get("entities") or {}
                doc_date = entities.get("document_date") or {}
                issue_place = entities.get("place_of_issue") or {}
                archival = analysis.get("visible_archival_data") or {}
                quality = analysis.get("photo_quality") or {}

                doc_date_raw = clean_text(doc_date.get("as_written"))
                doc_date_iso = clean_text(doc_date.get("normalized"))
                doc_year = extract_year(doc_date_iso)

                poi_raw = clean_text(issue_place.get("name_as_written"))
                poi_mod = clean_text(issue_place.get("name_modern"))
                poi_canon = resolve_alias("place", poi_mod or poi_raw, poi_raw, alias_lookup) if (poi_raw or poi_mod) else ""

                language = clean_text(analysis.get("language"))
                summary_cs = str(analysis.get("summary_cs") or "")
                corrected = str(analysis.get("corrected_transcription") or "")
                expanded = str(analysis.get("expanded_transcription") or "")
                translation = str(analysis.get("translation_cs") or "")

                cur = conn.execute(
                    """
                    INSERT INTO documents (
                        image, stem, bundle_id, page_order, processed, language, language_folded, script, document_type, continuity,
                        summary_cs, corrected_transcription, expanded_transcription, translation_cs,
                        doc_date_raw, doc_date_iso, doc_year, doc_date_uncertain,
                        place_of_issue_raw, place_of_issue_canonical,
                        archive_stamp, call_number, folio, readability, disputed_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        image,
                        stem,
                        bmeta["bundle_id"],
                        bmeta["page_order"],
                        clean_text(record.get("processed")),
                        language,
                        fold_text(language),
                        clean_text(analysis.get("script")),
                        clean_text(analysis.get("document_type")),
                        clean_text(analysis.get("continuity")),
                        summary_cs,
                        corrected,
                        expanded,
                        translation,
                        doc_date_raw,
                        doc_date_iso,
                        doc_year,
                        1 if doc_date.get("uncertain") else 0,
                        poi_raw,
                        poi_canon,
                        clean_text(archival.get("archive_stamp")),
                        clean_text(archival.get("call_number")),
                        clean_text(archival.get("folio")),
                        clean_text(quality.get("readability")),
                        len(analysis.get("disputed_readings") or []),
                    ),
                )
                doc_id = cur.lastrowid
                counts["documents"] += 1

                seen_entity_rows = set()
                unique_doc_entities = {}  # (entity_type, normalized_folded) -> (entity_type, normalized, folded, quote)
                doc_entity_lookup = {}    # (entity_type, folded_variant) -> resolved_name
                fts_entity_tokens = []
                writers = {}     # normalized_folded -> (normalized, quote)
                recipients = {}  # normalized_folded -> (normalized, quote)

                def _add_entity(etype: str, norm_val: str, raw_val: str, role: str, title: str, quote: str, uncertain: bool):
                    norm_clean = clean_text(norm_val)
                    raw_clean = clean_text(raw_val)
                    if not norm_clean and not raw_clean:
                        return
                    resolved = resolve_alias(etype, norm_clean or raw_clean, raw_clean, alias_lookup)
                    resolved_folded = fold_text(resolved)
                    if not resolved or not resolved_folded:
                        return
                    for variant in (norm_clean, raw_clean, resolved):
                        vf = fold_text(variant)
                        if vf:
                            doc_entity_lookup[(etype, vf)] = resolved
                    role_clean = clean_text(role)
                    quote_clean = clean_text(quote)
                    dedup_key = (etype, resolved_folded, role_clean, raw_clean)
                    if dedup_key in seen_entity_rows:
                        return
                    seen_entity_rows.add(dedup_key)

                    conn.execute(
                        """
                        INSERT INTO entities (
                            document_id, entity_type, normalized, normalized_folded,
                            as_written, role, title_or_function, quote, uncertain
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            doc_id, etype, resolved, resolved_folded, raw_clean,
                            role_clean, clean_text(title), quote_clean, 1 if uncertain else 0,
                        ),
                    )
                    counts["entities"] += 1
                    fts_entity_tokens.extend([resolved, raw_clean])

                    node_key = (etype, resolved_folded)
                    if node_key not in unique_doc_entities:
                        unique_doc_entities[node_key] = (etype, resolved, resolved_folded, quote_clean)
                    elif not unique_doc_entities[node_key][3] and quote_clean:
                        unique_doc_entities[node_key] = (etype, resolved, resolved_folded, quote_clean)

                    if etype == "person":
                        if role_clean == "pisatel" and resolved_folded not in writers:
                            writers[resolved_folded] = (resolved, quote_clean)
                        elif role_clean == "adresát" and resolved_folded not in recipients:
                            recipients[resolved_folded] = (resolved, quote_clean)

                if poi_canon:
                    _add_entity(
                        "place",
                        poi_canon,
                        poi_raw,
                        clean_text(issue_place.get("role")) or "místo vydání",
                        "",
                        issue_place.get("quote", ""),
                        bool(issue_place.get("uncertain")),
                    )

                for place in entities.get("places") or []:
                    _add_entity(
                        "place",
                        place.get("name_modern") or place.get("name_as_written", ""),
                        place.get("name_as_written", ""),
                        place.get("role") or "zmíněné",
                        "",
                        place.get("quote", ""),
                        bool(place.get("uncertain")),
                    )

                for person in entities.get("persons") or []:
                    _add_entity(
                        "person",
                        person.get("name_normalized") or person.get("name_as_written", ""),
                        person.get("name_as_written", ""),
                        person.get("role") or "zmíněný",
                        person.get("title_or_function", ""),
                        person.get("quote", ""),
                        bool(person.get("uncertain")),
                    )

                for org in entities.get("organizations") or []:
                    _add_entity(
                        "organization",
                        org.get("name_normalized") or org.get("name_as_written", ""),
                        org.get("name_as_written", ""),
                        "zmíněná",
                        "",
                        org.get("quote", ""),
                        False,
                    )

                # Data (datum vydání + zmíněná data)
                if doc_date_raw or doc_date_iso:
                    conn.execute(
                        """
                        INSERT INTO dates (document_id, kind, as_written, normalized, year, meaning, quote, uncertain)
                        VALUES (?, 'document_date', ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            doc_id, doc_date_raw, doc_date_iso, doc_year,
                            clean_text(doc_date.get("meaning")) or "datum vydání listiny",
                            clean_text(doc_date.get("quote")), 1 if doc_date.get("uncertain") else 0,
                        ),
                    )
                    counts["dates"] += 1

                for dm in entities.get("dates_mentioned") or []:
                    dm_raw = clean_text(dm.get("as_written"))
                    dm_iso = clean_text(dm.get("normalized"))
                    if not dm_raw and not dm_iso:
                        continue
                    conn.execute(
                        """
                        INSERT INTO dates (document_id, kind, as_written, normalized, year, meaning, quote, uncertain)
                        VALUES (?, 'mentioned', ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            doc_id, dm_raw, dm_iso, extract_year(dm_iso),
                            clean_text(dm.get("meaning")), clean_text(dm.get("quote")),
                            1 if dm.get("uncertain") else 0,
                        ),
                    )
                    counts["dates"] += 1

                # Částky
                for am in entities.get("amounts") or []:
                    am_raw = clean_text(am.get("as_written"))
                    am_val = am.get("value")
                    am_curr = clean_text(am.get("currency"))
                    if not am_raw and am_val is None and not am_curr:
                        continue
                    num_val = float(am_val) if am_val is not None else None
                    conn.execute(
                        """
                        INSERT INTO amounts (
                            document_id, as_written, value, currency, currency_folded, meaning, quote, uncertain
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            doc_id, am_raw, num_val, am_curr, fold_text(am_curr),
                            clean_text(am.get("meaning")), clean_text(am.get("quote")),
                            1 if am.get("uncertain") else 0,
                        ),
                    )
                    counts["amounts"] += 1

                # Témata
                topic_texts = []
                for topic in entities.get("topics") or []:
                    t_clean = clean_text(topic)
                    if not t_clean:
                        continue
                    conn.execute(
                        "INSERT INTO topics (document_id, topic, topic_folded) VALUES (?, ?, ?)",
                        (doc_id, t_clean, fold_text(t_clean)),
                    )
                    topic_texts.append(t_clean)
                    counts["topics"] += 1

                # Hrany vztahů (sémantické vztahy + přímé role + ko-výskyt)
                direct_pairs = set()

                def _insert_edge(
                    stype: str,
                    sname: str,
                    sfold: str,
                    ttype: str,
                    tname: str,
                    tfold: str,
                    rel: str,
                    quote: str,
                    predicate: str = "",
                    uncertain: bool = False,
                ):
                    pred_clean = clean_text(predicate)
                    conn.execute(
                        """
                        INSERT INTO edges (
                            document_id, source_type, source_name, source_folded,
                            target_type, target_name, target_folded, relation,
                            predicate, predicate_folded, quote, uncertain
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            doc_id, stype, sname, sfold, ttype, tname, tfold, rel,
                            pred_clean, fold_text(pred_clean), quote, 1 if uncertain else 0,
                        ),
                    )
                    counts["edges"] += 1

                seen_semantic_edges = {}
                for rel_item in entities.get("relations") or []:
                    if not isinstance(rel_item, dict):
                        continue
                    stype = clean_text(rel_item.get("subject_type"))
                    ttype = clean_text(rel_item.get("object_type"))
                    if stype not in ENTITY_TYPES or ttype not in ENTITY_TYPES:
                        continue
                    subj_raw = clean_text(rel_item.get("subject"))
                    obj_raw = clean_text(rel_item.get("object"))
                    pred_clean = clean_text(rel_item.get("predicate"))
                    pred_fold = fold_text(pred_clean)
                    if not subj_raw or not obj_raw or not pred_clean or not pred_fold:
                        continue
                    rel_quote = clean_text(rel_item.get("quote"))
                    rel_uncertain = bool(rel_item.get("uncertain"))

                    subj_mapped = doc_entity_lookup.get((stype, fold_text(subj_raw)), subj_raw)
                    subj_resolved = resolve_alias(stype, subj_mapped, subj_raw, alias_lookup)
                    sfold = fold_text(subj_resolved)

                    obj_mapped = doc_entity_lookup.get((ttype, fold_text(obj_raw)), obj_raw)
                    obj_resolved = resolve_alias(ttype, obj_mapped, obj_raw, alias_lookup)
                    tfold = fold_text(obj_resolved)

                    if not sfold or not tfold or (stype, sfold) == (ttype, tfold):
                        continue

                    if (stype, sfold) not in unique_doc_entities:
                        _add_entity(stype, subj_resolved, subj_raw, DEFAULT_ROLE_BY_TYPE[stype], "", rel_quote, rel_uncertain)
                    if (ttype, tfold) not in unique_doc_entities:
                        _add_entity(ttype, obj_resolved, obj_raw, DEFAULT_ROLE_BY_TYPE[ttype], "", rel_quote, rel_uncertain)

                    fts_entity_tokens.append(pred_clean)
                    skey = (stype, sfold, ttype, tfold, pred_fold)
                    if skey not in seen_semantic_edges:
                        seen_semantic_edges[skey] = [subj_resolved, obj_resolved, pred_clean, rel_quote, rel_uncertain]
                    else:
                        prev = seen_semantic_edges[skey]
                        prev[3] = _join_quotes(prev[3], rel_quote)
                        prev[4] = prev[4] or rel_uncertain

                for (stype, sfold, ttype, tfold, _pfold), (sname, tname, pred_clean, rel_quote, rel_uncertain) in seen_semantic_edges.items():
                    _insert_edge(
                        stype, sname, sfold,
                        ttype, tname, tfold,
                        "semanticky",
                        rel_quote,
                        predicate=pred_clean,
                        uncertain=rel_uncertain,
                    )
                    direct_pairs.add(frozenset([(stype, sfold), (ttype, tfold)]))

                intra_pa_pairs: set[tuple[str, str]] = set()
                for w_fold, (w_name, w_quote) in writers.items():
                    for r_fold, (r_name, r_quote) in recipients.items():
                        if w_fold == r_fold:
                            continue
                        _insert_edge(
                            "person", w_name, w_fold,
                            "person", r_name, r_fold,
                            "pisatel_adresat",
                            _join_quotes(w_quote, r_quote),
                        )
                        direct_pairs.add(frozenset([("person", w_fold), ("person", r_fold)]))
                        intra_pa_pairs.add((w_fold, r_fold))
                page_pa_info[image] = (doc_id, dict(writers), dict(recipients), intra_pa_pairs)

                if poi_canon:
                    poi_fold = fold_text(poi_canon)
                    poi_quote = clean_text(issue_place.get("quote"))
                    for w_fold, (w_name, w_quote) in writers.items():
                        _insert_edge(
                            "person", w_name, w_fold,
                            "place", poi_canon, poi_fold,
                            "misto_vydani",
                            _join_quotes(w_quote, poi_quote),
                        )
                        direct_pairs.add(frozenset([("person", w_fold), ("place", poi_fold)]))
                    _insert_edge(
                        "document", image, fold_text(image),
                        "place", poi_canon, poi_fold,
                        "misto_vydani",
                        poi_quote,
                    )

                capped_entities = list(unique_doc_entities.values())[:MAX_COOCCURRENCE_ENTITIES]
                for i in range(len(capped_entities)):
                    for j in range(i + 1, len(capped_entities)):
                        a = capped_entities[i]
                        b = capped_entities[j]
                        if frozenset([(a[0], a[2]), (b[0], b[2])]) in direct_pairs:
                            continue
                        src, dst = (a, b) if (a[0], a[2]) <= (b[0], b[2]) else (b, a)
                        _insert_edge(
                            src[0], src[1], src[2],
                            dst[0], dst[1], dst[2],
                            "ko_vyskyt",
                            _join_quotes(src[3], dst[3]),
                        )

                # FTS5 záznam bez diakritiky
                conn.execute(
                    """
                    INSERT INTO documents_fts (
                        image, summary_cs, translation_cs, expanded_transcription,
                        corrected_transcription, entities_text, topics_text
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        image,
                        fold_text(summary_cs),
                        fold_text(translation),
                        fold_text(expanded),
                        fold_text(corrected),
                        fold_text(" ".join(t for t in fts_entity_tokens if t)),
                        fold_text(" ".join(topic_texts)),
                    ),
                )

                # Chunky pro RAG (s přenesením existujících embeddingů podle content_hash)
                resolved_names = [v[1] for v in unique_doc_entities.values()]
                for ch in chunk_record(record, resolved_entities=resolved_names, resolved_place=poi_canon):
                    cached = embedding_cache.get(ch["content_hash"])
                    emb_blob, emb_model, emb_dim = cached if cached else (None, "", 0)
                    conn.execute(
                        """
                        INSERT INTO chunks (
                            document_id, image, chunk_index, chunk_kind, text, text_folded,
                            line_start, line_end, content_hash, embedding, embedding_model, embedding_dim
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            doc_id,
                            image,
                            ch["chunk_index"],
                            ch["chunk_kind"],
                            ch["text"],
                            ch["text_folded"],
                            ch["line_start"],
                            ch["line_end"],
                            ch["content_hash"],
                            emb_blob,
                            emb_model,
                            emb_dim,
                        ),
                    )
                    counts["chunks"] += 1

            # Křížové hrany pisatel → adresát napříč stranami téhož svazku
            for bundle in bundles_list:
                if bundle["page_count"] <= 1:
                    continue
                b_writers: dict[str, tuple[str, str]] = {}
                b_recipients: dict[str, tuple[str, str]] = {}
                existing_pa: set[tuple[str, str]] = set()
                first_doc_id = None
                for img in bundle["pages"]:
                    info = page_pa_info.get(img)
                    if info is None:
                        continue
                    d_id, ws, rs, intra = info
                    if first_doc_id is None:
                        first_doc_id = d_id
                    for k, v in ws.items():
                        if k not in b_writers:
                            b_writers[k] = v
                    for k, v in rs.items():
                        if k not in b_recipients:
                            b_recipients[k] = v
                    existing_pa.update(intra)
                if first_doc_id is None:
                    continue
                for w_fold, (w_name, w_quote) in b_writers.items():
                    for r_fold, (r_name, r_quote) in b_recipients.items():
                        if w_fold == r_fold or (w_fold, r_fold) in existing_pa:
                            continue
                        conn.execute(
                            """
                            INSERT INTO edges (
                                document_id, source_type, source_name, source_folded,
                                target_type, target_name, target_folded, relation,
                                predicate, predicate_folded, quote, uncertain
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                first_doc_id, "person", w_name, w_fold,
                                "person", r_name, r_fold, "pisatel_adresat",
                                "", "", _join_quotes(w_quote, r_quote), 0,
                            ),
                        )
                        counts["edges"] += 1
                        existing_pa.add((w_fold, r_fold))

            multipage_bundles = sum(1 for b in bundles_list if b["page_count"] > 1)
            conn.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                [
                    ("schema_version", SCHEMA_VERSION),
                    ("built_at", datetime.now(timezone.utc).isoformat()),
                    ("aliases_count", str(aliases_count)),
                    ("bundles_count", str(multipage_bundles)),
                ],
            )
            conn.commit()
        finally:
            conn.close()
        tmp_path.replace(db_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    return {
        **counts,
        "aliases": aliases_count,
        "bundles": len(bundles_list),
        "multipage_bundles": multipage_bundles,
        "db_path": str(db_path),
    }


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    try:
        resolved = Path(db_path).resolve()
    except (OSError, RuntimeError) as exc:
        raise sqlite3.OperationalError(f"Nelze otevřít databázi: {exc}") from exc
    conn = sqlite3.connect(f"file:{quote(resolved.as_posix(), safe='/')}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _make_snippet(doc_row: sqlite3.Row, query: str) -> str:
    tokens = re.findall(r"[0-9a-z]+", fold_text(query))
    fields = (
        doc_row["summary_cs"],
        doc_row["translation_cs"],
        doc_row["expanded_transcription"],
        doc_row["corrected_transcription"],
    )
    if tokens:
        for text in fields:
            if not text:
                continue
            # Hledáme v originálním textu přibližně; u ASCII/diakritiky zachováme čitelnost originálu.
            plain = str(text)
            folded_chars = []
            orig_positions = []
            for idx, ch in enumerate(plain):
                for dec in unicodedata.normalize("NFD", ch):
                    if unicodedata.category(dec) != "Mn":
                        folded_chars.append(dec.lower())
                        orig_positions.append(idx)
            folded_str = "".join(folded_chars)
            for tok in tokens:
                pos = folded_str.find(tok)
                if pos != -1:
                    orig_idx = orig_positions[pos]
                    start = max(0, orig_idx - 55)
                    end = min(len(plain), orig_idx + 125)
                    snippet = clean_text(plain[start:end])
                    if start > 0:
                        snippet = "…" + snippet
                    if end < len(plain):
                        snippet = snippet + "…"
                    return snippet
    summary = clean_text(doc_row["summary_cs"])
    if len(summary) > 180:
        return summary[:177] + "…"
    return summary or clean_text(doc_row["translation_cs"])[:180]


def _doc_filter_sql(
    lang: str = "",
    doc_type: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    *,
    use_bundle_year: bool = False,
):
    clauses = []
    params = []
    year_expr = "COALESCE(d.doc_year, b.doc_year)" if use_bundle_year else "d.doc_year"
    if lang:
        clauses.append("d.language = ?")
        params.append(lang)
    if doc_type:
        clauses.append("d.document_type = ?")
        params.append(doc_type)
    if year_from is not None:
        clauses.append(f"{year_expr} IS NOT NULL AND {year_expr} >= ?")
        params.append(year_from)
    if year_to is not None:
        clauses.append(f"{year_expr} IS NOT NULL AND {year_expr} <= ?")
        params.append(year_to)
    return (" AND ".join(clauses) if clauses else "1=1"), params


def search_corpus(
    db_path: Path,
    query: str = "",
    lang: str = "",
    doc_type: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    limit: int = 100,
) -> dict:
    """Vyhledá listiny v korpus.db pomocí FTS5 bez diakritiky a volitelných filtrů."""
    limit = max(1, min(int(limit), 500))
    where_sql, params = _doc_filter_sql(
        lang=lang, doc_type=doc_type, year_from=year_from, year_to=year_to, use_bundle_year=True
    )
    fts_expr = fts_query(query)

    conn = _connect_readonly(db_path)
    try:
        if fts_expr:
            sql = f"""
                SELECT d.*, b.title AS bundle_title, b.source AS bundle_source,
                       b.page_count AS page_count, b.doc_year AS bundle_year,
                       bm25(documents_fts) AS rank
                FROM documents_fts
                JOIN documents d ON d.image = documents_fts.image
                JOIN bundles b ON b.id = d.bundle_id
                WHERE documents_fts MATCH ? AND {where_sql}
                ORDER BY rank ASC, COALESCE(NULLIF(d.doc_date_iso, ''), NULLIF(b.doc_date_iso, ''), '9999') ASC, d.image ASC
                LIMIT ?
            """
            rows = conn.execute(sql, [fts_expr, *params, limit]).fetchall()
        else:
            sql = f"""
                SELECT d.*, b.title AS bundle_title, b.source AS bundle_source,
                       b.page_count AS page_count, b.doc_year AS bundle_year,
                       0.0 AS rank
                FROM documents d
                JOIN bundles b ON b.id = d.bundle_id
                WHERE {where_sql}
                ORDER BY COALESCE(NULLIF(d.doc_date_iso, ''), NULLIF(b.doc_date_iso, ''), '9999') ASC, d.image ASC
                LIMIT ?
            """
            rows = conn.execute(sql, [*params, limit]).fetchall()

        results = [
            {
                "image": r["image"],
                "document_type": r["document_type"],
                "language": r["language"],
                "doc_date_raw": r["doc_date_raw"],
                "doc_date_iso": r["doc_date_iso"],
                "doc_year": r["doc_year"],
                "place_of_issue": r["place_of_issue_canonical"],
                "summary_cs": r["summary_cs"],
                "snippet": _make_snippet(r, query),
                "score": round(float(r["rank"]), 4),
                "bundle_id": r["bundle_id"],
                "bundle_title": r["bundle_title"],
                "bundle_source": r["bundle_source"],
                "page_order": r["page_order"],
                "page_count": r["page_count"],
            }
            for r in rows
        ]
    finally:
        conn.close()

    return {"query": query, "fts_query": fts_expr, "total": len(results), "results": results}


def get_graph(
    db_path: Path,
    lang: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    types: tuple[str, ...] | list[str] | None = None,
    relations: tuple[str, ...] | list[str] | None = None,
    predicate: str = "",
    min_weight: int = 1,
    query: str = "",
    limit_edges: int = 300,
) -> dict:
    """Sestaví uzly a agregované hrany vztahů pro interaktivní síť."""
    active_types = tuple(t for t in (types or ENTITY_TYPES) if t in (*ENTITY_TYPES, "document")) or ENTITY_TYPES
    active_relations = tuple(
        r for r in (relations or tuple(RELATION_LABELS))
        if r in RELATION_LABELS
    ) or tuple(RELATION_LABELS)
    pred_filter = fold_text(predicate)
    min_weight = max(1, int(min_weight))
    limit_edges = max(1, min(int(limit_edges), 1000))
    where_sql, params = _doc_filter_sql(
        lang=lang, year_from=year_from, year_to=year_to, use_bundle_year=True
    )

    conn = _connect_readonly(db_path)
    try:
        all_langs = [
            r[0] for r in conn.execute("SELECT DISTINCT language FROM documents WHERE language != '' ORDER BY language")
        ]
        year_bounds = conn.execute(
            "SELECT MIN(COALESCE(d.doc_year, b.doc_year)) AS min_y, "
            "MAX(COALESCE(d.doc_year, b.doc_year)) AS max_y, COUNT(*) AS total, "
            "SUM(CASE WHEN COALESCE(d.doc_year, b.doc_year) IS NULL THEN 1 ELSE 0 END) AS undated "
            "FROM documents d JOIN bundles b ON b.id = d.bundle_id"
        ).fetchone()
        alias_row = conn.execute("SELECT value FROM meta WHERE key = 'aliases_count'").fetchone()
        aliases_count = int(alias_row["value"]) if alias_row else 0

        docs = conn.execute(
            f"SELECT d.*, b.title AS bundle_title, b.source AS bundle_source, "
            f"b.page_count AS page_count, b.doc_year AS bundle_year "
            f"FROM documents d JOIN bundles b ON b.id = d.bundle_id WHERE {where_sql}",
            params,
        ).fetchall()
        doc_by_id = {d["id"]: d for d in docs}
        if not doc_by_id:
            return {
                "nodes": [],
                "edges": [],
                "meta": {
                    "languages": all_langs,
                    "predicates": [],
                    "min_year": year_bounds["min_y"],
                    "max_year": year_bounds["max_y"],
                    "total_docs": year_bounds["total"],
                    "filtered_docs": 0,
                    "undated_docs": year_bounds["undated"] or 0,
                    "aliases_count": aliases_count,
                },
            }

        placeholders = ",".join("?" for _ in doc_by_id)
        doc_ids = list(doc_by_id.keys())

        ent_rows = conn.execute(
            f"SELECT * FROM entities WHERE document_id IN ({placeholders})", doc_ids
        ).fetchall()

        nodes_map = {}
        for er in ent_rows:
            etype = er["entity_type"]
            if etype not in active_types:
                continue
            nid = f"{etype}:{er['normalized_folded']}"
            doc = doc_by_id[er["document_id"]]
            node = nodes_map.get(nid)
            if node is None:
                node = {
                    "id": nid,
                    "label": er["normalized"],
                    "entity_type": etype,
                    "normalized_folded": er["normalized_folded"],
                    "mention_count": 0,
                    "roles": set(),
                    "variants": set(),
                    "doc_ids": set(),
                    "documents": [],
                    "_seen_docs": set(),
                }
                nodes_map[nid] = node
            node["mention_count"] += 1
            if er["role"]:
                node["roles"].add(er["role"])
            if er["as_written"]:
                node["variants"].add(er["as_written"])
            node["variants"].add(er["normalized"])
            node["doc_ids"].add(doc["id"])
            if doc["id"] not in node["_seen_docs"]:
                node["_seen_docs"].add(doc["id"])
                node["documents"].append(
                    {
                        "image": doc["image"],
                        "doc_date_raw": doc["doc_date_raw"],
                        "doc_date_iso": doc["doc_date_iso"],
                        "language": doc["language"],
                        "document_type": doc["document_type"],
                        "summary_cs": doc["summary_cs"],
                        "role": er["role"],
                        "quote": er["quote"],
                        "bundle_id": doc["bundle_id"],
                        "bundle_title": doc["bundle_title"],
                        "page_order": doc["page_order"],
                        "page_count": doc["page_count"],
                    }
                )

        if "document" in active_types:
            for doc in docs:
                nid = f"document:{fold_text(doc['image'])}"
                nodes_map[nid] = {
                    "id": nid,
                    "label": doc["image"],
                    "entity_type": "document",
                    "normalized_folded": fold_text(doc["image"]),
                    "mention_count": 1,
                    "roles": {"listina"},
                    "variants": {doc["image"]},
                    "doc_ids": {doc["id"]},
                    "documents": [
                        {
                            "image": doc["image"],
                            "doc_date_raw": doc["doc_date_raw"],
                            "doc_date_iso": doc["doc_date_iso"],
                            "language": doc["language"],
                            "document_type": doc["document_type"],
                            "summary_cs": doc["summary_cs"],
                            "role": "listina",
                            "quote": "",
                            "bundle_id": doc["bundle_id"],
                            "bundle_title": doc["bundle_title"],
                            "page_order": doc["page_order"],
                            "page_count": doc["page_count"],
                        }
                    ],
                    "_seen_docs": {doc["id"]},
                }

        edge_rows = conn.execute(
            f"SELECT * FROM edges WHERE document_id IN ({placeholders})", doc_ids
        ).fetchall()

        available_predicates = {}
        edges_agg = {}
        for er in edge_rows:
            er_keys = er.keys()
            pred_clean = clean_text(er["predicate"]) if "predicate" in er_keys else ""
            pred_fold = fold_text(pred_clean)
            er_uncertain = bool(er["uncertain"]) if "uncertain" in er_keys else False
            if pred_clean and pred_fold not in available_predicates:
                available_predicates[pred_fold] = pred_clean

            rel = er["relation"]
            if rel not in active_relations:
                continue
            if er["source_type"] not in active_types or er["target_type"] not in active_types:
                continue
            src_id = f"{er['source_type']}:{er['source_folded']}"
            dst_id = f"{er['target_type']}:{er['target_folded']}"
            if src_id not in nodes_map or dst_id not in nodes_map:
                continue

            rel_label = pred_clean if pred_clean else RELATION_LABELS.get(rel, rel)
            if pred_filter and pred_filter not in fold_text(rel_label):
                continue

            ekey = (src_id, dst_id, rel, pred_fold)
            edge_id = f"{src_id}|{rel}:{pred_fold}|{dst_id}" if pred_fold else f"{src_id}|{rel}|{dst_id}"
            edge = edges_agg.get(ekey)
            if edge is None:
                edge = {
                    "id": edge_id,
                    "source": src_id,
                    "target": dst_id,
                    "source_label": nodes_map[src_id]["label"],
                    "target_label": nodes_map[dst_id]["label"],
                    "source_type": er["source_type"],
                    "target_type": er["target_type"],
                    "relation": rel,
                    "predicate": pred_clean,
                    "relation_label": rel_label,
                    "directed": rel != "ko_vyskyt",
                    "uncertain": er_uncertain,
                    "documents": [],
                    "_seen_docs": {},
                }
                edges_agg[ekey] = edge
            elif er_uncertain:
                edge["uncertain"] = True

            doc = doc_by_id[er["document_id"]]
            if doc["id"] not in edge["_seen_docs"]:
                doc_entry = {
                    "image": doc["image"],
                    "doc_date_raw": doc["doc_date_raw"],
                    "doc_date_iso": doc["doc_date_iso"],
                    "language": doc["language"],
                    "document_type": doc["document_type"],
                    "summary_cs": doc["summary_cs"],
                    "predicate": pred_clean,
                    "quote": er["quote"],
                    "uncertain": er_uncertain,
                    "bundle_id": doc["bundle_id"],
                    "bundle_title": doc["bundle_title"],
                    "page_order": doc["page_order"],
                    "page_count": doc["page_count"],
                }
                edge["_seen_docs"][doc["id"]] = doc_entry
                edge["documents"].append(doc_entry)
            else:
                existing_entry = edge["_seen_docs"][doc["id"]]
                existing_entry["quote"] = _join_quotes(existing_entry["quote"], er["quote"])
                existing_entry["uncertain"] = existing_entry["uncertain"] or er_uncertain
    finally:
        conn.close()

    kept_edges = []
    for edge in edges_agg.values():
        edge["documents"].sort(key=lambda d: (d["doc_date_iso"] or "9999", d["image"]))
        edge["weight"] = len(edge["documents"])
        del edge["_seen_docs"]
        if edge["weight"] >= min_weight:
            kept_edges.append(edge)

    q_fold = fold_text(query)
    if q_fold:
        matched_ids = {
            nid for nid, node in nodes_map.items()
            if q_fold in fold_text(node["label"])
            or any(q_fold in fold_text(v) for v in node["variants"])
        }
        neighbor_ids = set(matched_ids)
        for edge in kept_edges:
            if edge["source"] in matched_ids or edge["target"] in matched_ids:
                neighbor_ids.add(edge["source"])
                neighbor_ids.add(edge["target"])
        kept_edges = [e for e in kept_edges if e["source"] in neighbor_ids and e["target"] in neighbor_ids]
        if pred_filter:
            edge_nodes = {e["source"] for e in kept_edges} | {e["target"] for e in kept_edges}
            allowed_node_ids = neighbor_ids & edge_nodes
        else:
            allowed_node_ids = neighbor_ids
    elif min_weight > 1 or pred_filter:
        allowed_node_ids = {e["source"] for e in kept_edges} | {e["target"] for e in kept_edges}
    else:
        allowed_node_ids = set(nodes_map.keys())

    def _edge_priority(e: dict) -> int:
        if e["relation"] == "semanticky":
            return 0
        if e["relation"] != "ko_vyskyt":
            return 1
        return 2

    kept_edges.sort(
        key=lambda e: (_edge_priority(e), -e["weight"], e["source"], e["target"], e["predicate"])
    )
    kept_edges = kept_edges[:limit_edges]
    sorted_predicates = sorted(available_predicates.values(), key=lambda p: (fold_text(p), p))

    nodes_out = []
    for nid in allowed_node_ids:
        node = nodes_map[nid]
        node["documents"].sort(key=lambda d: (d["doc_date_iso"] or "9999", d["image"]))
        nodes_out.append(
            {
                "id": node["id"],
                "label": node["label"],
                "entity_type": node["entity_type"],
                "normalized_folded": node["normalized_folded"],
                "doc_count": len(node["doc_ids"]),
                "mention_count": node["mention_count"],
                "roles": sorted(node["roles"]),
                "variants": sorted(node["variants"]),
                "documents": node["documents"],
            }
        )
    nodes_out.sort(key=lambda n: (-n["doc_count"], -n["mention_count"], n["label"]))

    return {
        "nodes": nodes_out,
        "edges": kept_edges,
        "meta": {
            "languages": all_langs,
            "predicates": sorted_predicates,
            "min_year": year_bounds["min_y"],
            "max_year": year_bounds["max_y"],
            "total_docs": year_bounds["total"],
            "filtered_docs": len(doc_by_id),
            "undated_docs": year_bounds["undated"] or 0,
            "aliases_count": aliases_count,
        },
    }


def get_timeline(
    db_path: Path,
    lang: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    currency: str = "",
) -> dict:
    """Vrátí chronologickou časovou osu událostí a přehledy částek podle měny, osoby a místa."""
    conn = _connect_readonly(db_path)
    try:
        all_langs = [
            r[0] for r in conn.execute("SELECT DISTINCT language FROM documents WHERE language != '' ORDER BY language")
        ]
        all_currencies = [
            r[0] for r in conn.execute("SELECT DISTINCT currency FROM amounts WHERE currency != '' ORDER BY currency")
        ]
        year_bounds = conn.execute(
            """
            SELECT MIN(y) AS min_y, MAX(y) AS max_y FROM (
                SELECT year AS y FROM dates WHERE year IS NOT NULL
                UNION ALL
                SELECT doc_year AS y FROM documents WHERE doc_year IS NOT NULL
            )
            """
        ).fetchone()

        doc_where = []
        doc_params = []
        if lang:
            doc_where.append("d.language = ?")
            doc_params.append(lang)
        doc_where_sql = " AND ".join(doc_where) if doc_where else "1=1"
        docs = conn.execute(
            f"SELECT d.*, b.title AS bundle_title, b.source AS bundle_source, "
            f"b.page_count AS page_count, b.doc_year AS bundle_year, "
            f"b.doc_date_iso AS bundle_date_iso, b.place_of_issue_canonical AS bundle_place "
            f"FROM documents d JOIN bundles b ON b.id = d.bundle_id WHERE {doc_where_sql}",
            doc_params,
        ).fetchall()
        doc_by_id = {d["id"]: d for d in docs}

        if not doc_by_id:
            return {
                "events": [],
                "by_year": [],
                "amounts": [],
                "summary": {"by_currency": [], "by_person": [], "by_place": []},
                "meta": {
                    "languages": all_langs,
                    "currencies": all_currencies,
                    "min_year": year_bounds["min_y"],
                    "max_year": year_bounds["max_y"],
                },
            }

        placeholders = ",".join("?" for _ in doc_by_id)
        doc_ids = list(doc_by_id.keys())

        ent_rows = conn.execute(
            f"SELECT document_id, entity_type, normalized, role FROM entities WHERE document_id IN ({placeholders})",
            doc_ids,
        ).fetchall()
        persons_by_doc = defaultdict(list)
        places_by_doc = defaultdict(list)
        seen_p = set()
        seen_pl = set()
        for er in ent_rows:
            if er["entity_type"] == "person":
                key = (er["document_id"], er["normalized"], er["role"])
                if key not in seen_p:
                    seen_p.add(key)
                    persons_by_doc[er["document_id"]].append({"name": er["normalized"], "role": er["role"]})
            elif er["entity_type"] == "place":
                key = (er["document_id"], er["normalized"])
                if key not in seen_pl:
                    seen_pl.add(key)
                    places_by_doc[er["document_id"]].append(er["normalized"])

        date_rows = conn.execute(
            f"SELECT * FROM dates WHERE document_id IN ({placeholders})", doc_ids
        ).fetchall()
        events = []
        year_counts = defaultdict(lambda: {"document_dates": 0, "mentioned_dates": 0})
        for dr in date_rows:
            doc = doc_by_id[dr["document_id"]]
            ev_year = dr["year"] if dr["year"] is not None else (
                doc["doc_year"] if doc["doc_year"] is not None else doc["bundle_year"]
            )
            if year_from is not None and (ev_year is None or ev_year < year_from):
                continue
            if year_to is not None and (ev_year is None or ev_year > year_to):
                continue
            if ev_year is not None:
                if dr["kind"] == "document_date":
                    year_counts[ev_year]["document_dates"] += 1
                else:
                    year_counts[ev_year]["mentioned_dates"] += 1
            events.append(
                {
                    "kind": dr["kind"],
                    "as_written": dr["as_written"],
                    "normalized": dr["normalized"],
                    "year": ev_year,
                    "meaning": dr["meaning"],
                    "quote": dr["quote"],
                    "uncertain": bool(dr["uncertain"]),
                    "image": doc["image"],
                    "document_type": doc["document_type"],
                    "language": doc["language"],
                    "doc_date_iso": doc["doc_date_iso"],
                    "place_of_issue": doc["place_of_issue_canonical"],
                    "summary_cs": doc["summary_cs"],
                    "persons": persons_by_doc[doc["id"]],
                    "bundle_id": doc["bundle_id"],
                    "bundle_title": doc["bundle_title"],
                    "page_order": doc["page_order"],
                    "page_count": doc["page_count"],
                }
            )
        events.sort(
            key=lambda e: (e["normalized"] or "9999", 0 if e["kind"] == "document_date" else 1, e["image"])
        )
        by_year = [
            {
                "year": y,
                "document_dates": year_counts[y]["document_dates"],
                "mentioned_dates": year_counts[y]["mentioned_dates"],
                "total": year_counts[y]["document_dates"] + year_counts[y]["mentioned_dates"],
            }
            for y in sorted(year_counts)
        ]

        curr_fold = fold_text(currency)
        amount_rows = conn.execute(
            f"SELECT * FROM amounts WHERE document_id IN ({placeholders})", doc_ids
        ).fetchall()
        amounts = []
        by_curr = defaultdict(lambda: {"count": 0, "total_value": 0.0, "has_value": False, "docs": set()})
        by_person = defaultdict(lambda: {"count": 0, "total_value": 0.0, "has_value": False, "docs": set()})
        by_place = defaultdict(lambda: {"count": 0, "total_value": 0.0, "has_value": False, "docs": set()})

        for ar in amount_rows:
            doc = doc_by_id[ar["document_id"]]
            doc_year = doc["doc_year"] if doc["doc_year"] is not None else doc["bundle_year"]
            if year_from is not None and (doc_year is None or doc_year < year_from):
                continue
            if year_to is not None and (doc_year is None or doc_year > year_to):
                continue
            if curr_fold and ar["currency_folded"] != curr_fold:
                continue

            curr_label = ar["currency"] or "(neuvedeno)"
            val = ar["value"]
            doc_persons = persons_by_doc[doc["id"]]
            doc_place = (
                doc["place_of_issue_canonical"]
                or doc["bundle_place"]
                or (places_by_doc[doc["id"]][0] if places_by_doc[doc["id"]] else "(neuvedeno)")
            )

            amounts.append(
                {
                    "as_written": ar["as_written"],
                    "value": val,
                    "currency": ar["currency"],
                    "meaning": ar["meaning"],
                    "quote": ar["quote"],
                    "uncertain": bool(ar["uncertain"]),
                    "image": doc["image"],
                    "document_type": doc["document_type"],
                    "language": doc["language"],
                    "doc_date_raw": doc["doc_date_raw"],
                    "doc_date_iso": doc["doc_date_iso"] or doc["bundle_date_iso"],
                    "doc_year": doc_year,
                    "place_of_issue": doc["place_of_issue_canonical"] or doc["bundle_place"],
                    "persons": doc_persons,
                    "bundle_id": doc["bundle_id"],
                    "bundle_title": doc["bundle_title"],
                    "page_order": doc["page_order"],
                    "page_count": doc["page_count"],
                }
            )

            c_acc = by_curr[curr_label]
            c_acc["count"] += 1
            c_acc["docs"].add(doc["image"])
            if val is not None:
                c_acc["total_value"] += val
                c_acc["has_value"] = True

            p_names = sorted({p["name"] for p in doc_persons}) or ["(neuvedeno)"]
            for pname in p_names:
                p_acc = by_person[(pname, curr_label)]
                p_acc["count"] += 1
                p_acc["docs"].add(doc["image"])
                if val is not None:
                    p_acc["total_value"] += val
                    p_acc["has_value"] = True

            pl_acc = by_place[(doc_place, curr_label)]
            pl_acc["count"] += 1
            pl_acc["docs"].add(doc["image"])
            if val is not None:
                pl_acc["total_value"] += val
                pl_acc["has_value"] = True

        amounts.sort(key=lambda a: (a["doc_date_iso"] or "9999", a["image"], -(a["value"] or 0)))

        summary = {
            "by_currency": sorted(
                [
                    {
                        "currency": c,
                        "count": v["count"],
                        "total_value": round(v["total_value"], 2) if v["has_value"] else None,
                        "docs": len(v["docs"]),
                    }
                    for c, v in by_curr.items()
                ],
                key=lambda x: (-(x["total_value"] or 0), -x["count"], x["currency"]),
            ),
            "by_person": sorted(
                [
                    {
                        "person": p,
                        "currency": c,
                        "count": v["count"],
                        "total_value": round(v["total_value"], 2) if v["has_value"] else None,
                        "docs": len(v["docs"]),
                    }
                    for (p, c), v in by_person.items()
                ],
                key=lambda x: (-(x["total_value"] or 0), -x["count"], x["person"]),
            ),
            "by_place": sorted(
                [
                    {
                        "place": pl,
                        "currency": c,
                        "count": v["count"],
                        "total_value": round(v["total_value"], 2) if v["has_value"] else None,
                        "docs": len(v["docs"]),
                    }
                    for (pl, c), v in by_place.items()
                ],
                key=lambda x: (-(x["total_value"] or 0), -x["count"], x["place"]),
            ),
        }
    finally:
        conn.close()

    return {
        "events": events,
        "by_year": by_year,
        "amounts": amounts,
        "summary": summary,
        "meta": {
            "languages": all_langs,
            "currencies": all_currencies,
            "min_year": year_bounds["min_y"],
            "max_year": year_bounds["max_y"],
        },
    }


def get_bundles(db_path: Path) -> list[dict]:
    """Vrátí seznam všech logických svazků (listin) z korpus.db včetně seřazených stran."""
    conn = _connect_readonly(db_path)
    try:
        bundle_rows = conn.execute("SELECT * FROM bundles").fetchall()
        doc_rows = conn.execute(
            "SELECT bundle_id, page_order, image, continuity, folio, doc_date_iso, doc_date_raw "
            "FROM documents ORDER BY bundle_id ASC, page_order ASC, image ASC"
        ).fetchall()
    finally:
        conn.close()

    pages_by_bundle: dict[str, list[dict]] = defaultdict(list)
    for dr in doc_rows:
        pages_by_bundle[dr["bundle_id"]].append(
            {
                "image": dr["image"],
                "page_order": dr["page_order"],
                "continuity": dr["continuity"],
                "folio": dr["folio"],
                "doc_date_iso": dr["doc_date_iso"],
                "doc_date_raw": dr["doc_date_raw"],
            }
        )

    bundles = []
    for br in bundle_rows:
        pages = pages_by_bundle.get(br["id"], [])
        bundles.append(
            {
                "id": br["id"],
                "title": br["title"],
                "source": br["source"],
                "page_count": br["page_count"],
                "doc_date_raw": br["doc_date_raw"],
                "doc_date_iso": br["doc_date_iso"],
                "doc_year": br["doc_year"],
                "place_of_issue_canonical": br["place_of_issue_canonical"],
                "language": br["language"],
                "document_type": br["document_type"],
                "summary_cs": br["summary_cs"],
                "note": br["note"],
                "pages": [p["image"] for p in pages],
                "page_details": pages,
            }
        )
    bundles.sort(key=lambda b: (b["doc_date_iso"] or "9999", _natural_image_key(b["pages"][0] if b["pages"] else b["id"])))
    return bundles


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sestaví korpusovou databázi hotovo/korpus.db ze zpracovaných .json.")
    parser.add_argument("--vystup", type=Path, default=PROJECT_DIR / "hotovo", help="složka s výsledky .json")
    parser.add_argument("--db", type=Path, default=None, help="cílová SQLite databáze (výchozí <vystup>/korpus.db)")
    args = parser.parse_args(argv)

    if not args.vystup.is_dir():
        print(f"Složka {args.vystup} neexistuje – nejdřív spusť prepis.py.")
        return 1
    try:
        stats = build_corpus(args.vystup, db_path=args.db)
    except ValueError as err:
        print(f"Chyba: {err}")
        return 1
    print(
        f"✓ {stats['db_path']} ({stats['documents']} listin, {stats['entities']} entit, "
        f"{stats['edges']} hran, {stats['aliases']} aliasů)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
