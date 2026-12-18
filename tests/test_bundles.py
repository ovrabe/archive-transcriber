"""Offline testy pro vícestránkové listiny (svazky): seskupování, korpus.db, RAG, Word export, API a GCS sync."""
import io
import json
import sqlite3
import threading
import urllib.error
import urllib.request
from pathlib import Path

from docx import Document

import export_docx
import gcs_store
import korpus
import nasad_data
import prohlizec
import rag
import rejstrik
from conftest import make_image, sample_analysis, sample_entities


def _write_page(
    folder: Path,
    image: str,
    *,
    continuity: str = "celá listina",
    language: str = "španělština",
    document_type: str = "úřední dopis",
    call_number: str = "",
    folio: str = "",
    summary_cs: str = "Stručný regest strany.",
    corrected: str = "První řádek\nDruhý řádek",
    expanded: str = "První řádek\nDruhý řádek",
    translation_cs: str = "Překlad strany.",
    doc_date: dict | None = None,
    place_of_issue: dict | None = None,
    persons: list | None = None,
    places: list | None = None,
    disputed: list | None = None,
    amounts: list | None = None,
):
    analysis = sample_analysis(
        language=language,
        document_type=document_type,
        summary_cs=summary_cs,
        corrected_transcription=corrected,
        expanded_transcription=expanded,
        translation_cs=translation_cs,
    ).model_dump()
    analysis["continuity"] = continuity
    analysis["visible_archival_data"]["call_number"] = call_number
    analysis["visible_archival_data"]["folio"] = folio
    if disputed is not None:
        analysis["disputed_readings"] = disputed

    entities = sample_entities().model_dump()
    if doc_date is not None:
        entities["document_date"] = doc_date
    if place_of_issue is not None:
        entities["place_of_issue"] = place_of_issue
    if persons is not None:
        entities["persons"] = persons
    if places is not None:
        entities["places"] = places
    if amounts is not None:
        entities["amounts"] = amounts

    record = {
        "image": image,
        "processed": "2026-12-17",
        "gemini_model": "g",
        "claude_model": "c",
        "entity_model": "h",
        "prompt_version": "v1",
        "language_hint": "auto",
        "context": "",
        "gemini_transcription": "SUROVÝ",
        "usage": [],
        "analysis": analysis,
        "entities": entities,
    }
    stem = Path(image).stem
    (folder / f"{stem}.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


def _http_json(url: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def test_auto_bundle_resolution_natural_order_and_splits(tmp_path):
    output = tmp_path / "hotovo"
    output.mkdir()

    # Přirozené řazení: str_2 < str_10; začátek -> pokračování -> konec
    _write_page(output, "dopis_str_1.jpg", continuity="začátek", language="španělština", call_number="K-1")
    _write_page(output, "dopis_str_10.jpg", continuity="konec", language="španělština", call_number="K-1")
    _write_page(output, "dopis_str_2.jpg", continuity="pokračování", language="španělština", call_number="K-1")

    # Po "konec" se svazek uzavře; odlišný jazyk nebo signatura nesmí splynout.
    _write_page(output, "list_a.jpg", continuity="začátek", language="španělština", call_number="K-2")
    _write_page(output, "list_b.jpg", continuity="konec", language="němčina", call_number="K-2")
    _write_page(output, "list_c.jpg", continuity="začátek", language="němčina", call_number="K-3")
    _write_page(output, "list_d.jpg", continuity="konec", language="němčina", call_number="K-4")
    _write_page(output, "sama.jpg", continuity="celá listina", language="čeština")

    records = rejstrik.load_records(output)
    bundles, page_meta = korpus.resolve_bundles(records)
    by_first = {b["pages"][0]: b for b in bundles}

    assert by_first["dopis_str_1.jpg"]["source"] == "auto"
    assert by_first["dopis_str_1.jpg"]["pages"] == ["dopis_str_1.jpg", "dopis_str_2.jpg", "dopis_str_10.jpg"]
    assert page_meta["dopis_str_2.jpg"]["page_order"] == 2
    assert page_meta["dopis_str_10.jpg"]["page_count"] == 3

    # Neshoda jazyka i signatury musí nechat strany samostatné
    for single_img in ("list_a.jpg", "list_b.jpg", "list_c.jpg", "list_d.jpg", "sama.jpg"):
        assert page_meta[single_img]["bundle_source"] == "single"
        assert page_meta[single_img]["page_count"] == 1


def test_manual_bundles_unlink_reset_and_json_integrity(tmp_path, capsys):
    output = tmp_path / "hotovo"
    output.mkdir()

    _write_page(
        output,
        "a1.jpg",
        continuity="začátek",
        doc_date={"as_written": "5. Mai 1620", "normalized": "1620-05-05", "meaning": "datum", "quote": "5. Mai", "uncertain": False},
    )
    _write_page(
        output,
        "a2.jpg",
        continuity="konec",
        doc_date={"as_written": "", "normalized": "", "meaning": "", "quote": "", "uncertain": False},
    )
    _write_page(
        output,
        "c1.jpg",
        continuity="celá listina",
        doc_date={"as_written": "1625", "normalized": "1625", "meaning": "datum", "quote": "1625", "uncertain": False},
    )

    raw_before = {p.name: p.read_text(encoding="utf-8") for p in sorted(output.glob("*.json"))}

    # Nejprve automatický svazek (a1 + a2)
    stats1 = korpus.build_corpus(output)
    assert stats1["bundles"] == 2
    assert stats1["multipage_bundles"] == 1

    # Rozpojení v svazky.json musí zůstat platné i po přestavbě
    auto_bundle = next(b for b in korpus.get_bundles(output / korpus.DB_FILENAME) if b["page_count"] == 2)
    res_unlink = korpus.save_bundle_action(output, action="unlink", bundle_id=auto_bundle["id"], pages=auto_bundle["pages"])
    assert res_unlink["stats"]["multipage_bundles"] == 0
    assert (output / korpus.BUNDLES_FILENAME).is_file()

    # rejstrik.load_records musí svazky.json tiše přeskočit
    loaded = rejstrik.load_records(output)
    assert len(loaded) == 3
    assert "není záznam strany" not in capsys.readouterr().out

    # Ruční spojení s vlastním pořadím a názvem
    res_save = korpus.save_bundle_action(
        output,
        action="save",
        pages=["c1.jpg", "a1.jpg"],
        title="Ruční konvolut 1620–1625",
        note="Spojeno ručně",
    )
    assert res_save["stats"]["multipage_bundles"] == 1
    manual_b = next(b for b in res_save["bundles"] if b["id"] == res_save["bundle_id"])
    assert manual_b["source"] == "manual"
    assert manual_b["title"] == "Ruční konvolut 1620–1625"
    assert manual_b["pages"] == ["c1.jpg", "a1.jpg"]

    # Obnovení automatického seskupení
    korpus.save_bundle_action(output, action="unlink", bundle_id=manual_b["id"], pages=["c1.jpg", "a1.jpg"])
    res_reset = korpus.save_bundle_action(output, action="reset_auto")
    assert res_reset["stats"]["multipage_bundles"] == 1

    # Zdrojové JSONy stran v hotovo/ zůstaly nedotčené
    raw_after = {p.name: p.read_text(encoding="utf-8") for p in sorted(output.glob("*.json")) if p.name != "svazky.json"}
    assert raw_after == raw_before


def test_korpus_bundle_inheritance_cross_edges_and_embedding_cache(tmp_path):
    output = tmp_path / "hotovo"
    output.mkdir()

    # Strana 1 má jen adresáta a místo vydání, bez data.
    _write_page(
        output,
        "dopis_1.jpg",
        continuity="začátek",
        summary_cs="Úvodní oslovení v Praze.",
        corrected="Vysoce urozený pane\nprosím za odpověď",
        doc_date={"as_written": "", "normalized": "", "meaning": "", "quote": "", "uncertain": False},
        place_of_issue={"name_as_written": "Prag", "name_modern": "Praha", "role": "místo vydání", "quote": "Prag", "uncertain": False},
        persons=[
            {"name_as_written": "Albrecht z Valdštejna", "name_normalized": "Albrecht z Valdštejna", "role": "adresát", "title_or_function": "vévoda", "quote": "Vysoce urozený pane", "uncertain": False}
        ],
        amounts=[
            {"as_written": "100 zl.", "value": 100.0, "currency": "zlatých", "meaning": "záloha", "quote": "100 zl.", "uncertain": False}
        ],
    )
    # Strana 2 má podpis pisatele a datum, bez vlastního místa vydání.
    _write_page(
        output,
        "dopis_2.jpg",
        continuity="konec",
        summary_cs="Podpis a datum ve zprávě o zásobách.",
        corrected="Dáno 14. ledna 1626\nKarel ze Žerotína",
        doc_date={"as_written": "14. ledna 1626", "normalized": "1626-01-14", "meaning": "datum", "quote": "14. ledna 1626", "uncertain": False},
        place_of_issue={"name_as_written": "", "name_modern": "", "role": "místo vydání", "quote": "", "uncertain": False},
        persons=[
            {"name_as_written": "Karel ze Žerotína", "name_normalized": "Karel ze Žerotína", "role": "pisatel", "title_or_function": "", "quote": "Karel ze Žerotína", "uncertain": False}
        ],
        amounts=[
            {"as_written": "500 tolarů", "value": 500.0, "currency": "tolarů", "meaning": "zásoby", "quote": "500 tolarů", "uncertain": False}
        ],
    )

    stats = korpus.build_corpus(output)
    assert stats["multipage_bundles"] == 1
    db_path = output / korpus.DB_FILENAME
    conn = sqlite3.connect(db_path)
    try:
        sv = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
        assert sv == "4"
    finally:
        conn.close()

    # Dědění roku z druhé strany umožní najít i první stranu přes filtr year_from/year_to
    sr = korpus.search_corpus(db_path, query="osloveni", year_from=1625, year_to=1627)
    assert [r["image"] for r in sr["results"]] == ["dopis_1.jpg"]
    assert sr["results"][0]["page_count"] == 2

    # Křížová hrana pisatel_adresat napříč stranami svazku + filtr roku v grafu
    graph = korpus.get_graph(db_path, year_from=1625, year_to=1627, relations=["pisatel_adresat"])
    assert graph["meta"]["filtered_docs"] == 2
    assert len(graph["edges"]) == 1
    assert graph["edges"][0]["source_label"] == "Karel ze Žerotína"
    assert graph["edges"][0]["target_label"] == "Albrecht z Valdštejna"

    # Časová osa zdědí rok i místo vydání ze svazku
    tl = korpus.get_timeline(db_path, year_from=1625, year_to=1627)
    amounts_by_img = {a["image"]: a for a in tl["amounts"]}
    assert len(tl["amounts"]) == 2
    assert amounts_by_img["dopis_1.jpg"]["doc_year"] == 1626
    assert amounts_by_img["dopis_2.jpg"]["place_of_issue"] == "Praha"

    # Embedding cache v chunks zůstane 100% zachována po ruční změně svazky.json
    def fake_embed(texts, task_type="RETRIEVAL_DOCUMENT"):
        return [[1.0, 0.25, 0.5] for _ in texts]

    emb_stats1 = rag.sync_embeddings(db_path, embed_fn=fake_embed, model="test-emb")
    assert emb_stats1["computed"] > 0

    # Ručně přejmenujeme svazek a přestavíme korpus.db -> všechny embeddingy musí být z cache
    korpus.save_bundle_action(output, action="save", pages=["dopis_1.jpg", "dopis_2.jpg"], title="Dopis Žerotína")
    emb_stats2 = rag.sync_embeddings(db_path, embed_fn=fake_embed, model="test-emb")
    assert emb_stats2["computed"] == 0
    assert emb_stats2["cached"] == emb_stats1["total"]

    # RAG prompt nese informaci o straně svazku a posiluje sourozeneckou stranu
    rag_res = rag.ask_archive(
        db_path,
        "osloveni",
        ensure_embeddings=False,
        embed_fn=fake_embed,
        ask_fn=lambda prompt: prompt,
    )
    assert "svazku \"Dopis Žerotína\"" in rag_res["answer"]
    assert any(p["image"] == "dopis_2.jpg" for p in rag_res["passages"])


def test_export_docx_multipage_bundle_and_cli_flags(tmp_path):
    output = tmp_path / "hotovo"
    output.mkdir()
    _write_page(
        output,
        "s1.jpg",
        continuity="začátek",
        folio="f. 1r",
        summary_cs="První polovina smlouvy.",
        corrected="Řádek A1\nŘádek A2",
        expanded="Řádek A1\nŘádek A2",
        translation_cs="Překlad první strany.",
        persons=[{"name_as_written": "Jan", "name_normalized": "Jan", "role": "pisatel", "title_or_function": "", "quote": "Jan", "uncertain": False}],
        disputed=[{"line": "1", "gemini_reading": "A", "claude_reading": "B", "reason": "nejasné"}],
    )
    _write_page(
        output,
        "s2.jpg",
        continuity="konec",
        folio="f. 1v",
        summary_cs="Druhá polovina smlouvy.",
        corrected="Řádek B1",
        expanded="Řádek B1",
        translation_cs="Překlad druhé strany.",
        places=[{"name_as_written": "Prag", "name_modern": "Praha", "role": "zmíněné", "quote": "Prag", "uncertain": False}],
    )
    _write_page(output, "samostatna.jpg", continuity="celá listina")

    # Výchozí seskupený export: 1 Heading 1 pro svazek + 1 Heading 1 pro samostatnou listinu = 2 H1
    grouped_docx = tmp_path / "grouped.docx"
    assert export_docx.main(["--vystup", str(output), "--vystupni-soubor", str(grouped_docx)]) == 0
    doc = Document(grouped_docx)
    h1s = [p.text for p in doc.paragraphs if p.style.name == "Heading 1"]
    assert len(h1s) == 2
    assert any("2 strany" in h for h in h1s)
    full_text = "\n".join(p.text for p in doc.paragraphs)
    assert "— Strana 1 (s1.jpg, f. 1r) —" in full_text
    assert "— Strana 2 (s2.jpg, f. 1v) —" in full_text
    # Sloučené tabulky mají sloupec "Strana"
    assert doc.tables[0].rows[0].cells[0].text == "Strana"

    # --po-stranach: 3 samostatné Heading 1
    flat_docx = tmp_path / "flat.docx"
    assert export_docx.main(["--vystup", str(output), "--po-stranach", "--vystupni-soubor", str(flat_docx)]) == 0
    doc_flat = Document(flat_docx)
    assert len([p.text for p in doc_flat.paragraphs if p.style.name == "Heading 1"]) == 3

    # --svazek <id>: exportuje jen vybraný svazek
    korpus.build_corpus(output)
    bid = next(b["id"] for b in korpus.get_bundles(output / korpus.DB_FILENAME) if b["page_count"] == 2)
    one_bundle_docx = tmp_path / "one.docx"
    assert export_docx.main(["--vystup", str(output), "--svazek", bid, "--vystupni-soubor", str(one_bundle_docx)]) == 0
    doc_one = Document(one_bundle_docx)
    assert len([p.text for p in doc_one.paragraphs if p.style.name == "Heading 1"]) == 1


def test_web_bundles_api_gcs_upload_and_docx(folders):
    inbox, output = folders
    output.mkdir()
    make_image(inbox / "str1.jpg")
    make_image(inbox / "str2.jpg")
    _write_page(output, "str1.jpg", continuity="začátek", summary_cs="První strana")
    _write_page(output, "str2.jpg", continuity="konec", summary_cs="Druhá strana")

    uploaded_files: list[str] = []

    class FakeGcs:
        def sync_hotovo_to_local(self, out_dir):
            return {"downloaded": 0, "skipped": 0, "total": 0}

        def list_preview_names(self):
            return set()

        def upload_bundles(self, out_dir):
            assert (Path(out_dir) / korpus.BUNDLES_FILENAME).is_file()
            uploaded_files.append(korpus.BUNDLES_FILENAME)

    server, page_url = prohlizec.create_web_server(output, inbox, port=0, gcs=FakeGcs())
    base_url = page_url.rsplit("/", 2)[0]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        st, b_res = _http_json(f"{base_url}/api/bundles")
        assert st == 200
        assert len(b_res["bundles"]) == 1
        assert b_res["bundles"][0]["source"] == "auto"
        bid = b_res["bundles"][0]["id"]

        # Přeuložení jako ruční svazek s vlastním názvem -> nahraje svazky.json do GCS
        st_s, save_res = _http_json(
            f"{base_url}/api/bundles",
            method="POST",
            payload={"action": "save", "pages": ["str2.jpg", "str1.jpg"], "title": "Obrácený svazek"},
        )
        assert st_s == 200
        assert save_res["gcs_synced"] is True
        assert uploaded_files == [korpus.BUNDLES_FILENAME]
        manual_bid = save_res["bundle_id"]

        # Export svazku i jednotlivé strany
        with urllib.request.urlopen(f"{base_url}/api/export.docx?bundle={manual_bid}", timeout=5) as resp:
            assert resp.status == 200
            doc = Document(io.BytesIO(resp.read()))
            h1s = [p.text for p in doc.paragraphs if p.style.name == "Heading 1"]
            assert h1s == ["Obrácený svazek (2 strany)"]

        with urllib.request.urlopen(f"{base_url}/api/export.docx?image=str1.jpg", timeout=5) as resp:
            assert resp.status == 200
            doc_single = Document(io.BytesIO(resp.read()))
            assert len([p.text for p in doc_single.paragraphs if p.style.name == "Heading 1"]) == 1

        # Rozpojení svazku
        st_u, unlink_res = _http_json(
            f"{base_url}/api/bundles",
            method="POST",
            payload={"action": "unlink", "bundle_id": manual_bid, "pages": ["str2.jpg", "str1.jpg"]},
        )
        assert st_u == 200
        assert unlink_res["stats"]["multipage_bundles"] == 0
        assert len(uploaded_files) == 2

        # Neplatný požadavek
        st_err, _ = _http_json(
            f"{base_url}/api/bundles",
            method="POST",
            payload={"action": "save", "pages": ["str1.jpg"]},
        )
        assert st_err == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_nasad_data_merges_remote_bundles_remote_wins(tmp_path):
    inbox = tmp_path / "inbox"
    previews = tmp_path / "web_nahledy"
    output = tmp_path / "hotovo"
    inbox.mkdir()
    previews.mkdir()
    output.mkdir()
    make_image(inbox / "p1.jpg")
    make_image(inbox / "p2.jpg")
    make_image(inbox / "p3.jpg")
    _write_page(output, "p1.jpg")
    _write_page(output, "p2.jpg")
    _write_page(output, "p3.jpg")

    # Lokální svazek [p1, p2], vzdálený [p2, p3] + unlinked [p1] -> vzdálené UI vyhrává
    korpus.save_bundles(
        output,
        {"version": 1, "groups": [{"id": "loc-1", "title": "Lokální", "pages": ["p1.jpg", "p2.jpg"], "note": ""}], "unlinked": []},
    )
    remote_payload = {
        "version": 1,
        "groups": [{"id": "rem-1", "title": "Vzdálený", "pages": ["p2.jpg", "p3.jpg"], "note": ""}],
        "unlinked": ["p1.jpg"],
    }

    class FakeDeployBackend:
        def download_alias_file(self, base_uri, dest):
            return False

        def download_bundles_file(self, base_uri, dest):
            dest.write_text(json.dumps(remote_payload, ensure_ascii=False), encoding="utf-8")
            return True

        def rsync_dir(self, local_dir, remote_uri, *, exclude_regex="", delete_unmatched=False):
            pass

    # dry-run nesmí přepsat lokální svazky.json
    local_before = (output / korpus.BUNDLES_FILENAME).read_text(encoding="utf-8")
    rep_dry = nasad_data.deploy_data(
        bucket="gs://test-bucket",
        inbox_dir=inbox,
        previews_dir=previews,
        output_dir=output,
        backend=FakeDeployBackend(),
        skip_previews=True,
        skip_embeddings=True,
        dry_run=True,
    )
    assert rep_dry["bundles"]["changed_local"] is True
    assert len(rep_dry["bundles"]["conflicts"]) == 1
    assert (output / korpus.BUNDLES_FILENAME).read_text(encoding="utf-8") == local_before

    # Ostrý běh uloží sloučený svazky.json a promítne ho do korpus.db
    rep = nasad_data.deploy_data(
        bucket="gs://test-bucket",
        inbox_dir=inbox,
        previews_dir=previews,
        output_dir=output,
        backend=FakeDeployBackend(),
        skip_previews=True,
        skip_embeddings=True,
        dry_run=False,
    )
    assert rep["bundles"]["total_groups"] == 1
    merged_cfg = korpus.load_bundles(output)
    assert merged_cfg["groups"][0]["title"] == "Vzdálený"
    assert merged_cfg["unlinked"] == ["p1.jpg"]
    bundles_in_db = korpus.get_bundles(output / korpus.DB_FILENAME)
    assert any(b["title"] == "Vzdálený" and b["pages"] == ["p2.jpg", "p3.jpg"] for b in bundles_in_db)
