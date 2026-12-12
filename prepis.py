"""Přepis a překlad fotek archivních listin.

Gemini fotku přepíše, Claude přepis zkontroluje proti fotce, rozepíše zkratky a přeloží.
Spuštění:  python prepis.py --jazyk es --kontext "Sevilla, 1643, notářský zápis"
"""
import argparse
import base64
import io
import os
import sys
from datetime import date
from pathlib import Path

import anthropic
from dotenv import load_dotenv
from google import genai
from google.genai import types
from PIL import Image

import naklady

PROJECT_DIR = Path(__file__).parent
INBOX_DIR = PROJECT_DIR / "inbox"
OUTPUT_DIR = PROJECT_DIR / "hotovo"
PROMPTS_DIR = PROJECT_DIR / "prompts"

MIME_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}

# Popis jazyka jde přímo do promptu, proto je konkrétní (písmo, období).
LANGUAGES = {
    "es": "španělština, 17. století (písmo procesal nebo humanistická kurzíva)",
    "de": "němčina, 17. století, novogotický kurent (latinské výrazy bývají psané humanistickým písmem)",
    # Výčet nejčastějších možností modelu pomáhá, ale nesmí ho svázat – proto "nejspíš".
    "auto": "neurčeno – jazyk, písmo i období urči sám podle listiny "
            "(nejspíš španělština, němčina, latina nebo francouzština, 16.–19. století)",
}

# Gemini bez tohoto nastavení při přetížení (503) hned vzdá. 429 záměrně neopakujeme:
# na bezplatné úrovni znamená vyčerpaný denní limit a čekání by nepomohlo.
GEMINI_RETRY = types.HttpRetryOptions(attempts=5, initial_delay=2.0, max_delay=60.0,
                                      http_status_codes=[500, 502, 503, 504])
# Claude SDK opakuje dočasné chyby samo (výchozí 2×); pro dlouhé dávky přidáme rezervu.
CLAUDE_MAX_RETRIES = 4

# Claude API přijme obrázek do ~5 MB; fotky z mobilu bývají větší. Gemini dostává originál,
# protože právě on čte rukopis a potřebuje co nejvíc detailu.
CLAUDE_MAX_EDGE_PX = 2000


def load_prompt(name: str, **values: str) -> str:
    # Záměrně replace místo str.format: prompty můžou obsahovat složené závorky.
    text = (PROMPTS_DIR / name).read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


def transcribe_with_gemini(client: genai.Client, image_path: Path, language: str, context: str) -> tuple:
    prompt = load_prompt("prepis.md", jazyk=language, kontext=context or "neuveden")
    model = os.environ.get("GEMINI_MODEL", "gemini-4-carbon")
    response = client.models.generate_content(
        model=model,
        contents=[
            types.Part.from_bytes(data=image_path.read_bytes(), mime_type=MIME_TYPES[image_path.suffix.lower()]),
            prompt,
        ],
        # Vysoké rozlišení obrázku: u drobného rukopisu dělá velký rozdíl.
        config=types.GenerateContentConfig(media_resolution=types.MediaResolution.MEDIA_RESOLUTION_HIGH),
    )
    if not response.text:
        raise RuntimeError("Gemini vrátil prázdnou odpověď (možná zablokovaný obsah nebo nečitelná fotka).")
    meta = response.usage_metadata
    # Google účtuje „přemýšlení“ jako výstup, ale vykazuje ho zvlášť – sečteme obojí.
    usage = naklady.Usage(model, meta.prompt_token_count or 0,
                          (meta.candidates_token_count or 0) + (meta.thoughts_token_count or 0))
    return response.text.strip(), usage


def image_for_claude(image_path: Path) -> str:
    """Zmenší fotku a vrátí ji jako base64 JPEG."""
    with Image.open(image_path) as image:
        image = image.convert("RGB")
        image.thumbnail((CLAUDE_MAX_EDGE_PX, CLAUDE_MAX_EDGE_PX))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=90)
    return base64.standard_b64encode(buffer.getvalue()).decode("ascii")


def review_with_claude(client: anthropic.Anthropic, image_path: Path, transcription: str,
                       language: str, context: str) -> tuple:
    response = client.beta.messages.create(
        model=os.environ.get("CLAUDE_MODEL", "claude-opus-5-5"),
        max_tokens=16000,
        output_config={"effort": "high"},
        # Když Claude požadavek odmítne, API ho samo zopakuje na záložním modelu.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=load_prompt("kontrola_preklad.md"),
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                             "data": image_for_claude(image_path)}},
                {"type": "text", "text": f"Jazyk a písmo: {language}\nKontext: {context or 'neuveden'}\n\n"
                                         f"Strojový přepis od Gemini:\n<prepis>\n{transcription}\n</prepis>"},
            ],
        }],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude požadavek odmítl.")
    text = "".join(block.text for block in response.content if block.type == "text").strip()
    if response.stop_reason == "max_tokens":
        text += "\n\n> **Pozor:** odpověď byla useknutá (došel limit délky)."
    # response.model, ne nastavený model: při odmítnutí mohl odpovědět záložní model s jinou cenou.
    return text, naklady.Usage(response.model, response.usage.input_tokens, response.usage.output_tokens)


def build_markdown(image_path: Path, language: str, context: str, transcription: str, review: str,
                   usages: list) -> str:
    return (
        f"# {image_path.name}\n\n"
        f"- **Jazyk:** {language}\n"
        f"- **Kontext:** {context or 'neuveden'}\n"
        f"- **Modely:** {os.environ.get('GEMINI_MODEL', 'gemini-4-carbon')} (přepis), "
        f"{os.environ.get('CLAUDE_MODEL', 'claude-opus-5-5')} (kontrola, překlad)\n"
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
        elif path.suffix.lower() not in MIME_TYPES:
            print(f"– {path.name}: přeskakuji, nepodporovaný formát (podporuji {', '.join(MIME_TYPES)})")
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
    gemini_client = genai.Client(http_options=types.HttpOptions(retry_options=GEMINI_RETRY))
    claude_client = anthropic.Anthropic(max_retries=CLAUDE_MAX_RETRIES)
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
            transcription, gemini_usage = transcribe_with_gemini(gemini_client, image_path, language, args.kontext)
            print(f"… {image_path.name}: kontrola a překlad (Claude)")
            review, claude_usage = review_with_claude(claude_client, image_path, transcription, language,
                                                      args.kontext)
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
