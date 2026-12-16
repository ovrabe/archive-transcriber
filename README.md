# Archivní přepis

Automatický přepis a překlad fotografií archivních listin ze 17. století – španělština (procesal, humanistická kurzíva) a němčina (kurent).

Dva modely, každý na to, v čem je silný:

1. **Gemini** přečte rukopis a přepíše ho doslovně, nejistá místa označí `[?]`.
2. **Claude** přepis zkontroluje proti fotce, opraví chyby, rozepíše zkratky, přeloží do češtiny, vypíše sporná místa a krátký regest.

Výsledek je jeden Markdown soubor na fotku.

> **Upozornění:** jazykové modely umí „domyslet“ text, který na listině není. Výstup je pracovní pomůcka, ne edice. Jména, data a částky vždy ověřte proti originálu.

## Instalace

Potřebujete [uv](https://docs.astral.sh/uv/) (správce Pythonu) a API klíče pro [Gemini](https://aistudio.google.com) a [Claude](https://platform.claude.com).

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
cp .env.example .env    # doplňte klíče
```

## Použití

Fotky (JPG, PNG, WEBP, HEIC) dejte do složky `inbox/` a spusťte:

```bash
source .venv/bin/activate
python prepis.py --jazyk es --kontext "Sevilla, 1643, notářský zápis"
```

| Přepínač | Význam |
|---|---|
| `--jazyk es` / `de` / `auto` | španělština / němčina (kurent) / jazyk určí model sám |
| `--kontext "…"` | co o listině víte – místo, rok, typ, očekávaná jména; výrazně zlepšuje přepis |
| `--soubor nazev.jpg` | zpracovat jen jednu fotku |
| `--znovu` | přepsat i fotky, které už výsledek mají |
| `--jen-claude` | nevolat Gemini, použít jeho dřívější přepis |
| `--jen-gemini` | celou pipeline (přepis, kontrolu i entity) pustit jen přes Gemini API |
| `--usporny` | úspornější modely: `gemini-4-hydrogen` (`LOW`) + `claude-sonnet-5-5` (u `--jen-gemini` čistě Google `Hydrogen LOW` + `Flash` entity) |

Ke každé fotce vzniknou v `hotovo/` dva soubory: `<název fotky>.json` se všemi daty (přepis, překlad, regest, osoby, místa, data, částky, archivní a fyzické znaky, kvalita fotky – vždy s citací z přepisu) a `<název fotky>.md`, čitelná podoba téhož. Fotky, které už mají `.json`, se při dalším spuštění přeskakují.

Po zpracování se navíc automaticky aktualizuje souhrnná tabulka `hotovo/index.csv` i lokální HTML prohlížeč `hotovo/prohlizec.html` (obojí lze kdykoli znovu sestavit bez volání API přes `python rejstrik.py`, `python prohlizec.py`, `python prohlizec.py --web` pro spuštění jako lokální webovka v prohlížeči, `python export_md.py` pro obnovení `.md` souborů, nebo `python export_docx.py` pro export do Wordu `.docx`).

### Korpusová databáze, síť vztahů a časová osa

Ze všech zpracovaných `hotovo/*.json` lze jedním příkazem sestavit lokální SQLite databázi `hotovo/korpus.db` (s FTS5 fulltextem bez diakritiky, tabulkami entit, dat, částek a hran vztahů):

```bash
python vztahy.py               # levně doplní sémantické vztahy do starších hotovo/*.json přes ENTITY_MODEL (bez OCR)
python korpus.py               # sestaví / přestaví hotovo/korpus.db
python rag.py --jen-index      # inkrementálně spočítá embeddingy jen pro nové/změněné bloky
python prohlizec.py --web      # spustí lokální webové rozhraní s API nad korpus.db
```

Webové rozhraní `--web` nabízí čtyři pohledy:
- **Listiny** – čtení přepisů vedle fotky + FTS5 fulltextové vyhledávání bez diakritiky.
- **Síť vztahů** – interaktivní graf osob, míst a institucí se sémantickými predikáty na hranách (*„dluží 40 000 zl.“*, *„píše z“*), filtrem letopočtu, jazyka, typu vztahu i konkrétního predikátu, rozkliknutím hrany na listiny s přesnou citací a možností sloučit duplicitní varianty jmen do `hotovo/aliasy.json` (např. *Cardinal Dietrichstein* → *František z Ditrichštejna*).
- **Časová osa & částky** – chronologický přehled dat vydání i zmíněných dat a souhrny částek podle měny, osoby a místa.
- **Zeptej se archivu** – RAG chat nad korpusem (hybridní vyhledávání: FTS5 + vektorová podobnost přes Gemini Embedding API + související uzly z grafu). Model odpovídá výhradně z nalezených pasáží a vkládá klikací citace `[soubor.jpg:ř.X]`, které otevřou konkrétní listinu na daném řádku. Dotaz lze položit i z příkazové řádky přes `python rag.py --dotaz "Kdo psal z Vídně?"`.

Slovník `hotovo/aliasy.json` lze upravovat přímo z webu (tlačítko sloučení v síti vztahů) nebo ručně jako JSON (`{"person": {"staré jméno": "sjednocené jméno"}, "place": {...}, "organization": {...}}`); při dalším spuštění `python korpus.py` se aliasy automaticky promítnou do databáze.

Pro větší dávky (Gemini i Claude Batch API, sleva ~50 %) slouží dávkový běh:

```bash
python davka.py odeslat --jazyk es --jen-gemini --usporny   # čistě Google
python davka.py odeslat --jazyk de                          # Gemini přepis + Claude Opus/Haiku (pro kurent)
python davka.py stav
python davka.py pokracovat
```

Zpracování má tři volání: Gemini přepíše fotku, Claude Opus přepis zkontroluje proti fotce a přeloží, levný Claude Haiku pak z hotového textu vytáhne osoby, místa a data.

Každý výsledek uvádí spotřebu tokenů a cenu; vše se navíc zapisuje do `hotovo/naklady.csv` a na konci běhu se vypíše souhrn s odhadem pro 1000 stran. Ceník je v `naklady.py`.

Prompty jsou v `prompts/` a ladí se tam, ne v kódu. Modely se nastavují v `.env` (`GEMINI_MODEL`, `CLAUDE_MODEL`, `ENTITY_MODEL`).

## Testy

```bash
uv pip install --python .venv/bin/python -r requirements-dev.txt
pytest            # bez API, zdarma, pár sekund
pytest -m live    # skutečná API na umělých stránkách, stojí jednotky centů
```

Testy běží v dočasných složkách a skutečné `inbox/` a `hotovo/` nikdy nemění – hlídá to pojistka v `tests/conftest.py`.

## Kam odcházejí data

Každá fotka se posílá do Google (Gemini API) a do Anthropic (Claude API). Bezplatná úroveň Gemini API smí data použít ke zlepšování produktů Google – pro neveřejné fondy používejte placenou úroveň. Před nahráním snímků ověřte podmínky archivu, který je pořídil.

## Omezení

- Kvalita na skutečném rukopisu ze 17. století zatím není změřená; kurent bude těžší než španělština.
- Silnější modely Gemini nejsou na bezplatné úrovni dostupné.

## Licence

[MIT](LICENSE)
