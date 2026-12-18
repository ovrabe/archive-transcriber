"""Prohlížeč hotovo/prohlizec.html – generování stránky, bez API.

Chování v prohlížeči (hledání bez diakritiky, otáčení fotky, skok z citace do přepisu)
se ručně ověřilo v prohlížeči; tady se hlídá, že stránka vznikne správně a nic ji nerozbije.
"""
import json
import threading
import urllib.error
import urllib.request

import pytest

import prohlizec
from conftest import make_image, sample_analysis, sample_entities
from test_offline import run


def write_record(folder, image, **analysis_changes):
    record = {"image": image, "processed": "2026-12-12", "gemini_model": "g", "claude_model": "c",
              "entity_model": "h", "prompt_version": "abc", "language_hint": "auto", "context": "",
              "gemini_transcription": "SUROVÝ", "usage": [],
              "analysis": sample_analysis(**analysis_changes).model_dump(), "entities": sample_entities().model_dump()}
    (folder / f"{image.rsplit('.', 1)[0]}.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


def embedded_records(page: str) -> list:
    data = page.split('<script id="data" type="application/json">', 1)[1].split("</script>", 1)[0]
    return json.loads(data)


def test_empty_output_folder_gives_empty_page(folders):
    inbox, output = folders
    output.mkdir()
    assert prohlizec.main(["--inbox", str(inbox), "--vystup", str(output)]) == 0
    assert embedded_records((output / "prohlizec.html").read_text(encoding="utf-8")) == []


def test_missing_output_folder(folders, capsys):
    inbox, output = folders
    assert prohlizec.main(["--inbox", str(inbox), "--vystup", str(output)]) == 1
    assert "nejdřív spusť prepis.py" in capsys.readouterr().out


def test_photo_links_and_missing_photo(folders, capsys):
    inbox, output = folders
    output.mkdir()
    make_image(inbox / "Kopie souboru 1.jpg")
    write_record(output, "Kopie souboru 1.jpg")
    write_record(output, "chybi.jpg")
    prohlizec.main(["--inbox", str(inbox), "--vystup", str(output)])
    records = {r["image"]: r for r in embedded_records((output / "prohlizec.html").read_text(encoding="utf-8"))}
    assert records["Kopie souboru 1.jpg"]["photo_url"] == "../inbox/Kopie%20souboru%201.jpg"
    assert records["chybi.jpg"]["photo_url"] == ""
    assert "u 1 chybí fotka" in capsys.readouterr().out


def test_heic_gets_jpeg_preview_for_browser(folders):
    inbox, output = folders
    output.mkdir()
    make_image(inbox / "iphone foto.heic")
    write_record(output, "iphone foto.heic")
    assert prohlizec.main(["--inbox", str(inbox), "--vystup", str(output)]) == 0
    records = embedded_records((output / "prohlizec.html").read_text(encoding="utf-8"))
    assert records[0]["photo_url"] == "_nahledy/iphone%20foto.heic.jpg"
    preview = output / "_nahledy" / "iphone foto.heic.jpg"
    assert preview.exists()


def test_text_cannot_break_the_page(folders):
    inbox, output = folders
    output.mkdir()
    nasty = 'konec </script><script>alert("x")</script> <!-- a "uvozovky" & <b>'
    write_record(output, "zla.jpg", corrected_transcription=nasty)
    prohlizec.main(["--inbox", str(inbox), "--vystup", str(output)])
    page = (output / "prohlizec.html").read_text(encoding="utf-8")
    assert embedded_records(page)[0]["analysis"]["corrected_transcription"] == nasty
    assert page.count("</script>") == 2, "data nesmí ukončit blok skriptu"


def test_other_json_files_are_skipped(folders, capsys):
    inbox, output = folders
    output.mkdir()
    (output / "cizi.json").write_text('{"neco": 1}', encoding="utf-8")
    (output / "rozbity.json").write_text("{nedokončený", encoding="utf-8")
    write_record(output, "dobra.jpg")
    prohlizec.main(["--inbox", str(inbox), "--vystup", str(output)])
    assert [r["image"] for r in embedded_records((output / "prohlizec.html").read_text(encoding="utf-8"))] == ["dobra.jpg"]
    assert capsys.readouterr().out.count("není záznam strany") == 2


def test_viewer_includes_rotation_memory_and_shortcuts(folders):
    inbox, output = folders
    output.mkdir()
    write_record(output, "dobra.jpg")
    prohlizec.main(["--inbox", str(inbox), "--vystup", str(output)])
    page = (output / "prohlizec.html").read_text(encoding="utf-8")
    assert "archivni-prepis:rot:" in page
    assert "archivni-prepis:tab" in page
    assert "ArrowRight" in page
    assert "line-row" in page
    assert "tab-badge" in page
    assert "copy-btn" in page
    assert "btn-export-docx" in page
    assert page.count("</script>") == 2


def test_path_traversal_in_record_is_rejected(folders):
    inbox, output = folders
    output.mkdir()
    make_image(inbox.parent / "tajny.jpg")
    record = {"image": "../tajny.jpg", "processed": "2026-12-15", "gemini_model": "g", "claude_model": "c",
              "entity_model": "h", "prompt_version": "abc", "language_hint": "auto", "context": "",
              "gemini_transcription": "SUROVÝ", "usage": [],
              "analysis": sample_analysis().model_dump(), "entities": sample_entities().model_dump()}
    (output / "tajny.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    prohlizec.main(["--inbox", str(inbox), "--vystup", str(output)])
    records = embedded_records((output / "prohlizec.html").read_text(encoding="utf-8"))
    assert len(records) == 1
    assert records[0]["photo_url"] == ""


def test_symlinked_output_folder_keeps_relative_photo_url(folders, tmp_path):
    inbox, output = folders
    output.mkdir()
    make_image(inbox / "listina.jpg")
    write_record(output, "listina.jpg")
    symlink_output = tmp_path / "odkaz_vystup"
    symlink_output.symlink_to(output)
    assert prohlizec.main(["--inbox", str(inbox), "--vystup", str(symlink_output)]) == 0
    records = embedded_records((output / "prohlizec.html").read_text(encoding="utf-8"))
    assert records[0]["photo_url"] == "../inbox/listina.jpg"


def test_web_root_and_cli_web_flag(folders, monkeypatch):
    inbox, output = folders
    output.mkdir()
    write_record(output, "listina.jpg")
    root, page_rel = prohlizec._web_root_and_rel(output, inbox)
    assert root == output.parent.resolve()
    assert page_rel == "vystup/prohlizec.html"

    called = {}
    monkeypatch.setattr(
        prohlizec,
        "serve_viewer",
        lambda out, inb, port, open_browser, host="127.0.0.1": called.update(
            {"out": out, "inb": inb, "port": port, "open": open_browser, "host": host}
        ),
    )
    assert prohlizec.main(["--inbox", str(inbox), "--vystup", str(output), "--web", "--host", "0.0.0.0", "--port", "9001", "--neotvirej"]) == 0
    assert called == {"out": output, "inb": inbox, "port": 9001, "open": False, "host": "0.0.0.0"}


def test_web_server_blocks_secret_files_and_exports_docx(folders, tmp_path):
    inbox, output = folders
    output.mkdir()
    make_image(inbox / "listina.jpg")
    write_record(output, "listina.jpg")
    prohlizec.write_viewer(output, inbox)
    secret = tmp_path / ".env"
    secret.write_text("GEMINI_API_KEY=tajny_klic\n", encoding="utf-8")

    server, url = prohlizec.create_web_server(output, inbox, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = url.rsplit("/", 2)[0]
    try:
        try:
            urllib.request.urlopen(f"{base_url}/.env")
            raise AssertionError("Přístup k .env mimo inbox/ a hotovo/ musí selhat.")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403

        try:
            urllib.request.urlopen(f"{base_url}/vystup/")
            raise AssertionError("Výpis adresáře musí být zakázán.")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403

        with urllib.request.urlopen(f"{base_url}/inbox/listina.jpg") as resp:
            assert resp.status == 200

        with urllib.request.urlopen(f"{base_url}/api/export.docx") as resp:
            assert resp.status == 200
            assert "wordprocessingml" in resp.headers.get("Content-Type", "")
            assert resp.read().startswith(b"PK\x03\x04")

        with urllib.request.urlopen(f"{base_url}/api/export.docx?image=listina.jpg") as resp:
            assert resp.status == 200
            assert resp.read().startswith(b"PK\x03\x04")

        try:
            urllib.request.urlopen(f"{base_url}/api/export.docx?image=neexistuje.jpg")
            raise AssertionError("Neexistující záznam má vrátit 404.")
        except urllib.error.HTTPError as exc:
            assert exc.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_prepis_updates_prohlizec_html(fake_api, folders):
    inbox, output = folders
    make_image(inbox / "listina.jpg")
    assert run(folders) == 0
    page = (output / "prohlizec.html").read_text(encoding="utf-8")
    assert [r["image"] for r in embedded_records(page)] == ["listina.jpg"]


def test_web_server_handles_bad_params_missing_db_and_oversized_body(folders):
    inbox, output = folders
    output.mkdir(parents=True, exist_ok=True)
    (output / "listina.json").write_text(
        json.dumps(
            {
                "image": "listina.jpg",
                "processed": "2026-12-15",
                "analysis": sample_analysis().model_dump(),
                "entities": sample_entities().model_dump(),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    server, url = prohlizec.create_web_server(output, inbox, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = url.rsplit("/", 2)[0]
    try:
        # Neplatný číselný parametr v query -> 400
        with pytest.raises(urllib.error.HTTPError) as exc_bad_param:
            urllib.request.urlopen(f"{base_url}/api/search?year_from=abc")
        assert exc_bad_param.value.code == 400

        # Příliš velké tělo POST požadavku -> 400
        big_req = urllib.request.Request(
            f"{base_url}/api/alias",
            data=b"x" * (prohlizec.MAX_API_BODY_BYTES + 10),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_big:
            urllib.request.urlopen(big_req)
        assert exc_big.value.code == 400

        # Chybějící / nedostupná korpus.db -> 503 místo pádu handleru
        (output / "korpus.db").unlink()
        with pytest.raises(urllib.error.HTTPError) as exc_db:
            urllib.request.urlopen(f"{base_url}/api/search?q=test")
        assert exc_db.value.code == 503
    finally:
        server.shutdown()
        server.server_close()
