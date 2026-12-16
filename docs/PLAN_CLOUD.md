# Plán nasazení: soukromý web pro manželku a veřejné demo (Google Cloud Run)

Cíl: bezpečně zpřístupnit webové rozhraní (`prohlizec.py --web`) pro práci z druhého Macu (nejdřív lokálně/Tailscale, následně 24/7 na Google Cloud Run + Firebase Auth s náklady ~0 Kč) a zároveň připravit veřejnou demo verzi bez archivních fotografií pro portfolio.

## Zásady
- **Žádné reálné fotky ani archivní texty v Gitu, Docker image ani v `DEMO=1`:** `.dockerignore` a `.gitignore` chrání `inbox/`, `hotovo/`, `ground_truth/` a `.env`.
- **10–20+ GB originálů zůstává na soukromém Google Disku:** do Google Cloud Storage (limit 5 GB *Always Free*) se nahrávají jen webové náhledy (`2000 px`, cca 0,5–1,5 GB) a `hotovo/` (`korpus.db`, `*.json`, `aliasy.json`).
- **Bezpečnost bez placeného Load Balanceru:** místo GCP IAP (~18–20 USD/měs.) se používá Firebase Google Sign-In + whitelist povolených e-mailů (`ALLOWED_EMAILS`) + podepsaná `HttpOnly` cookie (aby fungovaly i `<img>` požadavky na fotky a stažení `.docx`).

---

## Krok A (Session 1): Bezpečný lokální web + export do Wordu z UI

**Model:** `Gemini 4 Hydrogen`

**Úkoly:**
1. V `prohlizec.py` zamknout `_QuietHandler.do_GET()` tak, aby staticky servíroval výhradně soubory uvnitř `--vystup` (`hotovo/`) a `--inbox` (`inbox/`). Vše mimo ně (`.env`, `.git`, `*.py`, `docs/`) i path traversal (`..`) musí vracet `403`/`404`.
2. Přidat přepínač `--host` (výchozí `"127.0.0.1"`, pro Tailscale/LAN `--host 0.0.0.0`).
3. Přidat endpoint `GET /api/export.docx` (celý korpus nebo `?image=...` pro jednu listinu přes `export_docx.py`) a tlačítko **Export Word (`.docx`)** do `sablony/prohlizec.html`.
4. Přidat testy do `tests/test_prohlizec.py` (odmítnutí `/.env`, `..`, stažení `.docx`), ověřit `pytest` a živé UI přes subagenta `browser`.

---

## Krok B1 (Session 2): Webové náhledy (≤ 5 GB), bezpečná synchronizace a `Dockerfile`

**Modely:** Start s `/plan` na `Orchestrator` (nebo `Gemini 4 Carbon` / `Neon`), implementace a testy na `Gemini 4 Hydrogen`.

**Zadání pro nový chat:**
```text
/plan Přečti si docs/PLAN_CLOUD.md (Krok B1), modely.py, korpus.py, rag.py a prohlizec.py.

Implementuj Krok B1 podle plánu:
1. Vytvoř nahledy.py: ze složky originálů (--inbox) inkrementálně vytvoří webové JPEG náhledy (max delší hrana 2000 px pomocí modely.resize_to_jpeg, podpora i HEIC) do cílové složky (např. web_nahledy/), aby celkový objem zůstal pod 5 GB Always Free v GCS.
2. Vytvoř nasad_data.py (nebo synchronizační skript): před nahráním nových dat do GCS nejprve stáhne aktuální aliasy.json z GCS, sloučí ho s lokálním hotovo/aliasy.json (bez přepsání manželčiných úprav v UI), přestaví korpus.db (korpus.py + rag.py --jen-index) a teprve pak bezpečně nahraje aktualizovaný stav.
3. Připrav Dockerfile (python:3.12-slim + requirements.txt, spouští prohlizec.py --web --host 0.0.0.0 --port $PORT --neotvirej) a .dockerignore (striktně vyloučí inbox/, hotovo/, ground_truth/, .env, .git/, .venv/).
4. Přidej offline testy pro nahledy.py a logiku slučování aliasů (v tmp_path) a ověř celý pytest.
```

---

## Krok B2 (Session 3): Firebase Auth (Google Sign-In) + nasazení soukromého Cloud Run

**Modely:** Návrh `auth.py`, session cookie a bezpečnostní kontrola s `/plan` (nebo `/grill-me`) na `Gemini 4 Carbon` / `Neon`, úpravy UI a `docs/NASAZENI.md` na `Gemini 4 Hydrogen`. Po nasazení použij `/learn` pro uložení nasazovacího postupu.

**Zadání pro nový chat:**
```text
/plan Přečti si docs/PLAN_CLOUD.md (Krok B2), prohlizec.py, sablony/prohlizec.html a Dockerfile.

Implementuj Krok B2 podle plánu:
1. Vytvoř auth.py a napoj ho do prohlizec.py:
   - Přepínání přes env proměnné AUTH_MODE=none|firebase, FIREBASE_PROJECT_ID, ALLOWED_EMAILS, SESSION_SECRET.
   - Při AUTH_MODE=firebase ověří POST /api/session Firebase ID token proti povoleným e-mailům a nastaví podepsanou HttpOnly; Secure; SameSite=Lax cookie (aby fungovaly i <img> obrázky, /api/* a /api/export.docx). Nepřihlášený požadavek vrací 401.
2. Do sablony/prohlizec.html přidej čistou přihlašovací obrazovku „Přihlásit se účtem Google“ (aktivuje se jen při AUTH_MODE=firebase / 401; lokálně bez auth zůstává vše beze změny).
3. Připrav podporu načtení/synchronizace dat z GCS bucketu (podle env např. GCS_BUCKET) a denní limit pro POST /api/ask.
4. Napiš kuchařku docs/NASAZENI.md (vytvoření GCS bucketu, Firebase projektu, Cloud Run deploy a gcloud storage rsync), přidej offline testy pro auth.py a ověř UI pomocí subagenta browser.
```

---

## Krok B3 (Session 4): Veřejná portfolio verze (`DEMO=1`) + aktualizace GitHubu

**Model:** `Gemini 4 Hydrogen` (volitelně `Carbon` pro návrh smyšlené kauzy ze 17. století a SVG „rukopisů“).

**Zadání pro nový chat:**
```text
Přečti si docs/PLAN_CLOUD.md (Krok B3), scripts/build_infographics.py, sablony/prohlizec.html a README.md.

Implementuj Krok B3 podle plánu:
1. Vytvoř scripts/build_demo.py, který vygeneruje kompletní smyšlený archivní korpus 6–8 propojených listin ze 17. století (španělština, němčina, čeština) s vektorovými SVG náhledy místo reálných fotografií, sestaví demo korpus.db a předpočítané ukázkové RAG odpovědi.
2. Přidej režim DEMO=1 do prohlizec.py a sablony/prohlizec.html: bez přihlášení, úpravy aliasů neukládá na disk (jen v paměti relace), horní banner „Veřejné demo se smyšlenými daty“ a rate-limit / předpočítané dotazy v „Zeptej se archivu“.
3. Ověř kompletní průchod dema v prohlížeči přes subagenta browser (Listiny, Síť vztahů, Časová osa, Zeptej se archivu, stažení .docx) a potvrď, že v demu není jediná skutečná fotka ani archivní text.
4. Aktualizuj README.md a SVG schéma architektury o veřejný odkaz na demo a cloudovou architekturu, projdi celý pytest.
```
