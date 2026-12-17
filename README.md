![Archivní přepis: ze 17. století do databáze a sítě vztahů. Smyšlená ukázka bez archivních fotografií.](assets/hero.png)

Automatický přepis, překlad a indexace fotografií archivních listin ze 17. století – španělština (*procesal*, humanistická kurzíva) a němčina (*kurent*). Dva modely kontrolují jeden druhého, výsledky se ukládají lokálně do JSONu i SQLite korpusu (`korpus.db`) a v prohlížeči máte rovnou interaktivní **síť vztahů**, **časovou osu** a **GraphRAG chat s citacemi**.

> **Živé veřejné demo (smyšlený korpus bez archivních fotek):** https://archivni-listiny-demo-921742471096.europe-west3.run.app

> **English:** An archival transcription and research pipeline for 17th-century Spanish and German manuscripts. Gemini transcribes high-resolution photos, Claude verifies against the image, expands abbreviations, translates into Czech and extracts structured entities and relations. Everything is stored locally in JSON and a rebuildable SQLite database (`korpus.db`) with FTS5 full-text search, embeddings, an interactive relationship graph, timeline, Word export (`.docx`) and citation-grounded RAG Q&A (`--web`). **Live public demo (synthetic SVG corpus, no archival photos):** https://archivni-listiny-demo-921742471096.europe-west3.run.app

> **Upozornění:** jazykové modely umí „domyslet“ text, který na listině není. Výstup je pracovní pomůcka, ne edice – jména, data a částky vždy ověřte proti originálu.

## Co nástroj řeší

| Úkon | Ruční práce | S nástrojem |
|---|---|---|
| Prvotní čtení rukopisu | pomalé luštění znak po znaku | doslovný přepis s označením nejistých míst `[?]` + rozepsání zkratek |
| Kontrola a překlad | ruční poznámky bokem | kontrola proti fotce, český překlad, regest a tabulka sporných míst |
| Hledání jmen, míst a částek | listování složkou po souboru | lokální SQLite `korpus.db` (FTS5 bez diakritiky + aliasy variant jmen) |
| Souvislosti mezi listinami | ruční kartotéka | interaktivní síť vztahů „kdo – jak – komu“, časová osa a GraphRAG dotazy |
| Předání k další práci | ruční přepis do dokumentu | čitelný Markdown, rejstřík `index.csv`, prohlížeč `--web` i Word (`.docx`) |

## Jak to funguje

![Čtyři kroky: 1 Přepis, 2 Kontrola a překlad, 3 Korpus a vztahy, 4 Síť, RAG a export.](assets/jak-funguje.png)

1. **Gemini** přečte fotografii v plném rozlišení (`MEDIA_RESOLUTION_HIGH`) a nejistá místa označí `[?]`.
2. **Claude** přepis ověří proti fotce, rozepíše zkratky, přeloží text do češtiny, vytvoří regest a vypíše sporná místa (`PageAnalysis`).
3. **Extrakce entit a vztahů** (`ENTITY_MODEL`, výchozí Haiku) nad čistým textem vytáhne osoby, místa, instituce, data, částky, témata a směrované vztahy s citací (`TextEntities`).
4. **Lokální korpus a rozhraní** uloží výstupy do `hotovo/*.json` a `.md`, sestaví SQLite databázi `hotovo/korpus.db`, spočítá embeddingy a zobrazí je ve webovém rozhraní `--web`.

## Korpus, síť vztahů a GraphRAG (`--web`)

![Ukázka sítě vztahů a dotazu Zeptej se archivu nad smyšleným příkladem bez archivních fotek.](assets/ukazka-graf-rag.png)

Webové rozhraní spuštěné přes `python prohlizec.py --web` nabízí čtyři pohledy nad `hotovo/korpus.db`:

- **Listiny** – čtení přepisu a překladu přímo vedle otočitelné/přiblížitelné fotky, číslování řádků, tlačítko *Kopírovat*, počítadlo `[?]`, proklik ze sporných míst na řádek a FTS5 fulltextové vyhledávání bez diakritiky.
- **Síť vztahů** – interaktivní graf osob, míst a institucí se sémantickými predikáty na hranách (*„dluží 250 zl.“*, *„píše z“*), filtrem letopočtu, jazyka, typu vztahu i konkrétního predikátu, rozkliknutím hrany na listiny s citací a sloučením duplicitních jmen do `hotovo/aliasy.json`.
- **Časová osa & částky** – chronologický přehled dat vydání i zmíněných dat a souhrny částek podle měny, osoby a místa.
- **Zeptej se archivu** – hybridní GraphRAG chat (FTS5 + vektorová podobnost přes Gemini Embedding API + sousední uzly v grafu). Model odpovídá výhradně z nalezených pasáží a přidává klikací citace `[soubor.jpg:ř.X]`.

Ukázku výstupního formátu nad čistě smyšlenou listinou (bez jakýchkoli archivních fotografií či skutečných jmen) najdeš v [examples/ukazka-vystupu.md](examples/ukazka-vystupu.md).

### Veřejné demo (`DEMO=1`) a cloudové nasazení

- **Lokální i veřejné portfolio demo (`DEMO=1`):** živá ukázka běží na https://archivni-listiny-demo-921742471096.europe-west3.run.app (Google Cloud Run). Repozitář obsahuje čistě smyšlený 7listinný korpus ze 17. století (španělština, němčina, čeština) s vektorovými SVG náhledy místo fotografií v [`demo/`](demo/) (generuje [`scripts/build_demo.py`](scripts/build_demo.py)). Lokálně ho spustíte bez API klíčů a bez přihlášení příkazem `DEMO=1 python prohlizec.py --web` (úpravy aliasů drží jen v paměti relace a v *Zeptej se archivu* nabízí předpočítané dotazy s rate-limitem).
- **Soukromý cloud (Google Cloud Run + Firebase Auth):** kompletní postup nasazení soukromého archivu na Cloud Run s Google Sign-In (`auth.py`), whitelistovanými e-maily (`ALLOWED_EMAILS`), podepsanou `HttpOnly` cookie, inkrementálními 2000px náhledy (`nahledy.py`) a synchronizací do GCS (`nasad_data.py`, `gcs_store.py`) najdete v [docs/NASAZENI.md](docs/NASAZENI.md). Public demo na Cloud Run lze nasadit ze stejného `Dockerfile` s proměnnou prostředí `DEMO=1`.

## Architektura

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/architecture-dark.svg">
  <img alt="Schéma architektury Archivní přepis: lokální fotky v inbox/, zpracování přes Gemini a Claude API, lokální hotovo/ s korpus.db a webový prohlížeč či export do Wordu." src="docs/architecture-light.svg">
</picture>

## Ochrana dat a bezpečnostní pojistky

| Pravidlo | Jak je hlídané |
|---|---|
| Fotky, výstupy, DB i vlastní přepisy nejdou do Gitu | `.gitignore` (`inbox/*`, `hotovo/*`, `ground_truth/*`) |
| API klíče zůstávají mimo repozitář | `.env` je v `.gitignore`, v Gitu je jen šablona `.env.example` |
| Testy nesmí sáhnout na reálné složky | pojistka `real_folders_stay_untouched` v `tests/conftest.py` (běží jen nad `tmp_path`) |
| Citlivé archivní fondy mimo bezplatné trénování | pro neveřejné fondy používejte placenou úroveň API (viz níže) |

> **Kam odcházejí data:** Každá fotka se posílá do Google (Gemini API) a podle zvoleného režimu i do Anthropic (Claude API). Bezplatná úroveň Gemini API smí data použít ke zlepšování produktů Google – pro neveřejné fondy používejte placenou úroveň. Před nahráním snímků vždy ověřte podmínky archivu, který je pořídil.

## Instalace a spuštění

Potřebujete Python 3.12 ([uv](https://docs.astral.sh/uv/)) a API klíče pro [Gemini](https://aistudio.google.com) a případně [Anthropic Claude](https://platform.claude.com).

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp .env.example .env    # doplňte GEMINI_API_KEY (a případně ANTHROPIC_API_KEY)
```

Fotky (`JPG`, `PNG`, `WEBP`, `HEIC`) dejte do `inbox/` a spusťte:

```bash
source .venv/bin/activate
python prepis.py --jazyk es --kontext "Sevilla, 1643, notářský zápis"
```

| Přepínač (`prepis.py`) | Význam |
|---|---|
| `--jazyk es` / `de` / `auto` | španělština / němčina (kurent) / jazyk určí model sám |
| `--kontext "…"` | co o listině víte – místo, rok, typ, očekávaná jména; výrazně zlepšuje přepis |
| `--soubor nazev.jpg` | zpracovat jen jednu fotku |
| `--znovu` | přepsat i fotky, které už výsledek mají |
| `--jen-claude` | nevolat Gemini, použít jeho dřívější přepis |
| `--jen-gemini` | celou pipeline (přepis, kontrolu i entity) pustit jen přes Gemini API |
| `--jen-prepis` | jen transliterace a rozpis zkratek – bez překladu, regestu a extrakce entit (funguje i v `davka.py` a `porovnej.py`) |
| `--usporny` | úspornější modely: `gemini-4-hydrogen` (`LOW`) + `claude-sonnet-5-5` (u `--jen-gemini` čistě Google `Hydrogen LOW` + `Flash` entity) |

### Práce s korpusem, RAG a exporty

```bash
python vztahy.py               # levně doplní sémantické vztahy do starších hotovo/*.json přes ENTITY_MODEL (bez OCR)
python korpus.py               # sestaví / přestaví hotovo/korpus.db (včetně aplikace hotovo/aliasy.json)
python rag.py --jen-index      # inkrementálně spočítá embeddingy jen pro nové nebo změněné bloky
python rag.py --dotaz "Kdo psal z Vídně?"   # přímý GraphRAG dotaz z terminálu
python prohlizec.py --web      # spustí lokální webové rozhraní s JSON API nad korpus.db
python export_docx.py          # vyexportuje záznamy chronologicky do Wordu (hotovo/archivni_listiny.docx)
```

### Dávkový režim a náklady (−50 % ceny API)

Pro větší dávky slouží `davka.py` přes Gemini Batch API a Anthropic Message Batches (50% sleva):

```bash
python davka.py odeslat --jazyk es --jen-gemini --usporny   # čistě Google
python davka.py odeslat --jazyk de                          # Gemini přepis + Claude Opus/Haiku (pro kurent)
python davka.py stav
python davka.py pokracovat
```

- Při živém ověření na španělském účetním výkazu v čistě Google úsporném režimu (`--jen-gemini --usporny`) vyšla 1 strana na **~0,0325 USD v dávce** (odhad **33 USD za 1 000 stran**) oproti **0,0589 USD** při přímém volání.
- Spotřeba tokenů a cena každé strany se průběžně ukládají do `hotovo/naklady.csv` (ceník je v `naklady.py`). Modely i prompty se konfigurují v `.env` a v `prompts/*.md`.

## Testy

```bash
uv pip install --python .venv/bin/python -r requirements-dev.txt
pytest            # offline testy, zdarma, bez API
pytest -m live    # skutečná API na umělých stránkách (jen na výslovné spuštění)
```

## Přehled repozitáře

| Cesta | Účel |
|---|---|
| `prepis.py`, `modely.py`, `struktura.py` | hlavní pipeline, volání API, zmenšení pro Claude a Pydantic schémata |
| `davka.py`, `naklady.py` | dávkové zpracování (Gemini + Anthropic Batch API) a sledování nákladů |
| `vztahy.py`, `korpus.py`, `rag.py` | zpětné vztahy, SQLite korpus s FTS5 a grafem, inkrementální embeddingy a GraphRAG |
| `prohlizec.py`, `sablony/` | statický HTML prohlížeč a `--web` server (Listiny, Síť, Časová osa, RAG, `DEMO=1`) |
| `auth.py`, `gcs_store.py`, `nahledy.py`, `nasad_data.py` | Firebase Auth, GCS úložiště, 2000px webové náhledy a synchronizace do cloudu |
| `export_docx.py`, `export_md.py`, `rejstrik.py` | export do Wordu (`.docx`), obnova `.md` a chronologický rejstřík `index.csv` |
| `vyhodnot.py`, `porovnej.py` | měření přesnosti přepisů proti `ground_truth/` (CER, WER, řádky) a benchmark kombinací modelů |
| `prompts/*.md` | systémové prompty pro přepis, kontrolu, entity/vztahy a RAG odpovědi |
| `scripts/`, `demo/` | generátory infografik/SVG schémat a smyšlený demo korpus (`DEMO=1`) |
| `examples/ukazka-vystupu.md` | smyšlený ukázkový výstup bez archivních fotografií |
| `tests/` | offline i live testy s izolací reálných složek |

## Omezení

- Kvalita na rozsáhlejším souboru skutečných rukopisů ze 17. století (zejména německého kurentu) se teprve bude měřit proti ručním kontrolním přepisům v `ground_truth/`.
- Silnější modely Gemini (`gemini-4-carbon`) nejsou na bezplatné úrovni API dostupné.

## Licence

[MIT](LICENSE)
