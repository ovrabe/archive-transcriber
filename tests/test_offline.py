"""Testy bez volání API – zdarma, pár sekund. Spuštění: pytest"""
import base64
import io

import pytest
from PIL import Image

import prepis
from conftest import make_image


@pytest.fixture
def fake_api(monkeypatch):
    """Nahradí obě API falešnými funkcemi a zaznamená, které fotky dostaly."""
    calls = []

    def fake_gemini(client, image_path, language, context):
        calls.append(image_path.name)
        if "vadna" in image_path.name:
            raise RuntimeError("simulovaná chyba API")
        return "SUROVÝ PŘEPIS"

    def fake_claude(client, image_path, transcription, language, context):
        return "## Opravený doslovný přepis\n\n## Regest\n"

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(prepis, "transcribe_with_gemini", fake_gemini)
    monkeypatch.setattr(prepis, "review_with_claude", fake_claude)
    monkeypatch.setattr(prepis.genai, "Client", lambda: None)
    monkeypatch.setattr(prepis.anthropic, "Anthropic", lambda: None)
    return calls


def run(folders, *extra):
    inbox, output = folders
    return prepis.main(["--jazyk", "es", "--inbox", str(inbox), "--vystup", str(output), *extra])


def test_missing_keys_stop_the_run(monkeypatch, folders, capsys):
    monkeypatch.setattr(prepis, "load_dotenv", lambda *args, **kwargs: None)  # nenačítat skutečný .env
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert run(folders) == 1
    assert "Chybí klíče" in capsys.readouterr().out


def test_invalid_language_is_rejected(folders):
    with pytest.raises(SystemExit):
        prepis.main(["--jazyk", "fr", "--inbox", str(folders[0])])


def test_empty_inbox(fake_api, folders, capsys):
    assert run(folders) == 0
    assert "není nic ke zpracování" in capsys.readouterr().out


def test_missing_inbox_folder(fake_api, tmp_path, capsys):
    assert prepis.main(["--jazyk", "es", "--inbox", str(tmp_path / "neni")]) == 1
    assert "neexistuje" in capsys.readouterr().out


def test_unsupported_formats_are_skipped(fake_api, folders, capsys):
    (folders[0] / "foto.heic").touch()
    (folders[0] / "poznamky.txt").touch()
    run(folders)
    assert fake_api == []
    assert capsys.readouterr().out.count("nepodporovaný formát") == 2


def test_missing_single_file(fake_api, folders, capsys):
    run(folders, "--soubor", "neni.jpg")
    assert "neexistuje" in capsys.readouterr().out


def test_image_is_processed_and_kept(fake_api, folders):
    inbox, output = folders
    photo = make_image(inbox / "listina 1.jpg")  # mezera v názvu jako u fotek z mobilu
    assert run(folders) == 0
    result = (output / "listina 1.md").read_text(encoding="utf-8")
    assert "SUROVÝ PŘEPIS" in result and "## Regest" in result
    assert photo.exists(), "fotka musí zůstat v inboxu"


def test_existing_result_is_never_overwritten(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    output.mkdir()
    (output / "listina.md").write_text("PŮVODNÍ VÝSLEDEK", encoding="utf-8")
    run(folders)
    assert (output / "listina.md").read_text(encoding="utf-8") == "PŮVODNÍ VÝSLEDEK"
    assert fake_api == [], "API se nemá volat pro hotovou fotku"


def test_znovu_overwrites_on_request(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    output.mkdir()
    (output / "listina.md").write_text("PŮVODNÍ VÝSLEDEK", encoding="utf-8")
    run(folders, "--znovu")
    assert "SUROVÝ PŘEPIS" in (output / "listina.md").read_text(encoding="utf-8")


def test_one_failure_does_not_stop_the_batch(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "a_vadna.jpg")
    make_image(inbox / "b_dobra.jpg")
    assert run(folders) == 1, "chyba se musí projevit v návratovém kódu"
    assert not (output / "a_vadna.md").exists()
    assert (output / "b_dobra.md").exists()


def test_auto_language_header(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    prepis.main(["--jazyk", "auto", "--inbox", str(inbox), "--vystup", str(output)])
    assert "**Jazyk:** automaticky (viz regest)" in (output / "listina.md").read_text(encoding="utf-8")


def test_large_photo_is_shrunk_for_claude(tmp_path):
    photo = make_image(tmp_path / "velka.jpg", size=(6000, 8000))
    data = base64.b64decode(prepis.image_for_claude(photo))
    width, height = Image.open(io.BytesIO(data)).size
    assert max(width, height) <= prepis.CLAUDE_MAX_EDGE_PX
    assert len(data) < 5 * 1024 * 1024
