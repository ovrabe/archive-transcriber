"""Přepis a překlad fotek archivních listin.

Gemini fotku přepíše, Claude přepis zkontroluje proti fotce, rozepíše zkratky a přeloží.
Spuštění:  python prepis.py --jazyk es --kontext "Sevilla, 1643, notářský zápis"
"""
import argparse
import os
import sys
import json
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

import export_md
import modely
import naklady
import prohlizec
import rejstrik
import struktura

PROJECT_DIR = Path(__file__).parent
INBOX_DIR = PROJECT_DIR / "inbox"
OUTPUT_DIR = PROJECT_DIR / "hotovo"

# Popis jazyka jde přímo do promptu, proto je konkrétní (písmo, období).
LANGUAGES = {
    "es": "španělština, 17. století (písmo procesal nebo humanistická kurzíva)",
    "de": "němčina, 17. století, novogotický kurent (latinské výrazy bývají psané humanistickým písmem)",
    # Výčet nejčastějších možností modelu pomáhá, ale nesmí ho svázat – proto "nejspíš".
    "auto": "neurčeno – jazyk, písmo i období urči sám podle listiny "
            "(nejspíš španělština, němčina, latina nebo francouzština, 16.–19. století)",
}


def build_record(image_path: Path, language_hint: str, context: str, transcription: str, analysis,
                 entities, usages: list, gemini_model: str = "", review_model: str = "",
                 entities_model: str = "", prompt_ver: str = "") -> dict:
    """Vše o jedné straně v jednom záznamu. Ukládá se jako JSON a z něj vzniká .md i databáze."""
    return {
        "image": image_path.name,
        "processed": date.today().isoformat(),
        "gemini_model": gemini_model or modely.gemini_model(),
        "claude_model": review_model or modely.claude_model(),
        "entity_model": entities_model or modely.entity_model(),
        "prompt_version": prompt_ver or modely.prompt_version(),
        "language_hint": language_hint,
        "context": context,
        "gemini_transcription": transcription,
        "usage": [{"model": u.model, "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
                   "cost_usd": u.cost_usd} for u in usages],
        "analysis": analysis.model_dump(),
        "entities": entities.model_dump(),
    }


def stored_transcription(output_dir: Path, stem: str) -> tuple:
    """Přepis od Gemini z dřívějšího výsledku (.json, nebo .md starého formátu) a model, který ho udělal.

    Slouží k zopakování Claudovy části bez placení Gemini – při ladění promptu nebo převodu starých výsledků.
    """
    record_path = output_dir / f"{stem}.json"
    if record_path.exists():
        record = json.loads(record_path.read_text(encoding="utf-8"))
        return record["gemini_transcription"], record["gemini_model"]
    markdown_path = output_dir / f"{stem}.md"
    if markdown_path.exists():
        text = markdown_path.read_text(encoding="utf-8")
        if "## Surový přepis (Gemini)\n" in text:
            section = text.split("## Surový přepis (Gemini)\n", 1)[1].split("\n## ", 1)[0]
            # Ve starém formátu Claude někdy připsal upozornění jako citaci (> …); to k přepisu nepatří.
            lines = [line for line in section.strip().splitlines() if not line.startswith(">")]
            model = text.split("**Modely:** ", 1)[1].split(" ", 1)[0] if "**Modely:** " in text else "neznámý"
            return "\n".join(lines).strip(), model
    return None, None


def _pending_outputs_path(output_dir: Path, stem: str) -> Path:
    return output_dir / f".{stem}.pending"


def _recover_derived_outputs(output_dir: Path, stem: str, record_path: Path, output_path: Path) -> tuple[bool, bool]:
    """Z uloženého JSON záznamu doplní chybějící .md a řádek v naklady.csv bez volání API.

    Vrátí (valid_record, repaired_any). Neplatný/cizí soubor bezpečně přeskočí beze změny.
    """
    pending_path = _pending_outputs_path(output_dir, stem)
    pending_state: dict | None = None
    if pending_path.exists():
        try:
            loaded = json.loads(pending_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                pending_state = loaded
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            pending_state = {"md": False, "cost": False}

    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("analysis"), dict)
            or not isinstance(record.get("entities"), dict)
        ):
            return False, False
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return False, False

    repaired = False
    need_md = not output_path.exists() or (pending_state is not None and not pending_state.get("md"))
    if need_md:
        rejstrik.atomic_write_text(output_path, export_md.render(record), encoding="utf-8")
        if pending_state is not None:
            pending_state["md"] = True
            rejstrik.atomic_write_text(pending_path, json.dumps(pending_state), encoding="utf-8")
        repaired = True

    cost_pending = pending_state is not None and not pending_state.get("cost")
    raw_offset = pending_state.get("cost_byte_offset") if pending_state is not None else None
    cost_byte_offset = raw_offset if isinstance(raw_offset, int) else None
    if naklady.ensure_logged_from_record(
        output_dir / "naklady.csv",
        record,
        force_if_pending=cost_pending,
        cost_byte_offset=cost_byte_offset,
    ):
        repaired = True

    if pending_path.exists():
        pending_path.unlink(missing_ok=True)
    return True, repaired


def find_images(inbox_dir: Path, only_file: str) -> list:
    if only_file:
        candidates = [inbox_dir / only_file]
    else:
        candidates = sorted(path for path in inbox_dir.iterdir() if path.is_file() and not path.name.startswith("."))
    images = []
    seen_stems = {}
    for path in candidates:
        if not path.exists():
            print(f"✗ {path.name}: soubor v {inbox_dir.name}/ neexistuje")
        elif path.suffix.lower() not in modely.MIME_TYPES:
            print(f"– {path.name}: přeskakuji, nepodporovaný formát (podporuji {', '.join(modely.MIME_TYPES)})")
        elif path.stem in seen_stems:
            print(f"✗ {path.name}: kolize názvu s {seen_stems[path.stem]} (stejný název bez přípony), přeskakuji")
        else:
            seen_stems[path.stem] = path.name
            images.append(path)
    return images


def main(argv: list = None) -> int:
    # argv umožňuje testům volat main() přímo, bez spouštění dalšího procesu.
    parser = argparse.ArgumentParser(description="Přepis a překlad fotek archivních listin z inbox/.")
    parser.add_argument("--jazyk", required=True, choices=LANGUAGES, help="es = španělština, de = němčina (kurent), auto = model určí jazyk sám")
    parser.add_argument("--kontext", default="", help='např. "Sevilla, 1643, notářský zápis, zmiňuje rod Mendoza"')
    parser.add_argument("--soubor", default="", help="zpracovat jen jeden soubor z inbox/")
    parser.add_argument("--znovu", action="store_true", help="přepsat i fotky, které už výstup mají")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--jen-claude", action="store_true",
                      help="nevolat Gemini, použít jeho přepis z dřívějšího výsledku (fotky bez něj přeskočí)")
    mode.add_argument("--jen-gemini", action="store_true",
                      help="celou pipeline (přepis, kontrolu i entity) zpracovat jen přes Gemini API")
    parser.add_argument("--usporny", action="store_true",
                        help="úspornější modely: Hydrogen (LOW) + Claude Sonnet (nebo čistě Google u --jen-gemini)")
    parser.add_argument("--jen-prepis", action="store_true",
                        help="jen transliterace a kontrola zkratek – bez překladu, regestu a extrakce entit")
    # Jiné složky slouží hlavně testům, aby nikdy nesáhly na skutečné inbox/ a hotovo/.
    parser.add_argument("--inbox", type=Path, default=INBOX_DIR, help="složka s fotkami (výchozí inbox/)")
    parser.add_argument("--vystup", type=Path, default=OUTPUT_DIR, help="složka pro výsledky (výchozí hotovo/)")
    args = parser.parse_args(argv)

    load_dotenv(PROJECT_DIR / ".env")
    required_keys = []
    if not args.jen_claude:
        required_keys.append("GEMINI_API_KEY")
    if not args.jen_gemini:
        required_keys.append("ANTHROPIC_API_KEY")
    missing = [key for key in required_keys if not os.environ.get(key)]
    if missing:
        print(f"Chybí klíče v .env: {', '.join(missing)}. Zkopíruj .env.example jako .env a doplň je.")
        return 1

    if not args.inbox.is_dir():
        print(f"Složka {args.inbox} neexistuje.")
        return 1
    images = find_images(args.inbox, args.soubor)
    if not images:
        print(f"V {args.inbox.name}/ není nic ke zpracování.")
        return 0

    language = LANGUAGES[args.jazyk]
    gemini_client, claude_client = modely.create_clients(
        need_gemini=not args.jen_claude,
        need_claude=not args.jen_gemini,
    )
    transcribe_kw = {"model": "gemini-4-hydrogen", "thinking_level": "LOW"} if args.usporny else {}
    review_kw = ({"model": "gemini-4-hydrogen", "thinking_level": "LOW"} if (args.jen_gemini and args.usporny)
                 else {"model": "claude-sonnet-5-5"} if (not args.jen_gemini and args.usporny)
                 else {})
    if args.jen_prepis:
        review_kw["translit_only"] = True
    entity_kw = {"model": "gemini-3.8-flash", "thinking_level": "LOW"} if (args.jen_gemini and args.usporny) else {}
    args.vystup.mkdir(parents=True, exist_ok=True)
    failures = 0
    pages = []  # spotřeba každé zpracované strany, pro souhrn na konci
    repaired_any = False
    has_valid_records = False

    for index, image_path in enumerate(images):
        output_path = args.vystup / f"{image_path.stem}.md"
        record_path = args.vystup / f"{image_path.stem}.json"
        # Hotová je strana se záznamem JSON; chybějící odvozené výstupy (.md, naklady.csv) doplníme bez API.
        if record_path.exists() and not args.znovu:
            try:
                is_valid, was_repaired = _recover_derived_outputs(
                    args.vystup, image_path.stem, record_path, output_path
                )
            except Exception as error:
                failures += 1
                print(f"✗ {image_path.name} (obnova výstupů): {type(error).__name__}: {error}")
                continue
            if is_valid:
                has_valid_records = True
            if was_repaired:
                repaired_any = True
                print(f"✓ {image_path.name}: doplněny chybějící výstupy z uloženého JSON bez volání API")
            else:
                print(f"– {image_path.name}: už zpracováno, přeskakuji (--znovu pro nový přepis)")
            continue
        stored_model = ""
        if args.jen_claude:
            transcription, stored_model = stored_transcription(args.vystup, image_path.stem)
            if transcription is None:
                print(f"– {image_path.name}: nemá uložený přepis od Gemini, přeskakuji")
                continue
        else:
            print(f"… {image_path.name}: přepis (Gemini)")
        # Jedna vadná fotka nesmí shodit celou dávku – chybu vypíšeme a jedeme dál.
        try:
            if not args.jen_claude:
                transcription, gemini_usage = modely.transcribe_with_gemini(
                    gemini_client, image_path, language, args.kontext, **transcribe_kw)
            if args.jen_gemini:
                print(f"… {image_path.name}: kontrola{' transliterace' if args.jen_prepis else ' a překlad'} (Gemini)")
                analysis, review_usage = modely.review_with_gemini(
                    gemini_client, image_path, transcription, language, args.kontext, **review_kw)
                if args.jen_prepis:
                    entities, entity_usage = struktura.empty_entities(), None
                else:
                    print(f"… {image_path.name}: osoby, místa, data (Gemini)")
                    entities, entity_usage = modely.extract_entities_with_gemini(
                        gemini_client, analysis, **entity_kw)
            else:
                print(f"… {image_path.name}: kontrola{' transliterace' if args.jen_prepis else ' a překlad'} (Claude)")
                analysis, review_usage = modely.review_with_claude(
                    claude_client, image_path, transcription, language, args.kontext, **review_kw)
                if args.jen_prepis:
                    entities, entity_usage = struktura.empty_entities(), None
                else:
                    print(f"… {image_path.name}: osoby, místa, data (text)")
                    entities, entity_usage = modely.extract_entities(claude_client, analysis)
        except modely.QuotaExhausted as error:
            # Další fotky by narazily na stejný limit; hotové se při příštím spuštění přeskočí.
            failures += 1
            print(f"✗ {error}\n  Dávka zastavena, zbývá projít {len(images) - index} fotek.")
            break
        except Exception as error:
            failures += 1
            print(f"✗ {image_path.name}: {type(error).__name__}: {error}")
            continue
        # Uložený přepis od Gemini už byl zaplacený dřív, do ceny této strany se nepočítá.
        usages = [review_usage] if args.jen_claude else [gemini_usage, review_usage]
        if entity_usage is not None:
            usages.append(entity_usage)
        record = build_record(
            image_path, args.jazyk, args.kontext, transcription, analysis, entities, usages,
            gemini_model=stored_model or gemini_usage.model,
            review_model=review_usage.model,
            entities_model=entity_usage.model if entity_usage is not None else "—",
            prompt_ver=modely.prompt_version(translit_only=args.jen_prepis),
        )
        log_path = args.vystup / "naklady.csv"
        try:
            cost_byte_offset: int | None = log_path.stat().st_size if log_path.is_file() else 0
        except OSError:
            cost_byte_offset = None
        pending_path = _pending_outputs_path(args.vystup, image_path.stem)
        rejstrik.atomic_write_text(
            pending_path,
            json.dumps({"md": False, "cost": False, "cost_byte_offset": cost_byte_offset}),
            encoding="utf-8",
        )
        rejstrik.atomic_write_text(record_path, json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        has_valid_records = True
        try:
            rejstrik.atomic_write_text(output_path, export_md.render(record), encoding="utf-8")
            rejstrik.atomic_write_text(
                pending_path,
                json.dumps({"md": True, "cost": False, "cost_byte_offset": cost_byte_offset}),
                encoding="utf-8",
            )
            naklady.append_to_log(log_path, image_path.name, usages, log_date=record["processed"])
            pending_path.unlink(missing_ok=True)
        except Exception as error:
            failures += 1
            print(f"✗ {image_path.name} (zápis výstupů): {type(error).__name__}: {error}")
            continue
        pages.append(usages)
        cost = naklady.page_cost(usages)
        print(f"✓ {image_path.name} → {args.vystup.name}/{output_path.name}"
              + (f" ({cost:.4f} USD)" if cost is not None else ""))

    need_aggregates = bool(pages or repaired_any) or (
        has_valid_records
        and (
            not (args.vystup / "index.csv").exists()
            or not (args.vystup / "prohlizec.html").exists()
        )
    )
    if need_aggregates:
        rejstrik.write_index(args.vystup)
        prohlizec.write_viewer(args.vystup, args.inbox)
    if pages:
        print("\n" + naklady.summary(pages))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
