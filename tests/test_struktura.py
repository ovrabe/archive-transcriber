"""Testy struktury odpovědi a jejího převodu do Markdownu – bez API."""
from types import SimpleNamespace

import anthropic
import pytest

import export_md
import modely
import prepis
import struktura
from conftest import make_image, sample_analysis, sample_entities


def record_for(analysis, entities=None):
    usages = [modely.naklady.Usage("gemini-3.8-flash", 1000, 2000), modely.naklady.Usage("neznamy-model", 1, 1)]
    return prepis.build_record(prepis.Path("listina.jpg"), "es", "", "SUROVÝ", analysis,
                               entities or sample_entities(), usages)


@pytest.mark.parametrize("model_cls", [struktura.PageAnalysis, struktura.TextEntities])
def test_schema_is_accepted_form_for_api(model_cls):
    schema = anthropic.transform_schema(model_cls)

    def objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                yield node
            for value in node.values():
                yield from objects(value)
        elif isinstance(node, list):
            for value in node:
                yield from objects(value)

    assert all(obj.get("additionalProperties") is False for obj in objects(schema))


def test_markdown_handles_empty_and_missing_values():
    analysis = sample_analysis(disputed_readings=[])
    entities = sample_entities(document_date={"as_written": "", "normalized": "", "meaning": "", "quote": "",
                                              "uncertain": False}, persons=[], amounts=[], topics=[])
    text = export_md.render(record_for(analysis, entities))
    assert "**Datum:** neuvedeno" in text
    assert "**Místo vydání:** neuvedeno" in text
    assert "## Osoby\n\nžádné" in text
    assert "neznamy-model: cena neznámá" in text


def test_markdown_marks_uncertain_and_keeps_tables_intact():
    text = export_md.render(record_for(sample_analysis()))
    assert "1615-02-25) [?]" in text, "nejisté datum musí být označené"
    disputed = [line for line in text.splitlines() if line.startswith("| 2 |")][0]
    assert disputed.count("|") == 5, "znak | v textu nesmí rozbít tabulku"
    assert "folio 31" in text


def fake_claude_client(stop_reason="end_turn", parsed=None):
    """Falešný klient pro obě volání (beta.messages.parse i messages.parse); pamatuje si parametry."""
    response = SimpleNamespace(stop_reason=stop_reason, parsed_output=parsed, model="claude-opus-5-5",
                               usage=SimpleNamespace(input_tokens=10, output_tokens=20))
    sent = []
    messages = SimpleNamespace(parse=lambda **kwargs: sent.append(kwargs) or response)
    return SimpleNamespace(beta=SimpleNamespace(messages=messages), messages=messages, sent=sent)


@pytest.mark.parametrize("stop_reason, parsed, message", [
    ("max_tokens", None, "useknutá"),
    ("refusal", None, "odmítl"),
    ("end_turn", None, "strukturovanou"),
])
def test_bad_claude_responses_raise(tmp_path, stop_reason, parsed, message):
    photo = make_image(tmp_path / "listina.jpg")
    with pytest.raises(RuntimeError, match=message):
        modely.review_with_claude(fake_claude_client(stop_reason, parsed), photo, "přepis", "es", "")


@pytest.mark.parametrize("stop_reason, message", [
    ("max_tokens", "useknuté"), ("refusal", "odmítl"), ("end_turn", "strukturované"),
])
def test_bad_entity_responses_raise(stop_reason, message):
    with pytest.raises(RuntimeError, match=message):
        modely.extract_entities(fake_claude_client(stop_reason), sample_analysis())


def test_entities_use_cheap_model_and_text_only():
    client = fake_claude_client(parsed=sample_entities())
    entities, _ = modely.extract_entities(client, sample_analysis())
    request = client.sent[0]
    assert request["model"] == modely.entity_model() == "claude-haiku-5-5"
    assert isinstance(request["messages"][0]["content"], str), "textové volání nesmí posílat fotku"
    assert "Vtrecq" in request["messages"][0]["content"]
    assert entities.persons[0].role == "pisatel"


def test_good_claude_response_is_returned(tmp_path):
    photo = make_image(tmp_path / "listina.jpg")
    analysis, usage = modely.review_with_claude(fake_claude_client(parsed=sample_analysis()), photo, "p", "es", "")
    assert analysis.visible_archival_data.folio == "31"
    assert usage.output_tokens == 20


def test_prompt_version_follows_prompt_changes(monkeypatch, tmp_path):
    for name in ("prepis.md", "kontrola_preklad.md", "udaje.md"):
        (tmp_path / name).write_text("verze 1", encoding="utf-8")
    monkeypatch.setattr(modely, "PROMPTS_DIR", tmp_path)
    first = modely.prompt_version()
    (tmp_path / "kontrola_preklad.md").write_text("verze 2", encoding="utf-8")
    assert modely.prompt_version() != first
