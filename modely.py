"""Volání modelů: Gemini přepíše fotku, Claude přepis zkontroluje, rozepíše zkratky a přeloží.

Odděleno od prepis.py, aby stejná volání mohl použít i dávkový režim.
"""
import base64
import io
import os
from pathlib import Path

import anthropic
from google import genai
from google.genai import types
from PIL import Image

import naklady

PROMPTS_DIR = Path(__file__).parent / "prompts"

MIME_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}

# Gemini bez tohoto nastavení při přetížení (503) hned vzdá. 429 záměrně neopakujeme:
# na bezplatné úrovni znamená vyčerpaný denní limit a čekání by nepomohlo.
GEMINI_RETRY = types.HttpRetryOptions(attempts=5, initial_delay=2.0, max_delay=60.0,
                                      http_status_codes=[500, 502, 503, 504])
# Claude SDK opakuje dočasné chyby samo (výchozí 2×); pro dlouhé dávky přidáme rezervu.
CLAUDE_MAX_RETRIES = 4

# Claude API přijme obrázek do ~5 MB; fotky z mobilu bývají větší. Gemini dostává originál,
# protože právě on čte rukopis a potřebuje co nejvíc detailu.
CLAUDE_MAX_EDGE_PX = 2000


def gemini_model() -> str:
    return os.environ.get("GEMINI_MODEL", "gemini-4-carbon")


def claude_model() -> str:
    return os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")


def create_clients() -> tuple:
    gemini_client = genai.Client(http_options=types.HttpOptions(retry_options=GEMINI_RETRY))
    claude_client = anthropic.Anthropic(max_retries=CLAUDE_MAX_RETRIES)
    return gemini_client, claude_client


def load_prompt(name: str, **values: str) -> str:
    # Záměrně replace místo str.format: prompty můžou obsahovat složené závorky.
    text = (PROMPTS_DIR / name).read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


def transcribe_with_gemini(client: genai.Client, image_path: Path, language: str, context: str) -> tuple:
    prompt = load_prompt("prepis.md", jazyk=language, kontext=context or "neuveden")
    model = gemini_model()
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
        model=claude_model(),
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
