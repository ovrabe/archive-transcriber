"""Volání modelů: Gemini přepíše fotku, Claude přepis zkontroluje, rozepíše zkratky a přeloží.

Odděleno od prepis.py, aby stejná volání mohl použít i dávkový režim.
"""
import base64
import hashlib
import io
import os
from pathlib import Path

import anthropic
import pillow_heif
from google import genai
from google.genai import errors, types
from PIL import Image, ImageOps

import naklady
import struktura

pillow_heif.register_heif_opener()

PROMPTS_DIR = Path(__file__).parent / "prompts"

MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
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


class QuotaExhausted(Exception):
    """Vyčerpaný limit Gemini (429). Další fotky by selhaly taky, proto se dávka zastaví."""


def _quota_message(error: errors.ClientError) -> str:
    message = "Vyčerpaný limit Gemini."
    # Google v odpovědi posílá, za jak dlouho zkusit znovu, např. "56265s".
    body = error.details if isinstance(error.details, dict) else {}
    for item in body.get("error", {}).get("details", []):
        delay = str(item.get("retryDelay", "")).rstrip("s")
        if delay.isdigit():
            hours, minutes = divmod(int(delay) // 60, 60)
            message += f" Zkuste to znovu za {hours} h {minutes} min"
            break
    else:
        message += " Zkuste to znovu později"
    return message + ", nebo v Google AI Studio zapněte placenou úroveň."


def gemini_model() -> str:
    return os.environ.get("GEMINI_MODEL", "gemini-4-carbon")


def claude_model() -> str:
    return os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")


def entity_model() -> str:
    # Vytažení údajů z hotového textu nepotřebuje silný model; Haiku stojí zlomek ceny Opusu.
    return os.environ.get("ENTITY_MODEL", "claude-haiku-5-5")


def create_clients() -> tuple:
    gemini_client = genai.Client(http_options=types.HttpOptions(retry_options=GEMINI_RETRY))
    claude_client = anthropic.Anthropic(max_retries=CLAUDE_MAX_RETRIES)
    return gemini_client, claude_client


def prompt_version() -> str:
    """Krátký otisk obou promptů: z uloženého výsledku pak jde zpětně poznat, jakým zadáním vznikl."""
    digest = hashlib.sha256()
    for name in ("prepis.md", "kontrola_preklad.md", "udaje.md"):
        digest.update((PROMPTS_DIR / name).read_bytes())
    return digest.hexdigest()[:10]


def load_prompt(name: str, **values: str) -> str:
    # Záměrně replace místo str.format: prompty můžou obsahovat složené závorky.
    text = (PROMPTS_DIR / name).read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


def _generate(client: genai.Client, model: str, image_path: Path, prompt: str):
    return client.models.generate_content(
        model=model,
        contents=[
            types.Part.from_bytes(data=image_path.read_bytes(), mime_type=MIME_TYPES[image_path.suffix.lower()]),
            prompt,
        ],
        # Vysoké rozlišení obrázku: u drobného rukopisu dělá velký rozdíl.
        config=types.GenerateContentConfig(media_resolution=types.MediaResolution.MEDIA_RESOLUTION_HIGH),
    )


def transcribe_with_gemini(client: genai.Client, image_path: Path, language: str, context: str) -> tuple:
    prompt = load_prompt("prepis.md", jazyk=language, kontext=context or "neuveden")
    model = gemini_model()
    try:
        response = _generate(client, model, image_path, prompt)
    except errors.ClientError as error:
        if error.code == 429:
            raise QuotaExhausted(_quota_message(error)) from error
        raise
    if not response.text:
        raise RuntimeError("Gemini vrátil prázdnou odpověď (možná zablokovaný obsah nebo nečitelná fotka).")
    meta = response.usage_metadata
    # Google účtuje „přemýšlení“ jako výstup, ale vykazuje ho zvlášť – sečteme obojí.
    usage = naklady.Usage(model, meta.prompt_token_count or 0,
                          (meta.candidates_token_count or 0) + (meta.thoughts_token_count or 0))
    return response.text.strip(), usage


def resize_to_jpeg(image_path: Path, max_edge: int = CLAUDE_MAX_EDGE_PX) -> bytes:
    """Otočí fotku podle EXIF, zmenší ji a vrátí bajty JPEGu (pro Clauda i náhled HEIC v prohlížeči)."""
    with Image.open(image_path) as image:
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((max_edge, max_edge))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


def image_for_claude(image_path: Path) -> str:
    """Zmenší fotku a vrátí ji jako base64 JPEG."""
    return base64.standard_b64encode(resize_to_jpeg(image_path)).decode("ascii")


def review_with_claude(client: anthropic.Anthropic, image_path: Path, transcription: str,
                       language: str, context: str) -> tuple:
    # parse() pošle tvar odpovědi API a výsledek rovnou zkontroluje proti struktura.PageAnalysis.
    response = client.beta.messages.parse(
        model=claude_model(),
        max_tokens=16000,
        output_config={"effort": "high"},
        output_format=struktura.PageAnalysis,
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
    # Useknutý JSON se nedá přečíst, proto je to chyba strany, ne varování jako dřív u textu.
    if response.stop_reason == "max_tokens":
        raise RuntimeError("Claudova odpověď byla useknutá (došel limit délky).")
    if response.parsed_output is None:
        raise RuntimeError("Claude nevrátil strukturovanou odpověď.")
    # response.model, ne nastavený model: při odmítnutí mohl odpovědět záložní model s jinou cenou.
    return response.parsed_output, naklady.Usage(response.model, response.usage.input_tokens,
                                                 response.usage.output_tokens)


def extract_entities(client: anthropic.Anthropic, analysis: struktura.PageAnalysis) -> tuple:
    """Z opraveného přepisu vytáhne osoby, místa, data, částky… Bez fotky, takže levně a dá se zopakovat."""
    response = client.messages.parse(
        model=entity_model(),
        max_tokens=8000,
        output_format=struktura.TextEntities,
        system=load_prompt("udaje.md"),
        messages=[{"role": "user", "content": f"<prepis>\n{analysis.corrected_transcription}\n</prepis>\n\n"
                                               f"<preklad>\n{analysis.translation_cs}\n</preklad>"}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude odmítl vytáhnout údaje z textu.")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("Vytažení údajů bylo useknuté (došel limit délky).")
    if response.parsed_output is None:
        raise RuntimeError("Claude nevrátil strukturované údaje.")
    return response.parsed_output, naklady.Usage(response.model, response.usage.input_tokens,
                                                 response.usage.output_tokens)
