"""Přepis a překlad fotek archivních listin.

Gemini fotku přepíše, Claude přepis zkontroluje proti fotce, rozepíše zkratky a přeloží.
Spuštění:  python prepis.py --jazyk es --kontext "Sevilla, 1643, notářský zápis"
"""
import argparse
import os
import sys
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

import modely
import naklady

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


def build_markdown(image_path: Path, language: str, context: str, transcription: str, review: str,
                   usages: list) -> str:
    return (
        f"# {image_path.name}\n\n"
        f"- **Jazyk:** {language}\n"
        f"- **Kontext:** {context or 'neuveden'}\n"
        f"- **Modely:** {modely.gemini_model()} (přepis), {modely.claude_model()} (kontrola, překlad)\n"
        f"- **Zpracováno:** {date.today().isoformat()}\n"
        f"- **Spotřeba:** {naklady.format_usage(usages)}\n\n"
        f"## Surový přepis (Gemini)\n\n{transcription}\n\n"
        f"{review}\n"
    )


def find_images(inbox_dir: Path, only_file: str) -> list:
    if only_file:
        candidates = [inbox_dir / only_file]
    else:
        candidates = sorted(path for path in inbox_dir.iterdir() if path.is_file() and not path.name.startswith("."))
    images = []
    for path in candidates:
        if not path.exists():
            print(f"✗ {path.name}: soubor v {inbox_dir.name}/ neexistuje")
        elif path.suffix.lower() not in modely.MIME_TYPES:
            print(f"– {path.name}: přeskakuji, nepodporovaný formát (podporuji {', '.join(modely.MIME_TYPES)})")
        else:
            images.append(path)
    return images


def main(argv: list = None) -> int:
    # argv umožňuje testům volat main() přímo, bez spouštění dalšího procesu.
    parser = argparse.ArgumentParser(description="Přepis a překlad fotek archivních listin z inbox/.")
    parser.add_argument("--jazyk", required=True, choices=LANGUAGES, help="es = španělština, de = němčina (kurent), auto = model určí jazyk sám")
    parser.add_argument("--kontext", default="", help='např. "Sevilla, 1643, notářský zápis, zmiňuje rod Mendoza"')
    parser.add_argument("--soubor", default="", help="zpracovat jen jeden soubor z inbox/")
    parser.add_argument("--znovu", action="store_true", help="přepsat i fotky, které už výstup mají")
    # Jiné složky slouží hlavně testům, aby nikdy nesáhly na skutečné inbox/ a hotovo/.
    parser.add_argument("--inbox", type=Path, default=INBOX_DIR, help="složka s fotkami (výchozí inbox/)")
    parser.add_argument("--vystup", type=Path, default=OUTPUT_DIR, help="složka pro výsledky (výchozí hotovo/)")
    args = parser.parse_args(argv)

    load_dotenv(PROJECT_DIR / ".env")
    missing = [key for key in ("GEMINI_API_KEY", "ANTHROPIC_API_KEY") if not os.environ.get(key)]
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
    gemini_client, claude_client = modely.create_clients()
    args.vystup.mkdir(parents=True, exist_ok=True)
    failures = 0
    pages = []  # spotřeba každé zpracované strany, pro souhrn na konci

    for image_path in images:
        output_path = args.vystup / f"{image_path.stem}.md"
        if output_path.exists() and not args.znovu:
            print(f"– {image_path.name}: už zpracováno, přeskakuji (--znovu pro nový přepis)")
            continue
        print(f"… {image_path.name}: přepis (Gemini)")
        # Jedna vadná fotka nesmí shodit celou dávku – chybu vypíšeme a jedeme dál.
        try:
            transcription, gemini_usage = modely.transcribe_with_gemini(gemini_client, image_path, language,
                                                                        args.kontext)
            print(f"… {image_path.name}: kontrola a překlad (Claude)")
            review, claude_usage = modely.review_with_claude(claude_client, image_path, transcription,
                                                             language, args.kontext)
        except Exception as error:
            failures += 1
            print(f"✗ {image_path.name}: {type(error).__name__}: {error}")
            continue
        usages = [gemini_usage, claude_usage]
        # U "auto" by se do hlavičky propsal pokyn pro model; čtenáři stačí vědět, kde jazyk najde.
        language_label = "automaticky (viz regest)" if args.jazyk == "auto" else language
        output_path.write_text(build_markdown(image_path, language_label, args.kontext, transcription, review,
                                              usages), encoding="utf-8")
        naklady.append_to_log(args.vystup / "naklady.csv", image_path.name, usages)
        pages.append(usages)
        cost = naklady.page_cost(usages)
        print(f"✓ {image_path.name} → {args.vystup.name}/{output_path.name}"
              + (f" ({cost:.4f} USD)" if cost is not None else ""))

    if pages:
        print("\n" + naklady.summary(pages))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
