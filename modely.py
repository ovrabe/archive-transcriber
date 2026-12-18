"""Volání modelů: Gemini přepíše fotku, Claude přepis zkontroluje, rozepíše zkratky a přeloží.

Odděleno od prepis.py, aby stejná volání mohl použít i dávkový režim.
"""
import base64
import hashlib
import io
import os
import re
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
    body = error.details if isinstance(error.details, dict) else {}
    raw = str(body) + " " + str(error)
    if "limit: 0" in raw or "FreeTier" in raw and "limit: 0" in str(error):
        return ("Tento model není na bezplatné úrovni Gemini API dostupný (denní limit 0). "
                "Použijte gemini-3.8-flash / gemini-4-hydrogen, nebo v Google AI Studio zapněte placenou úroveň.")
    message = "Vyčerpaný limit Gemini."
    # Google v odpovědi posílá, za jak dlouho zkusit znovu, např. "56265s".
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


def gemini_review_model() -> str:
    # V režimu --jen-gemini může kontrolu dělat jiný model Gemini než přepis (výchozí je GEMINI_MODEL).
    return os.environ.get("GEMINI_REVIEW_MODEL") or gemini_model()


def gemini_entity_model() -> str:
    return os.environ.get("GEMINI_ENTITY_MODEL", "gemini-3.8-flash")


def claude_model() -> str:
    return os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")


def entity_model() -> str:
    # Vytažení údajů z hotového textu nepotřebuje silný model; Haiku stojí zlomek ceny Opusu.
    return os.environ.get("ENTITY_MODEL", "claude-haiku-5-5")


# Bez explicitního timeoutu může zaseknutý požadavek při přetížení čekat i několik minut.
GEMINI_TIMEOUT_MS = 120_000
# Gemini Developer API přijme inline obrázek do 20 MB; necháváme bezpečnou rezervu.
GEMINI_MAX_INLINE_BYTES = 18 * 1024 * 1024
GEMINI_MAX_EDGE_PX = 4000


def create_clients(need_gemini: bool = True, need_claude: bool = True) -> tuple:
    gemini_client = (genai.Client(http_options=types.HttpOptions(timeout=GEMINI_TIMEOUT_MS, retry_options=GEMINI_RETRY))
                     if need_gemini else None)
    claude_client = anthropic.Anthropic(max_retries=CLAUDE_MAX_RETRIES) if need_claude else None
    return gemini_client, claude_client


def prompt_version(translit_only: bool = False) -> str:
    """Krátký otisk promptů: z uloženého výsledku pak jde zpětně poznat, jakým zadáním vznikl."""
    digest = hashlib.sha256()
    names = ("prepis.md", "kontrola_prepis.md") if translit_only else ("prepis.md", "kontrola_preklad.md", "udaje.md")
    for name in names:
        digest.update((PROMPTS_DIR / name).read_bytes())
    return digest.hexdigest()[:10]


def substitute_prompt(template: str, **values: str) -> str:
    """Jednoprůchodové nahrazení placeholderů {klíč} bez kolize s obsahem hodnot."""
    if not values:
        return template
    pattern = re.compile("|".join(re.escape("{" + key + "}") for key in values))
    mapping = {"{" + key + "}": value for key, value in values.items()}
    return pattern.sub(lambda m: mapping[m.group(0)], template)


def load_prompt(name: str, **values: str) -> str:
    # Záměrně jednoprůchodové nahrazení místo str.format: prompty můžou obsahovat složené závorky.
    text = (PROMPTS_DIR / name).read_text(encoding="utf-8")
    return substitute_prompt(text, **values)


def _image_part(image_path: Path):
    data = image_path.read_bytes()
    mime_type = MIME_TYPES[image_path.suffix.lower()]
    if len(data) > GEMINI_MAX_INLINE_BYTES:
        # Obří skeny nad limit Gemini API zmenšíme s vysokým rozlišením jako JPEG.
        data = resize_to_jpeg(image_path, max_edge=GEMINI_MAX_EDGE_PX)
        mime_type = "image/jpeg"
    return types.Part.from_bytes(data=data, mime_type=mime_type)


def _call_gemini(client: genai.Client, model: str, contents, config: types.GenerateContentConfig) -> tuple:
    try:
        response = client.models.generate_content(model=model, contents=contents, config=config)
    except errors.ClientError as error:
        if error.code == 429:
            raise QuotaExhausted(_quota_message(error)) from error
        raise
    meta = response.usage_metadata
    # Google účtuje „přemýšlení“ jako výstup, ale vykazuje ho zvlášť – sečteme obojí.
    usage = naklady.Usage(model, meta.prompt_token_count or 0,
                          (meta.candidates_token_count or 0) + (meta.thoughts_token_count or 0))
    return response, usage


def _parse_gemini_schema(response, schema):
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, schema):
        return parsed
    if isinstance(parsed, dict):
        return schema.model_validate(parsed)
    if response.text:
        return schema.model_validate_json(response.text)
    raise RuntimeError("Gemini nevrátil strukturovanou odpověď.")


def _thinking_config(thinking_level: str):
    return types.ThinkingConfig(thinking_level=thinking_level.upper()) if thinking_level else None


def transcribe_with_gemini(client: genai.Client, image_path: Path, language: str, context: str,
                           model: str = "", thinking_level: str = "") -> tuple:
    prompt = load_prompt("prepis.md", jazyk=language, kontext=context or "neuveden")
    model = model or gemini_model()
    # Vysoké rozlišení obrázku: u drobného rukopisu dělá velký rozdíl.
    config = types.GenerateContentConfig(
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_HIGH,
        thinking_config=_thinking_config(thinking_level),
    )
    response, usage = _call_gemini(client, model, [_image_part(image_path), prompt], config)
    if not response.text:
        raise RuntimeError("Gemini vrátil prázdnou odpověď (možná zablokovaný obsah nebo nečitelná fotka).")
    return response.text.strip(), usage


def review_spec(translit_only: bool) -> tuple[str, type]:
    """Vrátí (název promptu, Pydantic schéma) pro 2. krok podle režimu."""
    if translit_only:
        return "kontrola_prepis.md", struktura.TransliterationAnalysis
    return "kontrola_preklad.md", struktura.PageAnalysis


def review_with_gemini(client: genai.Client, image_path: Path, transcription: str,
                       language: str, context: str, model: str = "", thinking_level: str = "",
                       translit_only: bool = False) -> tuple:
    """Kontrola přepisu, rozpis zkratek a případný překlad přes Gemini se strukturovaným výstupem."""
    model = model or gemini_review_model()
    prompt_name, schema = review_spec(translit_only)
    user_text = (f"Jazyk a písmo: {language}\nKontext: {context or 'neuveden'}\n\n"
                 f"Strojový přepis:\n<prepis>\n{transcription}\n</prepis>")
    config = types.GenerateContentConfig(
        system_instruction=load_prompt(prompt_name),
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_HIGH,
        response_mime_type="application/json",
        response_schema=schema,
        thinking_config=_thinking_config(thinking_level),
    )
    response, usage = _call_gemini(client, model, [_image_part(image_path), user_text], config)
    parsed = _parse_gemini_schema(response, schema)
    analysis = parsed.to_page_analysis() if isinstance(parsed, struktura.TransliterationAnalysis) else parsed
    return analysis, usage


def extract_entities_with_gemini(client: genai.Client, analysis: struktura.PageAnalysis,
                                 model: str = "", thinking_level: str = "LOW") -> tuple:
    """Vytažení osob, míst, dat a částek z hotového přepisu přes Gemini (bez fotky)."""
    model = model or gemini_entity_model()
    user_text = (f"<prepis>\n{analysis.corrected_transcription}\n</prepis>\n\n"
                 f"<preklad>\n{analysis.translation_cs}\n</preklad>")
    config = types.GenerateContentConfig(
        system_instruction=load_prompt("udaje.md"),
        response_mime_type="application/json",
        response_schema=struktura.TextEntities,
        thinking_config=_thinking_config(thinking_level),
    )
    response, usage = _call_gemini(client, model, user_text, config)
    return _parse_gemini_schema(response, struktura.TextEntities), usage


def resize_to_jpeg(image_path: Path, max_edge: int = CLAUDE_MAX_EDGE_PX, quality: int = 90) -> bytes:
    """Otočí fotku podle EXIF, zmenší ji a vrátí bajty JPEGu (pro Clauda i webové náhledy)."""
    with Image.open(image_path) as image:
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((max_edge, max_edge))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def image_for_claude(image_path: Path) -> str:
    """Zmenší fotku a vrátí ji jako base64 JPEG."""
    return base64.standard_b64encode(resize_to_jpeg(image_path)).decode("ascii")


def review_with_claude(client: anthropic.Anthropic, image_path: Path, transcription: str,
                       language: str, context: str, model: str = "",
                       translit_only: bool = False) -> tuple:
    prompt_name, schema = review_spec(translit_only)
    # parse() pošle tvar odpovědi API a výsledek rovnou zkontroluje proti zvolenému schématu.
    response = client.beta.messages.parse(
        model=model or claude_model(),
        max_tokens=16000,
        output_config={"effort": "high"},
        output_format=schema,
        # Když Claude požadavek odmítne, API ho samo zopakuje na záložním modelu.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=load_prompt(prompt_name),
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
    parsed = response.parsed_output
    analysis = parsed.to_page_analysis() if isinstance(parsed, struktura.TransliterationAnalysis) else parsed
    # response.model, ne nastavený model: při odmítnutí mohl odpovědět záložní model s jinou cenou.
    return analysis, naklady.Usage(response.model, response.usage.input_tokens,
                                   response.usage.output_tokens)


def extract_entities(client: anthropic.Anthropic, analysis: struktura.PageAnalysis,
                     model: str = "") -> tuple:
    """Z opraveného přepisu vytáhne osoby, místa, data, částky… Bez fotky, takže levně a dá se zopakovat."""
    response = client.messages.parse(
        model=model or entity_model(),
        max_tokens=16000,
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
