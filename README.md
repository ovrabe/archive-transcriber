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

Fotky (JPG, PNG, WEBP) dejte do složky `inbox/` a spusťte:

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

Výsledky jsou v `hotovo/<název fotky>.md`. Už zpracované fotky se při dalším spuštění přeskakují.

Každý výsledek uvádí spotřebu tokenů a cenu; vše se navíc zapisuje do `hotovo/naklady.csv` a na konci běhu se vypíše souhrn s odhadem pro 1000 stran. Ceník je v `naklady.py`.

Prompty jsou v `prompts/` a ladí se tam, ne v kódu. Modely se nastavují v `.env` (`GEMINI_MODEL`, `CLAUDE_MODEL`).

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
- HEIC fotky z iPhonu zatím nejsou podporované – exportujte je jako JPG.
- Silnější modely Gemini nejsou na bezplatné úrovni dostupné.

## Licence

[MIT](LICENSE)
