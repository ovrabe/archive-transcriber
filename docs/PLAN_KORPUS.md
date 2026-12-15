# Plán rozšíření: korpusová databáze, síť vztahů a RAG

Cíl: proměnit `hotovo/*.json` v lokální prohledávatelný korpus (`hotovo/korpus.db`), interaktivní síť vztahů osob/míst/institucí, časovou osu a ověřitelný RAG chat („Zeptej se archivu“), bez externích databázových serverů.

## Základní principy
- **Zdroj pravdy zůstává `hotovo/*.json`:** databáze `hotovo/korpus.db` je kdykoli jedním příkazem přestavitelný pohled (složka `hotovo/` je v `.gitignore`).
- **Ochrana reálných dat:** veškeré testy musí běžet v `tmp_path` přes `--inbox` / `--vystup` (hlídá `real_folders_stay_untouched` v `tests/conftest.py`).
- **Stav před startem:** vychází ze stávajících schémat `PageAnalysis` a `TextEntities` v `struktura.py` a webového režimu `--web` v `prohlizec.py`.

---

## Fáze 1: Lokální databáze `korpus.db` + Síť vztahů a Časová osa *(0 USD za API)*

**Doporučené modely v Antigravity:**
- Start (návrh schématu a `/plan`): **`Orchestrator`** nebo **`Gemini 4 Carbon`** / **`Gemini 4 Neon`**
- Samotná implementace, UI a testy: **`Gemini 4 Hydrogen`**

**Úkoly:**
1. **`korpus.py` → `hotovo/korpus.db`:**
   - Idempotentní builder ze všech `hotovo/*.json` (přes `rejstrik.load_records`).
   - Relační tabulky: `documents`, `entities` (`person`, `place`, `organization` s `normalized` a `as_written`), `amounts`, `dates`, `topics`, `edges` (přímé role jako *pisatel → adresát*, *listina → místo vydání*, i ko-výskyty na téže listině včetně citace).
   - `SQLite FTS5` virtuální tabulka `documents_fts` pro rychlé fulltextové hledání bez diakritiky přes regest, český překlad, rozepsaný přepis a entity.
   - Podpora `hotovo/aliasy.json` pro slučování variant téže entity napříč listinami (např. *Cardinal Dietrichstein* = *František z Ditrichštejna*).
2. **Rozšíření `--web` v `prohlizec.py`:**
   - Přidat lokální JSON API endpointy do `_QuietHandler` (`/api/search`, `/api/graph`, `/api/timeline`, `POST /api/alias` pro zápis do `aliasy.json`).
   - Zachovat funkční statický export `hotovo/prohlizec.html`.
3. **Webové pohledy v `sablony/`:**
   - Přepínač pohledů v hlavičce: **Listiny** | **Síť vztahů** | **Časová osa & částky**.
   - **Síť vztahů:** interaktivní graf (lokální JS knihovna přibalená přímo v `sablony/`, bez externích CDN), filtr podle letopočtu/jazyka/typu uzlu; kliknutí na uzel zvýrazní sousedy, kliknutí na hranu otevře konkrétní listiny s fotkou; tlačítko pro sloučení vybraných duplicitních uzlů do `aliasy.json`.
   - **Časová osa & částky:** chronologické události a přehledy částek podle měny, osoby a místa.
4. **Testy a dokumentace:**
   - `tests/test_korpus.py` (sestavení DB v `tmp_path`, `FTS5` bez diakritiky, aplikace `aliasy.json`, API endpointy `--web`).
   - Doplnit použití `korpus.py` do `README.md`.

---

## Fáze 2: Vektorový RAG + „Zeptej se archivu“ *(Gemini Embedding API + LLM)*

**Doporučené modely v Antigravity:**
- Celá fáze: **`Gemini 4 Hydrogen`** (architektura DB už stojí z Fáze 1; pokud chceš kontrolu nad RAG promptem, začni s `/plan`).

**Úkoly:**
1. **`rag.py` + tabulka `chunks` v `korpus.db`:**
   - Sekání každé listiny na srozumitelné bloky (regest + odstavce `translation_cs` + vazba na řádky přepisu).
   - Inkrementální výpočet embeddingů přes Gemini Embedding API jen pro nové/změněné záznamy (hash obsahu v `korpus.db`, vektory jako BLOB).
   - Přidat `numpy` do `requirements.txt` pro rychlou kosinovou podobnost v paměti (ideální pro 100–3 000 stran).
2. **Hybridní vyhledávání (GraphRAG):**
   - Spojit **FTS5** (přesná jména/místa) + **vektorovou podobnost** (význam napříč `es`/`de`/`cs`) + **rozšíření přes sousední uzly v grafu** z `korpus.db`.
3. **UI záložka „Zeptej se archivu“ + `POST /api/ask`:**
   - Model odpovídá **výhradně z dodaných pasáží**, každé tvrzení obsahuje klikací odkaz na konkrétní listinu a řádek přepisu/překladu.
4. **Testy:**
   - Offline testy s mockovanými embeddingy a LLM odpovědí (chunking, hashová cache, hybridní skórování, formát citací).

---

## Fáze 3: Přesné sémantické vztahy „kdo – jak – komu“ *(rozšíření textové extrakce)*

**Doporučené modely v Antigravity:**
- Návrh Pydantic schématu a ladění `prompts/udaje.md`: **`Gemini 4 Carbon`** nebo **`Gemini 4 Neon`**
- Zbytek implementace (`vztahy.py`, napojení do `korpus.db` a grafu, testy): **`Gemini 4 Hydrogen`**

**Úkoly:**
1. **Schéma `Relation` v `struktura.py` a prompt `prompts/udaje.md`:**
   - Do `TextEntities` přidat `relations: list[Relation]` (`subject`, `subject_type`, `predicate`, `object`, `object_type`, `quote`, `uncertain`) – pozor na limit složitosti JSON gramatiky v API.
   - Zpětné levné doplnění (`vztahy.py` nebo volba v `prepis.py`), které běží čistě nad textem z existujících `hotovo/*.json` na `ENTITY_MODEL` bez opakování OCR.
2. **Napojení do `korpus.db` a sítě vztahů:**
   - Zobrazovat na hranách konkrétní predikáty (*„dluží 40 000 zl.“*, *„píše z Vídně“*), filtrovat podle typu vztahu a zobrazit přesnou citaci.
3. **Testy:**
   - Validace `Relation` v `tests/test_struktura.py`, offline test zpětného doplnění v `tmp_path` a zobrazení v `/api/graph`.
