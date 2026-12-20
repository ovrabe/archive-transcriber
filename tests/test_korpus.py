"""Testy korpusové databáze korpus.db, aliasů a JSON API prohlizec.py --web (bez externích API)."""
import json
import sqlite3
import threading
import urllib.error
import urllib.request

import pytest

import korpus
import prohlizec
import rejstrik
from conftest import make_image, sample_analysis, sample_entities


def _write_record(
    folder,
    image: str,
    *,
    language: str = "španělština",
    document_type: str = "úřední dopis",
    summary_cs: str = "Úřední dopis.",
    corrected: str = "Text listiny",
    expanded: str = "Text listiny",
    translation_cs: str = "Překlad listiny",
    doc_date: dict | None = None,
    place_of_issue: dict | None = None,
    persons: list | None = None,
    places: list | None = None,
    organizations: list | None = None,
    dates_mentioned: list | None = None,
    amounts: list | None = None,
    topics: list | None = None,
    relations: list | None = None,
):
    analysis = sample_analysis(
        language=language,
        document_type=document_type,
        summary_cs=summary_cs,
        corrected_transcription=corrected,
        expanded_transcription=expanded,
        translation_cs=translation_cs,
    ).model_dump()
    entities = sample_entities().model_dump()
    if doc_date is not None:
        entities["document_date"] = doc_date
    if place_of_issue is not None:
        entities["place_of_issue"] = place_of_issue
    if persons is not None:
        entities["persons"] = persons
    if places is not None:
        entities["places"] = places
    if organizations is not None:
        entities["organizations"] = organizations
    if dates_mentioned is not None:
        entities["dates_mentioned"] = dates_mentioned
    if amounts is not None:
        entities["amounts"] = amounts
    if topics is not None:
        entities["topics"] = topics
    if relations is not None:
        entities["relations"] = relations

    record = {
        "image": image,
        "processed": "2026-12-15",
        "gemini_model": "g",
        "claude_model": "c",
        "entity_model": "h",
        "prompt_version": "abc",
        "language_hint": "auto",
        "context": "",
        "gemini_transcription": "SUROVÝ",
        "usage": [],
        "analysis": analysis,
        "entities": entities,
    }
    stem = image.rsplit(".", 1)[0]
    (folder / f"{stem}.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


def _seed_sample_corpus(output_dir):
    _write_record(
        output_dir,
        "listina1.jpg",
        language="španělština",
        summary_cs="Žádost kardinála o vyplacení roční penze správci v Bruselu.",
        corrected="Cardinal Dietrichstein al Baron de Lambeye [?] en Bruselas",
        expanded="Cardinal Dietrichstein al Baron de Lambeye en Bruselas",
        translation_cs="Kardinál Ditrichštejn píše baronu z Lambeye o červeném pečeti.",
        doc_date={
            "as_written": "25. de Febr.º 1615",
            "normalized": "1615-02-25",
            "meaning": "datum vydání",
            "quote": "25. de Febr.º 1615",
            "uncertain": False,
        },
        place_of_issue={
            "name_as_written": "Vtrecq",
            "name_modern": "Utrecht",
            "role": "místo vydání",
            "quote": "De Vtrecq",
            "uncertain": False,
        },
        persons=[
            {
                "name_as_written": "Cardinal Dietrichstein",
                "name_normalized": "Cardinal Dietrichstein",
                "role": "pisatel",
                "title_or_function": "kardinál",
                "quote": "Cardinal Dietrichstein",
                "uncertain": False,
            },
            {
                "name_as_written": "Baron de Lambeye",
                "name_normalized": "Lambeye, Baron de",
                "role": "adresát",
                "title_or_function": "baron",
                "quote": "al Baron de Lambeye",
                "uncertain": False,
            },
        ],
        places=[
            # Stejné místo jako place_of_issue – musí se v tabulce entities deduplikovat.
            {
                "name_as_written": "Vtrecq",
                "name_modern": "Utrecht",
                "role": "místo vydání",
                "quote": "De Vtrecq",
                "uncertain": False,
            },
            {
                "name_as_written": "Bruselas",
                "name_modern": "Brusel",
                "role": "zmíněné",
                "quote": "en Bruselas",
                "uncertain": False,
            },
        ],
        organizations=[
            {
                "name_as_written": "Hoff Cammer",
                "name_normalized": "Dvorská komora",
                "quote": "Hoff Cammer",
            }
        ],
        dates_mentioned=[
            {
                "as_written": "año 1613",
                "normalized": "1613",
                "meaning": "počátek penze",
                "quote": "año 1613",
                "uncertain": False,
            }
        ],
        amounts=[
            {
                "as_written": "60 U fl.",
                "value": 60000,
                "currency": "zlaté",
                "meaning": "roční příjem",
                "quote": "60 U fl.",
                "uncertain": False,
            }
        ],
        topics=["nevyplacená penze", "korespondence"],
    )

    _write_record(
        output_dir,
        "listina2.jpg",
        language="němčina",
        document_type="finanční výkaz",
        summary_cs="Vyúčtování pro Františka z Ditrichštejna a Českou komoru.",
        corrected="An Fürst František z Ditrichštejna a Böhemische Cammer",
        expanded="An Fürst František z Ditrichštejna und Böhemische Cammer",
        translation_cs="Knížeti Františku z Ditrichštejna a České komoře 400 tolarů.",
        doc_date={
            "as_written": "12. Martii 1621",
            "normalized": "1621-03-12",
            "meaning": "datum zápisu",
            "quote": "12. Martii 1621",
            "uncertain": False,
        },
        place_of_issue={
            "name_as_written": "Wien",
            "name_modern": "Vídeň",
            "role": "místo vydání",
            "quote": "Wien",
            "uncertain": False,
        },
        persons=[
            {
                "name_as_written": "František z Ditrichštejna",
                "name_normalized": "František z Ditrichštejna",
                "role": "adresát",
                "title_or_function": "kardinál",
                "quote": "František z Ditrichštejna",
                "uncertain": False,
            }
        ],
        places=[],
        organizations=[
            {
                "name_as_written": "Böhemische Cammer",
                "name_normalized": "Česká komora",
                "quote": "Böhemische Cammer",
            }
        ],
        dates_mentioned=[],
        amounts=[
            {
                "as_written": "400 Thaler",
                "value": 400,
                "currency": "tolary",
                "meaning": "úhrada výdajů",
                "quote": "400 Thaler",
                "uncertain": False,
            }
        ],
        topics=["finance", "korespondence"],
    )


def test_korpus_cli_missing_and_empty_folder(tmp_path, capsys):
    assert korpus.main(["--vystup", str(tmp_path / "neni")]) == 1
    assert "neexistuje" in capsys.readouterr().out

    empty = tmp_path / "prazdno"
    empty.mkdir()
    assert korpus.main(["--vystup", str(empty)]) == 0
    assert (empty / "korpus.db").exists()
    assert "0 listin" in capsys.readouterr().out


def test_build_corpus_tables_idempotence_and_cleanup(tmp_path):
    output = tmp_path / "hotovo"
    output.mkdir()
    _seed_sample_corpus(output)

    stats1 = korpus.build_corpus(output)
    stats2 = korpus.build_corpus(output)
    assert stats1["documents"] == 2
    assert stats2["documents"] == 2
    assert stats2["entities"] == stats1["entities"]
    assert stats2["edges"] == stats1["edges"]

    db_path = output / "korpus.db"
    conn = sqlite3.connect(db_path)
    try:
        # place_of_issue Utrecht byl i v places se stejnou rolí -> nesmí být duplicitně.
        utrecht_rows = conn.execute(
            "SELECT COUNT(*) FROM entities WHERE normalized = 'Utrecht' AND role = 'místo vydání'"
        ).fetchone()[0]
        assert utrecht_rows == 1

        # Přímé role v hranách: pisatel_adresat a misto_vydani (pro osobu i listinu).
        rels = {
            (r[0], r[1], r[2], r[3])
            for r in conn.execute("SELECT source_type, source_name, target_type, target_name FROM edges WHERE relation != 'ko_vyskyt'")
        }
        assert ("person", "Cardinal Dietrichstein", "person", "Lambeye, Baron de") in rels
        assert ("person", "Cardinal Dietrichstein", "place", "Utrecht") in rels
        assert ("document", "listina1.jpg", "place", "Utrecht") in rels
        assert ("document", "listina2.jpg", "place", "Vídeň") in rels
    finally:
        conn.close()

    # Odebrání jedné listiny a znovupřestavění musí odstranit staré řádky i z FTS5.
    (output / "listina2.json").unlink()
    stats3 = korpus.build_corpus(output)
    assert stats3["documents"] == 1
    res = korpus.search_corpus(db_path, query="tolaru")
    assert res["total"] == 0


def test_fts5_search_without_diacritics_and_safe_queries(tmp_path):
    output = tmp_path / "hotovo"
    output.mkdir()
    _seed_sample_corpus(output)
    korpus.build_corpus(output)
    db_path = output / "korpus.db"

    assert [r["image"] for r in korpus.search_corpus(db_path, query="cervenem peceti")["results"]] == ["listina1.jpg"]
    assert [r["image"] for r in korpus.search_corpus(db_path, query="ditrichstejna")["results"]] == ["listina2.jpg"]
    assert [r["image"] for r in korpus.search_corpus(db_path, query="vtrecq")["results"]] == ["listina1.jpg"]
    assert [r["image"] for r in korpus.search_corpus(db_path, query="utrecht")["results"]] == ["listina1.jpg"]

    # Speciální znaky nesmí shodit FTS5 parser.
    assert korpus.search_corpus(db_path, query='"[?] V. S.')["total"] >= 0
    assert korpus.search_corpus(db_path, query='"[?] neexistujici')["total"] == 0
    assert korpus.search_corpus(db_path, query="???")["total"] == 2


def test_aliases_structured_flat_transitive_and_rejstrik_skips(tmp_path, capsys):
    output = tmp_path / "hotovo"
    output.mkdir()
    _seed_sample_corpus(output)

    # Strukturovaný i plochý formát a tranzitivní řetězce.
    (output / "aliasy.json").write_text(
        json.dumps(
            {
                "person": {
                    "Cardinal Dietrichstein": "Kardinál Dietrichstein",
                    "Kardinál Dietrichstein": "František z Ditrichštejna",
                },
                "Vtrecq": "Utrecht",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    loaded = rejstrik.load_records(output)
    assert len(loaded) == 2
    assert "není záznam strany" not in capsys.readouterr().out

    stats = korpus.build_corpus(output)
    assert stats["aliases"] == 3

    graph = korpus.get_graph(output / "korpus.db")
    persons = {n["label"]: n for n in graph["nodes"] if n["entity_type"] == "person"}
    assert "Cardinal Dietrichstein" not in persons
    assert "František z Ditrichštejna" in persons
    assert persons["František z Ditrichštejna"]["doc_count"] == 2

    # Sjednocené jméno je dohledatelné i přes FTS5.
    hits = korpus.search_corpus(output / "korpus.db", query="Frantisek")
    assert {r["image"] for r in hits["results"]} == {"listina1.jpg", "listina2.jpg"}

    # Uložení nového aliasu jiného typu (person) nesmí ztratit ploché aliasy (_flat, např. Vtrecq -> Utrecht).
    korpus.add_alias(output, "person", ["Baron de Lambeye"], "Lambeye, Baron")
    reloaded = korpus.load_aliases(output)
    assert reloaded["_flat"] == {"Vtrecq": "Utrecht"}
    assert reloaded["person"]["Baron de Lambeye"] == "Lambeye, Baron"
    assert korpus.resolve_alias("place", "", "Vtrecq", reloaded) == "Utrecht"


def test_get_graph_filters_and_timeline_summaries(tmp_path):
    output = tmp_path / "hotovo"
    output.mkdir()
    _seed_sample_corpus(output)
    korpus.build_corpus(output)
    db_path = output / "korpus.db"

    # Filtr roku a jazyka
    g_1615 = korpus.get_graph(db_path, year_from=1610, year_to=1616, lang="španělština")
    assert g_1615["meta"]["filtered_docs"] == 1
    edge_pa = [e for e in g_1615["edges"] if e["relation"] == "pisatel_adresat"]
    assert len(edge_pa) == 1
    assert edge_pa[0]["documents"][0]["image"] == "listina1.jpg"
    assert "Cardinal Dietrichstein" in edge_pa[0]["documents"][0]["quote"]

    # Časová osa a souhrny částek
    tl = korpus.get_timeline(db_path)
    assert [e["normalized"] for e in tl["events"]] == ["1613", "1615-02-25", "1621-03-12"]
    assert [y["year"] for y in tl["by_year"]] == [1613, 1615, 1621]
    by_curr = {c["currency"]: c for c in tl["summary"]["by_currency"]}
    assert by_curr["zlaté"]["total_value"] == 60000.0
    assert by_curr["tolary"]["total_value"] == 400.0

    tl_zlate = korpus.get_timeline(db_path, currency="zlate")
    assert len(tl_zlate["amounts"]) == 1
    assert tl_zlate["amounts"][0]["place_of_issue"] == "Utrecht"


def _http_json(url: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def test_web_server_api_endpoints_and_alias_merge(folders):
    inbox, output = folders
    output.mkdir()
    make_image(inbox / "listina1.jpg")
    _seed_sample_corpus(output)
    prohlizec.write_viewer(output, inbox)

    server, page_url = prohlizec.create_web_server(output, inbox, port=0)
    base_url = page_url.rsplit("/", 2)[0]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(page_url, timeout=5) as resp:
            html = resp.read().decode("utf-8")
            assert resp.status == 200
            assert "ArchivGraph" in html
            assert "Síť vztahů" in html
            assert "Časová osa" in html
            assert html.count("</script>") == 2

        st, search_res = _http_json(f"{base_url}/api/search?q=bruselu")
        assert st == 200
        assert [r["image"] for r in search_res["results"]] == ["listina1.jpg"]

        st, graph_res = _http_json(f"{base_url}/api/graph?types=person,place")
        assert st == 200
        labels_before = {n["label"] for n in graph_res["nodes"]}
        assert "Cardinal Dietrichstein" in labels_before
        assert "František z Ditrichštejna" in labels_before

        st, tl_res = _http_json(f"{base_url}/api/timeline")
        assert st == 200
        assert len(tl_res["events"]) == 3
        assert len(tl_res["amounts"]) == 2

        st, aliases_res = _http_json(f"{base_url}/api/aliases")
        assert st == 200
        assert aliases_res == {"person": {}, "place": {}, "organization": {}}

        # Sloučení duplicitních uzlů přes POST /api/alias
        st, merge_res = _http_json(
            f"{base_url}/api/alias",
            method="POST",
            payload={
                "entity_type": "person",
                "sources": ["Cardinal Dietrichstein"],
                "target": "František z Ditrichštejna",
            },
        )
        assert st == 200
        assert merge_res["ok"] is True
        assert (output / "aliasy.json").exists()

        st, graph_after = _http_json(f"{base_url}/api/graph?types=person")
        assert st == 200
        persons_after = {n["label"]: n for n in graph_after["nodes"]}
        assert "Cardinal Dietrichstein" not in persons_after
        assert persons_after["František z Ditrichštejna"]["doc_count"] == 2

        # Chybové stavy
        st_bad, err_bad = _http_json(
            f"{base_url}/api/alias",
            method="POST",
            payload={"entity_type": "invalid", "sources": ["A"], "target": "B"},
        )
        assert st_bad == 400
        assert "error" in err_bad

        st_404, _ = _http_json(f"{base_url}/api/neexistuje")
        assert st_404 == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_semantic_relations_in_corpus_and_api_graph(folders):
    inbox, output = folders
    output.mkdir()
    make_image(inbox / "listina1.jpg")
    _seed_sample_corpus(output)

    # Přidáme sémantické vztahy do obou listin (včetně odkazu přes dobový zápis a alias).
    rec1_path = output / "listina1.json"
    rec1 = json.loads(rec1_path.read_text(encoding="utf-8"))
    rec1["entities"]["relations"] = [
        {
            "subject": "Cardinal Dietrichstein",
            "subject_type": "person",
            "predicate": "žádá o vyplacení penze",
            "object": "Baron de Lambeye",
            "object_type": "person",
            "quote": "Cardinal Dietrichstein al Baron de Lambeye",
            "uncertain": False,
        },
        {
            "subject": "Baron de Lambeye",
            "subject_type": "person",
            "predicate": "sídlí v",
            "object": "Bruselas",
            "object_type": "place",
            "quote": "en Bruselas",
            "uncertain": True,
        },
    ]
    rec1_path.write_text(json.dumps(rec1, ensure_ascii=False), encoding="utf-8")

    rec2_path = output / "listina2.json"
    rec2 = json.loads(rec2_path.read_text(encoding="utf-8"))
    rec2["entities"]["relations"] = [
        {
            "subject": "Böhemische Cammer",
            "subject_type": "organization",
            "predicate": "dluží 400 tolarů",
            "object": "František z Ditrichštejna",
            "object_type": "person",
            "quote": "An Fürst František z Ditrichštejna a Böhemische Cammer",
            "uncertain": False,
        }
    ]
    rec2_path.write_text(json.dumps(rec2, ensure_ascii=False), encoding="utf-8")

    # Alias sjednotí Cardinal Dietrichstein -> František z Ditrichštejna i v sémantických hranách.
    (output / "aliasy.json").write_text(
        json.dumps({"person": {"Cardinal Dietrichstein": "František z Ditrichštejna"}}, ensure_ascii=False),
        encoding="utf-8",
    )

    prohlizec.write_viewer(output, inbox)
    server, page_url = prohlizec.create_web_server(output, inbox, port=0)
    base_url = page_url.rsplit("/", 2)[0]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # 1) Filtr jen na sémantické vztahy přes /api/graph?relations=semanticky
        st, sem_graph = _http_json(f"{base_url}/api/graph?relations=semanticky")
        assert st == 200
        assert set(sem_graph["meta"]["predicates"]) == {
            "dluží 400 tolarů",
            "sídlí v",
            "žádá o vyplacení penze",
        }
        assert len(sem_graph["edges"]) == 3
        assert all(e["relation"] == "semanticky" and e["directed"] is True for e in sem_graph["edges"])

        by_pred = {e["predicate"]: e for e in sem_graph["edges"]}
        penze_edge = by_pred["žádá o vyplacení penze"]
        assert penze_edge["source_label"] == "František z Ditrichštejna"
        assert penze_edge["target_label"] == "Lambeye, Baron de"
        assert penze_edge["relation_label"] == "žádá o vyplacení penze"
        assert penze_edge["documents"][0]["quote"] == "Cardinal Dietrichstein al Baron de Lambeye"

        brusel_edge = by_pred["sídlí v"]
        assert brusel_edge["source_label"] == "Lambeye, Baron de"
        assert brusel_edge["target_label"] == "Brusel"
        assert brusel_edge["uncertain"] is True
        assert brusel_edge["documents"][0]["quote"] == "en Bruselas"

        # Mezi Lambeye a Bruselem vznikla přímá sémantická hrana -> nesmí tam být duplicitní ko_vyskyt.
        _, all_graph = _http_json(f"{base_url}/api/graph")
        cooc_pairs = {
            frozenset([e["source_label"], e["target_label"]])
            for e in all_graph["edges"]
            if e["relation"] == "ko_vyskyt"
        }
        assert frozenset(["Lambeye, Baron de", "Brusel"]) not in cooc_pairs

        # 2) Filtr podle konkrétního predikátu (bez diakritiky) zúží hrany i uzly
        st, debt_graph = _http_json(f"{base_url}/api/graph?predicate=dluzi%20400")
        assert st == 200
        assert len(debt_graph["edges"]) == 1
        assert debt_graph["edges"][0]["predicate"] == "dluží 400 tolarů"
        assert debt_graph["edges"][0]["source_label"] == "Česká komora"
        assert debt_graph["edges"][0]["target_label"] == "František z Ditrichštejna"
        assert {n["label"] for n in debt_graph["nodes"]} == {"Česká komora", "František z Ditrichštejna"}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
