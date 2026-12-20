"""Offline testy pro auth.py, gcs_store.py a cloudové zabezpečení v prohlizec.py."""
from __future__ import annotations

import base64
import hashlib
import http.cookiejar
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

import auth
import gcs_store
import prohlizec
import rag
from conftest import make_image, sample_analysis, sample_entities

SECRET = "tajny-testovaci-retezec-pro-hmac-256"


def _make_firebase_config(**overrides) -> auth.AuthConfig:
    defaults = {
        "mode": auth.AUTH_MODE_FIREBASE,
        "firebase_project_id": "archiv-proj",
        "firebase_api_key": "fake-api-key",
        "firebase_auth_domain": "archiv-proj.firebaseapp.com",
        "firebase_app_id": "1:123:web:abc",
        "allowed_emails": frozenset({"anna@example.com", "ondrej@example.com"}),
        "session_secret": SECRET,
        "session_ttl_seconds": 3600,
        "cookie_secure": True,
    }
    defaults.update(overrides)
    return auth.AuthConfig(**defaults)


def _write_record(folder: Path, image: str, **analysis_changes) -> None:
    record = {
        "image": image,
        "processed": "2026-12-16",
        "gemini_model": "g",
        "claude_model": "c",
        "entity_model": "h",
        "prompt_version": "abc",
        "language_hint": "auto",
        "context": "",
        "gemini_transcription": "SUROVÝ",
        "usage": [],
        "analysis": sample_analysis(**analysis_changes).model_dump(),
        "entities": sample_entities().model_dump(),
    }
    (folder / f"{image.rsplit('.', 1)[0]}.json").write_text(
        json.dumps(record, ensure_ascii=False), encoding="utf-8"
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# ---------- Testy AuthConfig ----------

def test_auth_config_defaults_and_validation():
    cfg = auth.AuthConfig.from_env({})
    assert cfg.mode == "none"
    assert cfg.public_config() == {"mode": "none"}

    with pytest.raises(ValueError, match="AUTH_MODE"):
        auth.AuthConfig.from_env({"AUTH_MODE": "basic"})

    with pytest.raises(ValueError, match="FIREBASE_PROJECT_ID"):
        auth.AuthConfig.from_env({"AUTH_MODE": "firebase"})

    with pytest.raises(ValueError, match="ALLOWED_EMAILS"):
        auth.AuthConfig.from_env({"AUTH_MODE": "firebase", "FIREBASE_PROJECT_ID": "proj"})

    with pytest.raises(ValueError, match="SESSION_SECRET"):
        auth.AuthConfig.from_env(
            {
                "AUTH_MODE": "firebase",
                "FIREBASE_PROJECT_ID": "proj",
                "ALLOWED_EMAILS": "a@example.com",
                "SESSION_SECRET": "kratke",
            }
        )


def test_auth_config_parses_emails_and_hides_secrets():
    cfg = auth.AuthConfig.from_env(
        {
            "AUTH_MODE": "firebase",
            "FIREBASE_PROJECT_ID": "proj-1",
            "FIREBASE_API_KEY": "pub-key",
            "ALLOWED_EMAILS": " Anna@Example.com ; pavel@example.com,\n  eva@example.com ",
            "SESSION_SECRET": SECRET,
            "SESSION_COOKIE_SECURE": "false",
        }
    )
    assert cfg.allowed_emails == frozenset(
        {"anna@example.com", "pavel@example.com", "eva@example.com"}
    )
    assert cfg.firebase_auth_domain == "proj-1.firebaseapp.com"
    assert cfg.cookie_secure is False

    pub = cfg.public_config()
    assert pub["mode"] == "firebase"
    assert pub["authenticated"] is False
    assert pub["firebase"]["apiKey"] == "pub-key"
    assert "session_secret" not in json.dumps(pub)
    assert SECRET not in json.dumps(pub)
    assert "anna@example.com" not in json.dumps(pub)


# ---------- Testy session cookie ----------

def test_session_sign_verify_and_tamper_checks():
    cfg = _make_firebase_config()
    token = auth.sign_session("Anna@Example.com", "uid-1", cfg, now=1000)

    info = auth.verify_session_token(token, cfg, now=1500)
    assert info is not None
    assert info.email == "anna@example.com"
    assert info.sub == "uid-1"

    # Vypršení platnosti
    assert auth.verify_session_token(token, cfg, now=4600) is None

    # Odebrání z whitelistu okamžitě zneplatní i platně podepsanou cookie
    cfg_revoked = _make_firebase_config(allowed_emails=frozenset({"ondrej@example.com"}))
    assert auth.verify_session_token(token, cfg_revoked, now=1500) is None

    # Změna podpisu nebo payloadu
    payload_b64, sig_b64 = token.split(".")
    bad_sig = ("A" if sig_b64[0] != "A" else "B") + sig_b64[1:]
    assert auth.verify_session_token(f"{payload_b64}.{bad_sig}", cfg, now=1500) is None
    tampered_payload = base64.urlsafe_b64encode(
        json.dumps({"v": 1, "email": "ondrej@example.com", "sub": "uid-1", "iat": 1000, "exp": 5000}).encode()
    ).rstrip(b"=").decode()
    assert auth.verify_session_token(f"{tampered_payload}.{sig_b64}", cfg, now=1500) is None

    # Jiný secret
    cfg_other = _make_firebase_config(session_secret="jiny-dlouhy-tajny-klic-12345")
    assert auth.verify_session_token(token, cfg_other, now=1500) is None


def test_cookie_headers_and_extraction():
    hdr = auth.build_set_cookie_header("tok.sig", max_age=3600, secure=True)
    assert "__session=tok.sig" in hdr
    assert "HttpOnly" in hdr
    assert "Secure" in hdr
    assert "SameSite=Lax" in hdr
    assert "Path=/" in hdr

    clear_hdr = auth.build_clear_cookie_header(secure=True)
    assert "Max-Age=0" in clear_hdr
    assert "HttpOnly" in clear_hdr
    assert "Secure" in clear_hdr

    raw_cookie = "cizi=a=b:c; broken_segment; __session=tok.sig; theme=paper"
    assert auth.extract_cookie(raw_cookie) == "tok.sig"


# ---------- Testy Firebase ID tokenu ----------

def test_verify_firebase_id_token_checks_claims_and_whitelist():
    cfg = _make_firebase_config()

    def good_verifier(tok, aud):
        return {
            "aud": aud,
            "iss": f"https://securetoken.google.com/{aud}",
            "sub": "fb-uid-123",
            "email": "Anna@Example.com",
            "email_verified": True,
            "name": "Anna",
        }

    user = auth.verify_firebase_id_token("fake-jwt", cfg, verifier=good_verifier)
    assert user == {"email": "anna@example.com", "sub": "fb-uid-123", "name": "Anna"}

    with pytest.raises(auth.InvalidTokenError):
        auth.verify_firebase_id_token("", cfg, verifier=good_verifier)

    with pytest.raises(auth.InvalidTokenError):
        auth.verify_firebase_id_token(
            "fake-jwt",
            cfg,
            verifier=lambda tok, aud: {**good_verifier(tok, aud), "email_verified": False},
        )

    with pytest.raises(auth.InvalidTokenError):
        auth.verify_firebase_id_token(
            "fake-jwt",
            cfg,
            verifier=lambda tok, aud: {**good_verifier(tok, aud), "iss": "https://evil.example"},
        )

    with pytest.raises(auth.EmailNotAllowedError):
        auth.verify_firebase_id_token(
            "fake-jwt",
            cfg,
            verifier=lambda tok, aud: {**good_verifier(tok, aud), "email": "cizi@example.com"},
        )


# ---------- Testy denního limitu /api/ask ----------

def test_daily_ask_limiter_counts_refunds_and_resets():
    day = ["2026-12-16"]
    limiter = auth.DailyAskLimiter(2, clock=lambda: day[0])

    ok1, s1 = limiter.try_acquire()
    assert ok1 is True
    assert s1 == {"limit": 2, "used": 1, "remaining": 1, "date": "2026-12-16"}

    ok2, s2 = limiter.try_acquire()
    assert ok2 is True
    assert s2["remaining"] == 0

    ok3, s3 = limiter.try_acquire()
    assert ok3 is False
    assert s3["used"] == 2

    # Refund vrátí jeden pokus zpět
    limiter.refund("2026-12-16")
    ok4, s4 = limiter.try_acquire()
    assert ok4 is True
    assert s4["used"] == 2

    # Nový UTC den resetuje limit
    day[0] = "2026-12-17"
    ok5, s5 = limiter.try_acquire()
    assert ok5 is True
    assert s5 == {"limit": 2, "used": 1, "remaining": 1, "date": "2026-12-17"}

    assert auth.daily_limit_from_env({}, auth_mode="none") == 0
    assert auth.daily_limit_from_env({}, auth_mode="firebase") == auth.DEFAULT_CLOUD_ASK_DAILY_LIMIT
    assert auth.daily_limit_from_env({"ASK_DAILY_LIMIT": "12"}, auth_mode="firebase") == 12


# ---------- Testy GcsStore ----------

class _FakeGcsSession:
    def __init__(self, initial_objects: dict[str, tuple[bytes, str]] | None = None):
        self.objects: dict[str, tuple[bytes, str]] = dict(initial_objects or {})
        self.downloads: list[str] = []
        self.uploads: list[tuple[str, bytes, str]] = []

    def get(self, url: str, params=None, timeout=None):
        params = params or {}
        if url.endswith("/o"):
            prefix = params.get("prefix", "")
            items = []
            for name, (data, ctype) in sorted(self.objects.items()):
                if name.startswith(prefix):
                    items.append(
                        {
                            "name": name,
                            "size": str(len(data)),
                            "md5Hash": base64.b64encode(hashlib.md5(data).digest()).decode("ascii"),
                            "contentType": ctype,
                        }
                    )
            return SimpleNamespace(status_code=200, json=lambda: {"items": items}, text="")

        obj_name = unquote(url.rsplit("/o/", 1)[1])
        self.downloads.append(obj_name)
        if obj_name not in self.objects:
            return SimpleNamespace(status_code=404, content=b"", headers={}, text="Not Found")
        data, ctype = self.objects[obj_name]
        return SimpleNamespace(status_code=200, content=data, headers={"Content-Type": ctype}, text="")

    def post(self, url: str, params=None, data=b"", headers=None, timeout=None):
        obj_name = str((params or {}).get("name") or "")
        ctype = (headers or {}).get("Content-Type", "application/octet-stream")
        raw = bytes(data)
        self.objects[obj_name] = (raw, ctype)
        self.uploads.append((obj_name, raw, ctype))
        return SimpleNamespace(status_code=200, text="")


def test_gcs_store_sync_lazy_preview_and_alias_upload(tmp_path):
    rec_bytes = json.dumps({"image": "listina.jpg"}).encode("utf-8")
    alias_bytes = json.dumps({"person": {"A": "B"}}).encode("utf-8")
    session = _FakeGcsSession(
        {
            "archiv/hotovo/listina.json": (rec_bytes, "application/json"),
            "archiv/hotovo/aliasy.json": (alias_bytes, "application/json"),
            "archiv/hotovo/prohlizec.html": (b"<html>ignore</html>", "text/html"),
            "archiv/hotovo/podslozka/tajne.json": (b"{}", "application/json"),
            "archiv/web_nahledy/listina.jpg": (b"JPEGDATA", "image/jpeg"),
            "archiv/web_nahledy/../escape.jpg": (b"BAD", "image/jpeg"),
        }
    )
    store = gcs_store.GcsStore("gs://test-bucket/archiv", session=session)
    out = tmp_path / "hotovo"

    stats1 = store.sync_hotovo_to_local(out)
    assert stats1 == {"downloaded": 2, "skipped": 0, "total": 2}
    assert (out / "listina.json").read_bytes() == rec_bytes
    assert (out / "aliasy.json").read_bytes() == alias_bytes
    assert not (out / "prohlizec.html").exists()

    # Druhý sync přeskočí nezměněné soubory podle MD5
    stats2 = store.sync_hotovo_to_local(out)
    assert stats2 == {"downloaded": 0, "skipped": 2, "total": 2}

    assert store.list_preview_names() == {"listina.jpg"}
    assert store.fetch_preview_image("listina.jpg") == (b"JPEGDATA", "image/jpeg")
    assert store.fetch_preview_image("../escape.jpg") is None

    (out / "aliasy.json").write_text('{"person": {"X": "Y"}}\n', encoding="utf-8")
    store.upload_aliases(out)
    assert session.uploads[-1][0] == "archiv/hotovo/aliasy.json"


# ---------- End-to-end HTTP testy s prohlizec.create_web_server ----------

def test_firebase_web_server_auth_flow_gcs_and_ask_limit(tmp_path, monkeypatch):
    inbox = tmp_path / "web_nahledy"
    output = tmp_path / "hotovo"
    inbox.mkdir()
    output.mkdir()
    make_image(inbox / "lokalni.jpg")
    _write_record(output, "lokalni.jpg")
    _write_record(output, "vzdalena.jpg")
    # Soubor .env mimo povolené složky
    (tmp_path / ".env").write_text("SECRET=123\n", encoding="utf-8")
    # Stále nesmí být vydáno statické HTML z disku v firebase režimu
    (output / "prohlizec.html").write_text("TAJNY OBSAH Z DISKU", encoding="utf-8")

    rec1_bytes = (output / "lokalni.json").read_bytes()
    rec2_bytes = (output / "vzdalena.json").read_bytes()
    fake_gcs_session = _FakeGcsSession(
        {
            "hotovo/lokalni.json": (rec1_bytes, "application/json"),
            "hotovo/vzdalena.json": (rec2_bytes, "application/json"),
            "web_nahledy/vzdalena.jpg": (b"\xff\xd8\xff\xe0GCSJPEG", "image/jpeg"),
        }
    )
    store = gcs_store.GcsStore("gs://muj-archiv", session=fake_gcs_session)

    ask_calls = []

    def fake_ask_archive(db_path, question, **kwargs):
        ask_calls.append(question)
        return {
            "question": question,
            "answer": "Odpověď [lokalni.jpg:ř.1]",
            "passages": [],
            "model": "mock",
            "used_embeddings": False,
        }

    monkeypatch.setattr(rag, "ask_archive", fake_ask_archive)

    def fake_verifier(tok, aud):
        if tok == "token-anna":
            return {
                "aud": aud,
                "iss": f"https://securetoken.google.com/{aud}",
                "sub": "sub-anna",
                "email": "anna@example.com",
                "email_verified": True,
            }
        if tok == "token-cizi":
            return {
                "aud": aud,
                "iss": f"https://securetoken.google.com/{aud}",
                "sub": "sub-cizi",
                "email": "cizi@example.com",
                "email_verified": True,
            }
        raise ValueError("Neplatný token")

    cfg = _make_firebase_config(cookie_secure=True)
    server, url = prohlizec.create_web_server(
        output,
        inbox,
        port=0,
        auth_config=cfg,
        token_verifier=fake_verifier,
        ask_daily_limit=2,
        gcs=store,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = url.rsplit("/", 2)[0]

    no_redir = urllib.request.build_opener(_NoRedirect())

    def request(path, *, method="GET", body=None, cookie=None):
        headers = {}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
        try:
            with no_redir.open(req) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    try:
        # 1. Veřejné endpointy pro Cloud Run a konfiguraci
        st, _, raw = request("/healthz")
        assert st == 200
        assert json.loads(raw) == {"status": "ok"}

        st, _, raw = request("/api/auth/config")
        assert st == 200
        pub = json.loads(raw)
        assert pub["mode"] == "firebase"
        assert pub["authenticated"] is False
        assert SECRET not in raw.decode("utf-8")

        # 2. Shell prohlížeče je prázdný a neobsahuje žádná archivní data
        st, hdr, raw = request("/hotovo/prohlizec.html")
        assert st == 200
        html = raw.decode("utf-8")
        assert "Přihlásit se účtem Google" in html
        assert '<script id="data" type="application/json">[]</script>' in html
        assert "Jacques de Zeelandre" not in html
        assert "Úřední dopis ve španělštině" not in html
        assert "TAJNY OBSAH Z DISKU" not in html
        assert hdr.get("Cache-Control") == "no-store"

        # 3. Nepřihlášený požadavek dostane vždy 401
        for protected in (
            "/api/records",
            "/api/search?q=Zeelandre",
            "/api/graph",
            "/api/timeline",
            "/api/aliases",
            "/api/export.docx",
            "/web_nahledy/lokalni.jpg",
            "/web_nahledy/vzdalena.jpg",
            "/hotovo/lokalni.json",
            "/.env",
        ):
            st, _, _ = request(protected)
            assert st == 401, f"{protected} měl vrátit 401 bez přihlášení, vrátil {st}"

        for protected_post in ("/api/alias", "/api/bundles", "/api/ask", "/api/sync"):
            st, _, _ = request(protected_post, method="POST", body={})
            assert st == 401

        # 4. Přihlášení neplatným nebo nepovoleným tokenem
        st, _, _ = request("/api/session", method="POST", body={"id_token": "spatny"})
        assert st == 401

        st, _, _ = request("/api/session", method="POST", body={"id_token": "token-cizi"})
        assert st == 403

        # 5. Platné přihlášení nastaví podepsanou HttpOnly; Secure; SameSite=Lax cookie
        st, hdr, raw = request("/api/session", method="POST", body={"id_token": "token-anna"})
        assert st == 200
        assert json.loads(raw) == {"authenticated": True, "email": "anna@example.com"}
        set_cookie = hdr.get("Set-Cookie", "")
        assert "HttpOnly" in set_cookie
        assert "Secure" in set_cookie
        assert "SameSite=Lax" in set_cookie
        cookie_pair = set_cookie.split(";", 1)[0]

        # 6. Přihlášený přístup k záznamům, lokálním i lazy GCS obrázkům a .docx exportu
        st, _, raw = request("/api/records", cookie=cookie_pair)
        assert st == 200
        recs = {r["image"]: r for r in json.loads(raw)["records"]}
        assert recs["lokalni.jpg"]["photo_url"] == "../web_nahledy/lokalni.jpg"
        assert recs["vzdalena.jpg"]["photo_url"] == "../web_nahledy/vzdalena.jpg"

        st, _, img_local = request("/web_nahledy/lokalni.jpg", cookie=cookie_pair)
        assert st == 200
        assert len(img_local) > 100

        st, _, img_gcs = request("/web_nahledy/vzdalena.jpg", cookie=cookie_pair)
        assert st == 200
        assert img_gcs == b"\xff\xd8\xff\xe0GCSJPEG"

        st, _, docx_bytes = request("/api/export.docx", cookie=cookie_pair)
        assert st == 200
        assert docx_bytes.startswith(b"PK\x03\x04")

        # Bezpečnost: .env zůstává 403 i po přihlášení
        st, _, _ = request("/.env", cookie=cookie_pair)
        assert st == 403

        # 7. Uložení aliasu nahraje aliasy.json zpět do GCS
        st, _, raw = request(
            "/api/alias",
            method="POST",
            body={"entity_type": "person", "sources": ["Zeelandre"], "target": "Jacques de Zeelandre"},
            cookie=cookie_pair,
        )
        assert st == 200
        assert json.loads(raw)["gcs_synced"] is True
        assert "hotovo/aliasy.json" in fake_gcs_session.objects

        # 8. Denní limit na POST /api/ask (limit=2)
        st, _, raw = request("/api/ask", method="POST", body={"question": "Otázka 1"}, cookie=cookie_pair)
        assert st == 200
        assert json.loads(raw)["daily_limit"]["remaining"] == 1

        st, _, raw = request("/api/ask", method="POST", body={"question": "Otázka 2"}, cookie=cookie_pair)
        assert st == 200
        assert json.loads(raw)["daily_limit"]["remaining"] == 0

        st, _, raw = request("/api/ask", method="POST", body={"question": "Otázka 3"}, cookie=cookie_pair)
        assert st == 429
        assert "Denní limit" in json.loads(raw)["error"]
        assert len(ask_calls) == 2

        # 9. Odhlášení smaže cookie a přístup bez cookie je opět 401
        st, hdr, _ = request("/api/logout", method="POST", cookie=cookie_pair)
        assert st == 200
        assert "Max-Age=0" in hdr.get("Set-Cookie", "")

        st, _, _ = request("/api/records")
        assert st == 401

        # 10. Líně stažený náhled z GCS je uložený v lokální cache (inbox)
        assert (inbox / "vzdalena.jpg").read_bytes() == b"\xff\xd8\xff\xe0GCSJPEG"
    finally:
        server.shutdown()
        server.server_close()


def test_logout_failure_keeps_session_ui_consistent():
    import re
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node není k dispozici")

    template_path = Path(__file__).resolve().parent.parent / "sablony" / "prohlizec.html"
    html = template_path.read_text(encoding="utf-8")
    match = re.search(r"async function handleLogout\(\)\s*\{.*?\n\}", html, flags=re.S)
    assert match, "handleLogout nebyla v šabloně nalezena"
    fn_src = match.group(0)

    script = f"""
const assert = require("node:assert/strict");
{fn_src}

async function runCase(fetchImpl) {{
  const btn = {{ disabled: false }};
  const calls = {{ alerts: [], showAuth: [], signOut: 0 }};
  global.fetch = fetchImpl;
  global.$ = (id) => (id === "btn-logout" ? btn : null);
  global.window = {{ alert: (msg) => calls.alerts.push(msg) }};
  global.fbState = {{ fbAuth: {{}}, authMod: {{ signOut: async () => {{ calls.signOut += 1; }} }} }};
  global.showAuthScreen = (msg) => calls.showAuth.push(msg);
  await handleLogout();
  return {{ btnDisabled: btn.disabled, ...calls }};
}}

(async () => {{
  const failHttp = await runCase(async () => ({{ ok: false, status: 500 }}));
  assert.equal(failHttp.alerts.length, 1);
  assert.match(failHttp.alerts[0], /500/);
  assert.deepEqual(failHttp.showAuth, []);
  assert.equal(failHttp.signOut, 0);
  assert.equal(failHttp.btnDisabled, false);

  const failNet = await runCase(async () => {{ throw new Error("network down"); }});
  assert.equal(failNet.alerts.length, 1);
  assert.match(failNet.alerts[0], /network down/);
  assert.deepEqual(failNet.showAuth, []);
  assert.equal(failNet.signOut, 0);
  assert.equal(failNet.btnDisabled, false);

  const ok = await runCase(async () => ({{ ok: true, status: 200 }}));
  assert.deepEqual(ok.alerts, []);
  assert.deepEqual(ok.showAuth, [""]);
  assert.equal(ok.signOut, 1);
  assert.equal(ok.btnDisabled, false);
}})().catch((err) => {{ console.error(err); process.exit(1); }});
"""
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node selhal:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"

