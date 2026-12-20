"""Testy bez volání API – zdarma, pár sekund. Spuštění: pytest"""
import base64
import io
import json

import pytest
from PIL import Image

import export_md
import naklady
import modely
import prepis
from conftest import make_image, sample_analysis, sample_entities


def photo_calls(calls):
    return [call for call in calls if isinstance(call, str)]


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
    (folders[0] / "dokument.pdf").touch()
    (folders[0] / "poznamky.txt").touch()
    run(folders)
    assert photo_calls(fake_api) == []
    assert capsys.readouterr().out.count("nepodporovaný formát") == 2


def test_heic_and_heif_are_supported(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "iphone.heic")
    make_image(inbox / "dalsi.heif")
    assert run(folders) == 0
    assert photo_calls(fake_api) == ["dalsi.heif", "iphone.heic"]
    assert (output / "iphone.json").exists()
    assert (output / "dalsi.md").exists()


def test_duplicate_stem_is_skipped_without_overwriting(fake_api, folders, capsys):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    make_image(inbox / "listina.png")
    assert run(folders) == 0
    assert photo_calls(fake_api) == ["listina.jpg"]
    assert "kolize názvu" in capsys.readouterr().out


def test_export_md_cli_regenerates_markdown(tmp_path):
    output = tmp_path / "hotovo"
    output.mkdir()
    record = {
        "image": "listina.jpg", "processed": "2026-12-15", "gemini_model": "g",
        "claude_model": "c", "entity_model": "h", "prompt_version": "abc",
        "language_hint": "es", "context": "", "gemini_transcription": "SUROVÝ",
        "usage": [], "analysis": sample_analysis().model_dump(), "entities": sample_entities().model_dump(),
    }
    (output / "listina.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    assert export_md.main(["--vystup", str(output)]) == 0
    assert "## Regest" in (output / "listina.md").read_text(encoding="utf-8")


def test_missing_single_file(fake_api, folders, capsys):
    run(folders, "--soubor", "neni.jpg")
    assert "neexistuje" in capsys.readouterr().out


def test_image_is_processed_and_kept(fake_api, folders):
    inbox, output = folders
    photo = make_image(inbox / "listina 1.jpg")  # mezera v názvu jako u fotek z mobilu
    assert run(folders) == 0
    result = (output / "listina 1.md").read_text(encoding="utf-8")
    assert "SUROVÝ PŘEPIS" in result and "## Regest" in result and "Zeelandre" in result
    record = json.loads((output / "listina 1.json").read_text(encoding="utf-8"))
    assert record["entities"]["persons"][0]["role"] == "pisatel"
    assert record["analysis"]["photo_quality"]["issues"] == ["uříznutý text"]
    assert [u["model"] for u in record["usage"]] == ["gemini-3.8-flash", "claude-opus-5-5", "claude-haiku-5-5"]
    assert record["gemini_transcription"] == "SUROVÝ PŘEPIS"
    assert len(record["prompt_version"]) == 10
    assert photo.exists(), "fotka musí zůstat v inboxu"


def test_existing_result_is_never_overwritten(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    output.mkdir()
    (output / "listina.json").write_text("PŮVODNÍ ZÁZNAM", encoding="utf-8")
    (output / "listina.md").write_text("PŮVODNÍ VÝSLEDEK", encoding="utf-8")
    run(folders)
    assert (output / "listina.json").read_text(encoding="utf-8") == "PŮVODNÍ ZÁZNAM"
    assert (output / "listina.md").read_text(encoding="utf-8") == "PŮVODNÍ VÝSLEDEK"
    assert photo_calls(fake_api) == [], "API se nemá volat pro hotovou fotku"


def test_old_format_result_is_redone(fake_api, folders):
    """Výsledek z doby před JSONem (jen .md) se zpracuje znovu v novém formátu."""
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    output.mkdir()
    (output / "listina.md").write_text("STARÝ FORMÁT", encoding="utf-8")
    run(folders)
    assert photo_calls(fake_api) == ["listina.jpg"]
    assert (output / "listina.json").exists()
    assert "## Osoby" in (output / "listina.md").read_text(encoding="utf-8")


def test_znovu_overwrites_on_request(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    output.mkdir()
    (output / "listina.json").write_text("PŮVODNÍ ZÁZNAM", encoding="utf-8")
    (output / "listina.md").write_text("PŮVODNÍ VÝSLEDEK", encoding="utf-8")
    run(folders, "--znovu")
    assert "SUROVÝ PŘEPIS" in (output / "listina.md").read_text(encoding="utf-8")


def test_one_failure_does_not_stop_the_batch(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "a_vadna.jpg")
    make_image(inbox / "b_dobra.jpg")
    assert run(folders) == 1, "chyba se musí projevit v návratovém kódu"
    assert not (output / "a_vadna.md").exists()
    assert not (output / "a_vadna.json").exists(), "po chybě nesmí zůstat napůl hotový záznam"
    assert (output / "b_dobra.md").exists()


def test_resume_recovers_missing_derived_outputs_without_api_or_duplicate_costs(monkeypatch, fake_api, folders):
    import csv

    inbox, output = folders
    make_image(inbox / "listina.jpg")

    orig_render = export_md.render
    fail_once = {"boom": True}

    def flaky_render(record):
        if fail_once["boom"]:
            fail_once["boom"] = False
            raise OSError("simulovaný pád po uložení JSON")
        return orig_render(record)

    monkeypatch.setattr(export_md, "render", flaky_render)

    # 1. běh selže při zápisu .md, ale JSON záznam z placeného API už je bezpečně uložený
    assert run(folders) == 1
    assert photo_calls(fake_api) == ["listina.jpg"]
    assert (output / "listina.json").exists()
    assert not (output / "listina.md").exists()
    assert not (output / "naklady.csv").exists()

    # 2. běh doplní .md, naklady.csv, index.csv i prohlizec.html z JSONu bez volání API
    assert run(folders) == 0
    assert photo_calls(fake_api) == ["listina.jpg"], "při obnově odvozených výstupů se nesmí volat API"
    assert (output / "listina.md").exists()
    assert (output / "index.csv").exists()
    assert (output / "prohlizec.html").exists()
    with (output / "naklady.csv").open(encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert len(rows) == 1 + 3  # hlavička + 3 modely

    # Smazání samotného .md a opětovné spuštění doplní .md bez zdvojení řádků v naklady.csv
    (output / "listina.md").unlink()
    assert run(folders) == 0
    assert photo_calls(fake_api) == ["listina.jpg"]
    assert (output / "listina.md").exists()
    with (output / "naklady.csv").open(encoding="utf-8") as fh:
        rows_after = list(csv.reader(fh))
    assert rows_after == rows


def test_auto_language_is_recorded(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    prepis.main(["--jazyk", "auto", "--inbox", str(inbox), "--vystup", str(output)])
    record = json.loads((output / "listina.json").read_text(encoding="utf-8"))
    assert record["language_hint"] == "auto"
    assert "**Jazyk a písmo:** španělština, humanistická kurzíva" in (output / "listina.md").read_text(encoding="utf-8")


def test_large_photo_is_shrunk_for_claude(tmp_path):
    photo = make_image(tmp_path / "velka.jpg", size=(6000, 8000))
    data = base64.b64decode(modely.image_for_claude(photo))
    width, height = Image.open(io.BytesIO(data)).size
    assert max(width, height) <= modely.CLAUDE_MAX_EDGE_PX
    assert len(data) < 5 * 1024 * 1024


def test_oversized_photo_is_shrunk_for_gemini(monkeypatch, tmp_path):
    photo = make_image(tmp_path / "obri.png", size=(800, 600))
    monkeypatch.setattr(modely, "GEMINI_MAX_INLINE_BYTES", 100)
    monkeypatch.setattr(modely, "GEMINI_MAX_EDGE_PX", 200)
    part = modely._image_part(photo)
    assert part.inline_data.mime_type == "image/jpeg"
    assert max(Image.open(io.BytesIO(part.inline_data.data)).size) <= 200


@pytest.mark.parametrize("filename", ["iphone.heic", "iphone.jpg"])
def test_heic_and_exif_orientation_converted_to_jpeg(tmp_path, filename):
    photo = tmp_path / filename
    img = Image.new("RGB", (400, 200), (238, 228, 205))
    exif = Image.Exif()
    exif[0x0112] = 6  # orientace 90° po směru hodinových ručiček
    img.save(photo, exif=exif.tobytes(), quality=90)
    data = base64.b64decode(modely.image_for_claude(photo))
    converted = Image.open(io.BytesIO(data))
    assert converted.format == "JPEG"
    assert converted.size == (200, 400)


def test_clients_retry_temporary_errors(fake_api, folders):
    make_image(folders[0] / "listina.jpg")
    run(folders)
    settings = dict(call for call in fake_api if isinstance(call, tuple))
    retry = settings["gemini_client"]["http_options"].retry_options
    assert retry.attempts >= 3
    assert 503 in retry.http_status_codes, "přetížení Gemini (503) se musí opakovat"
    assert 429 not in retry.http_status_codes, "vyčerpaný limit (429) nemá smysl opakovat"
    assert settings["claude_client"]["max_retries"] >= 3


def test_gemini_really_retries_on_503():
    """Lokální falešný server odpoví dvakrát 503 a napotřetí uspěje – nic se neposílá ven."""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from google.genai import types

    attempts = []

    class OverloadedThenOk(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            attempts.append(1)
            if len(attempts) <= 2:
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b'{"error": {"code": 503, "status": "UNAVAILABLE"}}')
                return
            body = json.dumps({"candidates": [{"content": {"role": "model", "parts": [{"text": "OK"}]}}]})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), OverloadedThenOk)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # Stejné nastavení jako ve skriptu, jen s kratším čekáním, ať test netrvá dlouho.
        fast_retry = modely.GEMINI_RETRY.model_copy(update={"initial_delay": 0.05, "max_delay": 0.2})
        client = modely.genai.Client(api_key="test", http_options=types.HttpOptions(
            base_url=f"http://127.0.0.1:{server.server_port}", retry_options=fast_retry))
        response = client.models.generate_content(model="test-model", contents="test")
    finally:
        server.shutdown()
    assert response.text == "OK"
    assert len(attempts) == 3
