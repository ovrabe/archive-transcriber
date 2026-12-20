"""Levné zpětné doplnění sémantických vztahů do existujících hotovo/*.json bez opakování OCR.

Čte pouze uložený opravený přepis a překlad z hotovo/*.json a volá textový ENTITY_MODEL
(výchozí Claude Haiku, případně Gemini Flash s --jen-gemini). Fotky z inbox/ ke čtení nepotřebuje.

Spuštění:
  python vztahy.py [--vystup hotovo] [--soubor listina1.json] [--znovu] [--jen-gemini]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

from dotenv import load_dotenv

import export_md
import korpus
import modely
import naklady
import prohlizec
import rejstrik

PROJECT_DIR = Path(__file__).parent
INBOX_DIR = PROJECT_DIR / "inbox"
OUTPUT_DIR = PROJECT_DIR / "hotovo"


PENDING_MARKER = ".vztahy.pending"


def _load_pending_marker(output_dir: Path) -> dict:
    marker_path = output_dir / PENDING_MARKER
    if not marker_path.exists():
        return {}
    try:
        loaded = json.loads(marker_path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {"dirty": True}
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return {"dirty": True}


def _save_pending_marker(output_dir: Path, *, updated_full_entities: bool, pending_md: set[str]) -> None:
    rejstrik.atomic_write_text(
        output_dir / PENDING_MARKER,
        json.dumps({
            "dirty": True,
            "updated_full_entities": updated_full_entities,
            "pending_md": sorted(pending_md),
        }),
        encoding="utf-8",
    )


def _iter_record_paths(output_dir: Path, only_file: str = "") -> list[Path]:
    """Vrátí cesty k JSON záznamům stran ve složce output_dir (volitelně jen jeden soubor)."""
    if only_file:
        stem = Path(only_file).stem
        candidate = output_dir / f"{stem}.json"
        if not candidate.exists():
            print(f"✗ {only_file}: záznam {candidate.name} v {output_dir.name}/ neexistuje")
            return []
        return [candidate]
    return [
        p for p in sorted(output_dir.glob("*.json"))
        if not p.name.startswith("_") and p.name != korpus.ALIASES_FILENAME
    ]


def backfill_relations(
    output_dir: Path,
    *,
    inbox_dir: Path | None = None,
    only_file: str = "",
    overwrite: bool = False,
    replace_all_entities: bool = False,
    only_gemini: bool = False,
    model: str = "",
    gemini_client=None,
    claude_client=None,
) -> tuple[int, list[list[naklady.Usage]]]:
    """Doplní pole entities.relations do existujících JSON záznamů. Vrátí (počet_chyb, seznam_spotřeb)."""
    output_dir = Path(output_dir)
    explicit_inbox = inbox_dir is not None
    inbox_dir = Path(inbox_dir) if inbox_dir is not None else (output_dir.parent / "inbox")

    record_paths = _iter_record_paths(output_dir, only_file=only_file)
    if not record_paths:
        if not only_file:
            print(f"V {output_dir.name}/ nejsou žádné JSON záznamy ke zpracování.")
            return 0, []
        return 1, []

    pending_state = _load_pending_marker(output_dir)
    pending_md_stems: set[str] = {
        str(s) for s in (pending_state.get("pending_md") or []) if isinstance(s, str) and s
    }
    target_records = []
    skipped_with_relations: list[tuple[Path, dict]] = []
    repaired_md = False
    failures = 0
    for path in record_paths:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            analysis = record["analysis"]
            entities = record["entities"]
            if not isinstance(analysis, dict) or not isinstance(entities, dict):
                raise TypeError("neplatná struktura")
        except (json.JSONDecodeError, KeyError, TypeError):
            print(f"– {path.name}: není záznam strany, přeskakuji")
            continue

        was_translit_only = record.get("entity_model") == "—"
        has_relations = not was_translit_only and "relations" in entities and isinstance(entities["relations"], list)
        if has_relations and not overwrite:
            md_path = output_dir / f"{path.stem}.md"
            if path.stem in pending_md_stems or not md_path.exists() or md_path.stat().st_mtime_ns < path.stat().st_mtime_ns:
                try:
                    rejstrik.atomic_write_text(md_path, export_md.render(record), encoding="utf-8")
                    repaired_md = True
                    pending_md_stems.discard(path.stem)
                except OSError as error:
                    failures += 1
                    pending_md_stems.add(path.stem)
                    print(f"✗ {md_path.name} (obnova Markdownu): {type(error).__name__}: {error}")
            else:
                pending_md_stems.discard(path.stem)
            skipped_with_relations.append((path, record))
            print(f"– {record.get('image', path.name)}: vztahy už jsou doplněné, přeskakuji (--znovu pro přepsání)")
            continue
        target_records.append((path, record, was_translit_only))

    pages: list[list[naklady.Usage]] = []
    updated_full_entities = bool(pending_state.get("updated_full_entities"))
    updated_paths: list[Path] = []

    if target_records:
        chosen_model = model or (modely.gemini_entity_model() if only_gemini else modely.entity_model())
        use_gemini = only_gemini or chosen_model.startswith("gemini-")

        if use_gemini and gemini_client is None:
            gemini_client, _ = modely.create_clients(need_gemini=True, need_claude=False)
        elif not use_gemini and claude_client is None:
            _, claude_client = modely.create_clients(need_gemini=False, need_claude=True)

        for index, (record_path, record, was_translit_only) in enumerate(target_records):
            image_name = str(record.get("image") or record_path.stem)
            analysis_dict = record["analysis"]
            analysis_input = SimpleNamespace(
                corrected_transcription=str(analysis_dict.get("corrected_transcription") or ""),
                translation_cs=str(analysis_dict.get("translation_cs") or ""),
            )
            print(f"… {image_name}: extrakce vztahů ({chosen_model})")
            try:
                if use_gemini:
                    extracted, usage = modely.extract_entities_with_gemini(
                        gemini_client, analysis_input, model=chosen_model
                    )
                else:
                    extracted, usage = modely.extract_entities(
                        claude_client, analysis_input, model=chosen_model
                    )
            except modely.QuotaExhausted as error:
                failures += 1
                print(f"✗ {error}\n  Dávka zastavena, zbývá projít {len(target_records) - index} záznamů.")
                break
            except Exception as error:
                failures += 1
                print(f"✗ {image_name}: {type(error).__name__}: {error}")
                continue

            if replace_all_entities or was_translit_only:
                record["entities"] = extracted.model_dump()
                updated_full_entities = True
            else:
                record["entities"]["relations"] = [r.model_dump() for r in extracted.relations]

            record["entity_model"] = usage.model
            record["prompt_version"] = modely.prompt_version()
            usage_list = list(record.get("usage") or [])
            usage_list.append(
                {
                    "model": usage.model,
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "cost_usd": usage.cost_usd,
                }
            )
            record["usage"] = usage_list

            pending_md_stems.add(record_path.stem)
            _save_pending_marker(
                output_dir,
                updated_full_entities=updated_full_entities,
                pending_md=pending_md_stems,
            )
            rejstrik.atomic_write_text(record_path, json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            updated_paths.append(record_path)
            md_path = output_dir / f"{record_path.stem}.md"
            rejstrik.atomic_write_text(md_path, export_md.render(record), encoding="utf-8")
            pending_md_stems.discard(record_path.stem)
            _save_pending_marker(
                output_dir,
                updated_full_entities=updated_full_entities,
                pending_md=pending_md_stems,
            )
            naklady.append_to_log(output_dir / "naklady.csv", image_name, [usage])
            pages.append([usage])
            cost = naklady.page_cost([usage])
            rel_count = len(record["entities"]["relations"])
            print(
                f"✓ {image_name}: {rel_count} vztahů"
                + (f" ({cost:.5f} USD)" if cost is not None else "")
            )

    # Opravíme případné nedokončené Markdowny z předchozího běhu i při spuštění s --soubor.
    for stem in list(pending_md_stems):
        other_json = output_dir / f"{stem}.json"
        if not other_json.is_file():
            pending_md_stems.discard(stem)
            continue
        try:
            other_rec = json.loads(other_json.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            pending_md_stems.discard(stem)
            continue
        except OSError as error:
            failures += 1
            print(f"✗ {other_json.name} (obnova Markdownu): {type(error).__name__}: {error}")
            continue

        if not (
            isinstance(other_rec, dict)
            and isinstance(other_rec.get("analysis"), dict)
            and isinstance(other_rec.get("entities"), dict)
        ):
            pending_md_stems.discard(stem)
            continue

        try:
            rejstrik.atomic_write_text(output_dir / f"{stem}.md", export_md.render(other_rec), encoding="utf-8")
            repaired_md = True
            pending_md_stems.discard(stem)
        except OSError as error:
            failures += 1
            print(f"✗ {stem}.md (obnova Markdownu): {type(error).__name__}: {error}")

    relation_paths = [p for p, _ in skipped_with_relations] + updated_paths
    latest_json_mtime = max((p.stat().st_mtime_ns for p in relation_paths if p.exists()), default=0)
    db_path = output_dir / korpus.DB_FILENAME
    viewer_path = output_dir / "prohlizec.html"
    index_path = output_dir / "index.csv"
    has_pending = bool(pending_state)

    need_index = bool(pages or has_pending) and updated_full_entities
    if not need_index and relation_paths and index_path.exists():
        need_index = index_path.stat().st_mtime_ns < latest_json_mtime

    need_corpus = bool(pages or has_pending or repaired_md) or (
        bool(relation_paths) and (not db_path.exists() or db_path.stat().st_mtime_ns < latest_json_mtime)
    )
    want_viewer = viewer_path.exists() or (explicit_inbox and inbox_dir.is_dir())
    need_viewer = want_viewer and (
        bool(pages or has_pending or repaired_md)
        or (bool(relation_paths) and (not viewer_path.exists() or viewer_path.stat().st_mtime_ns < latest_json_mtime))
    )

    if need_index:
        rejstrik.write_index(output_dir)
    if need_corpus:
        korpus.build_corpus(output_dir)
    if need_viewer:
        prohlizec.write_viewer(output_dir, inbox_dir)
    if pending_md_stems:
        _save_pending_marker(
            output_dir,
            updated_full_entities=False,
            pending_md=pending_md_stems,
        )
    elif need_index or need_corpus or need_viewer or not has_pending:
        (output_dir / PENDING_MARKER).unlink(missing_ok=True)
    if pages:
        print("\n" + naklady.summary(pages))

    return failures, pages


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Levně doplní sémantické vztahy do existujících hotovo/*.json přes ENTITY_MODEL (bez OCR)."
    )
    parser.add_argument("--vystup", type=Path, default=OUTPUT_DIR, help="složka s výsledky .json (výchozí hotovo/)")
    parser.add_argument("--inbox", type=Path, default=None, help="složka s fotkami pro aktualizaci prohlížeče")
    parser.add_argument("--soubor", default="", help="zpracovat jen jeden záznam (např. listina1.json nebo listina1.jpg)")
    parser.add_argument("--znovu", action="store_true", help="přepsat vztahy i u záznamů, které už pole relations mají")
    parser.add_argument(
        "--prepsat-udaje",
        action="store_true",
        help="aktualizovat celé TextEntities (osoby, místa, data, částky i vztahy), nejen samotné relations",
    )
    parser.add_argument("--jen-gemini", action="store_true", help="použít GEMINI_ENTITY_MODEL místo Claude ENTITY_MODEL")
    parser.add_argument("--model", default="", help="vlastní model pro extrakci (výchozí ENTITY_MODEL z .env)")
    args = parser.parse_args(argv)

    load_dotenv(PROJECT_DIR / ".env")
    if not args.vystup.is_dir():
        print(f"Složka {args.vystup} neexistuje – nejdřív spusť prepis.py.")
        return 1

    chosen_model = args.model or (modely.gemini_entity_model() if args.jen_gemini else modely.entity_model())
    use_gemini = args.jen_gemini or chosen_model.startswith("gemini-")
    required_key = "GEMINI_API_KEY" if use_gemini else "ANTHROPIC_API_KEY"
    if not os.environ.get(required_key):
        if use_gemini and os.environ.get("GOOGLE_API_KEY"):
            pass
        else:
            print(f"Chybí klíč v .env: {required_key}. Zkopíruj .env.example jako .env a doplň ho.")
            return 1

    inbox_arg = args.inbox if args.inbox is not None else (INBOX_DIR if args.vystup == OUTPUT_DIR else None)
    failures, _ = backfill_relations(
        args.vystup,
        inbox_dir=inbox_arg,
        only_file=args.soubor,
        overwrite=args.znovu,
        replace_all_entities=args.prepsat_udaje,
        only_gemini=args.jen_gemini,
        model=args.model,
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
