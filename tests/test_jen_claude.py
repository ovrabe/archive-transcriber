"""Volba --jen-claude: zopakovat Claudovu část s dříve uloženým přepisem od Gemini – bez API."""
import json

from conftest import make_image
from test_offline import photo_calls, run

OLD_MARKDOWN = """# listina.jpg

- **Modely:** gemini-3.8-flash (přepis), claude-opus-5-5 (kontrola, překlad)

## Surový přepis (Gemini)

N.° 109
Lettres du Cardinal

> **Upozornění k zadání:** tohle psal Claude, ne Gemini.

## Opravený doslovný přepis
"""


def test_old_markdown_is_converted_without_gemini(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    output.mkdir()
    (output / "listina.md").write_text(OLD_MARKDOWN, encoding="utf-8")
    assert run(folders, "--jen-claude") == 0
    assert photo_calls(fake_api) == [], "Gemini se nesmí volat"
    record = json.loads((output / "listina.json").read_text(encoding="utf-8"))
    assert record["gemini_transcription"] == "N.° 109\nLettres du Cardinal"
    assert record["gemini_model"] == "gemini-3.8-flash"
    assert [u["model"] for u in record["usage"]] == ["claude-opus-5-5", "claude-haiku-5-5"]


def test_transcription_is_reused_from_json(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    run(folders)
    first = json.loads((output / "listina.json").read_text(encoding="utf-8"))
    assert run(folders, "--jen-claude", "--znovu") == 0
    second = json.loads((output / "listina.json").read_text(encoding="utf-8"))
    assert photo_calls(fake_api) == ["listina.jpg"], "Gemini jen při prvním běhu"
    assert second["gemini_transcription"] == first["gemini_transcription"]


def test_photo_without_stored_transcription_is_skipped(fake_api, folders, capsys):
    inbox, output = folders
    make_image(inbox / "nova.jpg")
    assert run(folders, "--jen-claude") == 0
    assert not (output / "nova.json").exists()
    assert "nemá uložený přepis" in capsys.readouterr().out
