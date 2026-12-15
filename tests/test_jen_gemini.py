"""Testy režimu --jen-gemini a úsporného profilu --usporny – bez volání API."""
import json
from types import SimpleNamespace

import pytest
from google.genai import errors

import modely
import naklady
import prepis
from conftest import make_image, sample_analysis, sample_entities
from test_offline import run


def _fake_gemini_client(payload, *, parsed=None, input_tokens=1000, output_tokens=500, thoughts=200):
    calls = []

    def generate_content(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            text=json.dumps(payload, ensure_ascii=False),
            parsed=parsed,
            usage_metadata=SimpleNamespace(
                prompt_token_count=input_tokens,
                candidates_token_count=output_tokens,
                thoughts_token_count=thoughts,
            ),
        )

    client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    return client, calls


def test_review_with_gemini_parses_schema_and_counts_thoughts(tmp_path):
    photo = make_image(tmp_path / "listina.jpg")
    analysis_obj = sample_analysis()
    client, calls = _fake_gemini_client(analysis_obj.model_dump(), parsed=analysis_obj)

    analysis, usage = modely.review_with_gemini(
        client, photo, "SUROVÝ", "španělština", "Sevilla", model="gemini-4-carbon", thinking_level="LOW"
    )
    assert analysis == analysis_obj
    assert usage == naklady.Usage("gemini-4-carbon", 1000, 700)
    assert calls[0]["model"] == "gemini-4-carbon"
    assert calls[0]["config"].response_mime_type == "application/json"
    assert calls[0]["config"].thinking_config.thinking_level.value == "LOW"


def test_extract_entities_with_gemini_parses_json_text_fallback():
    entities_obj = sample_entities()
    client, calls = _fake_gemini_client(entities_obj.model_dump(), parsed=None, input_tokens=800,
                                        output_tokens=300, thoughts=0)

    entities, usage = modely.extract_entities_with_gemini(client, sample_analysis(), model="gemini-3.8-flash")
    assert entities == entities_obj
    assert usage == naklady.Usage("gemini-3.8-flash", 800, 300)
    assert calls[0]["model"] == "gemini-3.8-flash"


def test_review_with_gemini_raises_quota_exhausted_on_429(tmp_path):
    photo = make_image(tmp_path / "listina.jpg")

    def raise_429(**kwargs):
        raise errors.ClientError(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": []}})

    client = SimpleNamespace(models=SimpleNamespace(generate_content=raise_429))
    with pytest.raises(modely.QuotaExhausted):
        modely.review_with_gemini(client, photo, "SUROVÝ", "es", "")


def test_jen_gemini_runs_without_anthropic_key(monkeypatch, fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    monkeypatch.setattr(prepis, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(modely, "review_with_gemini",
                        lambda client, path, trans, lang, ctx, model="": (
                            sample_analysis(), naklady.Usage(model or "gemini-4-carbon", 4000, 2000)))
    monkeypatch.setattr(modely, "extract_entities_with_gemini",
                        lambda client, analysis, model="": (
                            sample_entities(), naklady.Usage(model or "gemini-3.8-flash", 700, 300)))

    assert run(folders, "--jen-gemini") == 0
    assert not any(isinstance(c, tuple) and c[0] == "claude_client" for c in fake_api)
    record = json.loads((output / "listina.json").read_text(encoding="utf-8"))
    assert record["claude_model"] == "gemini-4-carbon"
    assert record["entity_model"] == "gemini-3.8-flash"
    assert [u["model"] for u in record["usage"]] == ["gemini-3.8-flash", "gemini-4-carbon", "gemini-3.8-flash"]


def test_jen_claude_runs_without_gemini_key(monkeypatch, fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    output.mkdir()
    (output / "listina.md").write_text("## Surový přepis (Gemini)\n\nText\n", encoding="utf-8")
    monkeypatch.setattr(prepis, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    assert run(folders, "--jen-claude") == 0
    assert not any(isinstance(c, tuple) and c[0] == "gemini_client" for c in fake_api)


def test_usporny_uses_hydrogen_low_and_sonnet(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    assert run(folders, "--usporny") == 0
    record = json.loads((output / "listina.json").read_text(encoding="utf-8"))
    assert [u["model"] for u in record["usage"]] == ["gemini-4-hydrogen", "claude-sonnet-5-5", "claude-haiku-5-5"]


def test_jen_gemini_and_usporny_uses_hydrogen_low_and_flash_entities(monkeypatch, fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    seen_thinking = []
    monkeypatch.setattr(modely, "review_with_gemini",
                        lambda client, path, trans, lang, ctx, model="", thinking_level="": (
                            seen_thinking.append(("review", thinking_level)),
                            sample_analysis(), naklady.Usage(model or "gemini-4-carbon", 4000, 2000))[1:])
    monkeypatch.setattr(modely, "extract_entities_with_gemini",
                        lambda client, analysis, model="", thinking_level="LOW": (
                            seen_thinking.append(("entities", thinking_level)),
                            sample_entities(), naklady.Usage(model or "gemini-3.8-flash", 700, 300))[1:])

    assert run(folders, "--jen-gemini", "--usporny") == 0
    record = json.loads((output / "listina.json").read_text(encoding="utf-8"))
    assert [u["model"] for u in record["usage"]] == ["gemini-4-hydrogen", "gemini-4-hydrogen", "gemini-3.8-flash"]
    assert seen_thinking == [("review", "LOW"), ("entities", "LOW")]


def test_jen_claude_and_jen_gemini_are_mutually_exclusive(folders):
    with pytest.raises(SystemExit):
        run(folders, "--jen-claude", "--jen-gemini")
