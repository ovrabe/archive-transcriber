"""Offline testy pro veřejný demo režim (DEMO=1) a generátor scripts/build_demo.py."""
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import korpus
import prohlizec
from scripts import build_demo as build_demo_mod


def _http_json(url: str, *, method: str = "GET", body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def test_build_demo_creates_fictional_svg_corpus(tmp_path):
    demo_dir = tmp_path / "demo"
    stats = build_demo_mod.build_demo(demo_dir)
    assert stats["documents"] == 8
    assert stats["corpus"]["bundles"] == 7
    assert stats["corpus"]["multipage_bundles"] == 1
    assert stats["rag_questions"] >= 4

    inbox = demo_dir / "inbox"
    hotovo = demo_dir / "hotovo"
    svgs = sorted(inbox.glob("*.svg"))
    assert len(svgs) == 8
    # Nesmí existovat žádné rastrové fotky
    for ext in ("*.jpg", "*.jpeg", "*.png", "*.heic", "*.webp"):
        assert list(inbox.glob(ext)) == []

    assert (hotovo / korpus.DB_FILENAME).is_file()
    assert (hotovo / "demo_rag.json").is_file()
    assert (hotovo / "prohlizec.html").is_file()
    html = (hotovo / "prohlizec.html").read_text(encoding="utf-8")
    assert "Veřejné demo se smyšlenými daty" in html


def test_demo_web_server_in_memory_aliases_rag_and_rate_limit(tmp_path):
    demo_dir = tmp_path / "demo"
    build_demo_mod.build_demo(demo_dir)
    inbox = demo_dir / "inbox"
    hotovo = demo_dir / "hotovo"
    aliases_before = (hotovo / korpus.ALIASES_FILENAME).read_text(encoding="utf-8")
    bundles_before = (hotovo / korpus.BUNDLES_FILENAME).read_text(encoding="utf-8")

    server, url = prohlizec.create_web_server(
        hotovo,
        inbox,
        port=0,
        demo_mode=True,
        ask_daily_limit=2,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = url.rsplit("/", 2)[0]
    try:
        status, cfg = _http_json(f"{base_url}/api/auth/config")
        assert status == 200
        assert cfg["mode"] == "none"
        assert cfg["demo"] is True
        assert len(cfg["demo_questions"]) >= 4

        with urllib.request.urlopen(url) as resp:
            page = resp.read().decode("utf-8")
        assert "Veřejné demo se smyšlenými daty" in page

        # SVG náhled je dostupný
        with urllib.request.urlopen(f"{base_url}/inbox/03_kocourkov_stvrzenka_1624.svg") as resp:
            assert resp.status == 200
            assert "<svg" in resp.read().decode("utf-8")

        # Export do Wordu funguje (celý korpus i jednotlivý svazek)
        with urllib.request.urlopen(f"{base_url}/api/export.docx") as resp:
            assert resp.status == 200
            assert resp.read(2) == b"PK"

        st_b, bundles_res = _http_json(f"{base_url}/api/bundles")
        assert st_b == 200
        multipage = [b for b in bundles_res["bundles"] if b["page_count"] > 1]
        assert len(multipage) == 1
        assert multipage[0]["source"] == "auto"

        with urllib.request.urlopen(f"{base_url}/api/export.docx?bundle={multipage[0]['id']}") as resp:
            assert resp.status == 200
            assert resp.read(2) == b"PK"

        # Úprava svazků v paměti nezmění svazky.json na disku
        st_u, unlink_res = _http_json(
            f"{base_url}/api/bundles",
            method="POST",
            body={"action": "unlink", "bundle_id": multipage[0]["id"], "pages": multipage[0]["pages"]},
        )
        assert st_u == 200
        assert unlink_res["demo"] is True
        assert unlink_res["stats"]["multipage_bundles"] == 0
        assert (hotovo / korpus.BUNDLES_FILENAME).read_text(encoding="utf-8") == bundles_before

        # Sloučení aliasu funguje jen v paměti a nezmění aliasy.json na disku
        status, alias_res = _http_json(
            f"{base_url}/api/alias",
            method="POST",
            body={
                "entity_type": "person",
                "sources": ["Jan Nowotny", "Johann Neuman"],
                "target": "Jan Novotný",
            },
        )
        assert status == 200
        assert alias_res["demo"] is True
        assert alias_res["aliases"]["person"]["Jan Nowotny"] == "Jan Novotný"
        assert (hotovo / korpus.ALIASES_FILENAME).read_text(encoding="utf-8") == aliases_before

        # Předpočítaný dotaz + FTS5 fallback + denní limit 2 dotazy
        status, rag1 = _http_json(
            f"{base_url}/api/ask",
            method="POST",
            body={"question": cfg["demo_questions"][0]},
        )
        assert status == 200
        assert rag1["demo_precomputed"] is True
        assert rag1["daily_limit"]["remaining"] == 1
        assert rag1["passages"]

        status, rag2 = _http_json(
            f"{base_url}/api/ask",
            method="POST",
            body={"question": "Sevilla"},
        )
        assert status == 200
        assert rag2["daily_limit"]["remaining"] == 0

        status, rag3 = _http_json(
            f"{base_url}/api/ask",
            method="POST",
            body={"question": "Kocourkov"},
        )
        assert status == 429
    finally:
        server.shutdown()
        server.server_close()


def test_dockerignore_anchors_private_folders_and_keeps_demo():
    for filename in (".dockerignore", ".gcloudignore"):
        lines = [
            line.strip()
            for line in (ROOT / filename).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        for private in ("/inbox/", "/hotovo/", "/web_nahledy/", "/ground_truth/"):
            assert private in lines
        assert "inbox/" not in lines
        assert "hotovo/" not in lines
        assert "demo/" not in lines
        assert "demo/*" not in lines
