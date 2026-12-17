# Plán dalších kroků: kvalita přepisů, `--jen-prepis`, ostrý provoz a rozšíření

Tento dokument shrnuje zbývající okruhy rozvoje po dokončení Fází 1–3 (`korpus.db`, síť vztahů, GraphRAG) i cloudového nasazení (`archivni-listiny` + veřejné `DEMO=1`). Každý okruh má vlastní připravený dedikovaný chat.

---

## Okruh 1: Měření kvality proti `ground_truth/` a ladění kurentu (`--jazyk de`)

- **Modely:** Start s `/plan` na **`Orchestrator`** nebo **`Gemini 4 Carbon` / `Neon`** (návrh metrik a porovnávacího protokolu), samotný skript `vyhodnot.py` a testy na **`Gemini 4 Hydrogen`**.
- **Rozsah:**
  1. Vytvořit `vyhodnot.py` pro měření přesnosti přepisů z `--vystup` (`*.json` / `*.md`) proti ručně opraveným přepisům v `ground_truth/` (CER, WER, srovnání řádek po řádku a normalizovaná transliterace bez vlivu okrajového formátování).
  2. Přidat offline testy `tests/test_vyhodnot.py` v `tmp_path`.
  3. Až budou k dispozici první opravené texty od manželky v `ground_truth/`, porovnat kombinace modelů (`--jen-gemini --usporny` vs. hybridní Gemini + Claude) na španělštině i německém kurentu (`--jazyk de`) a cíleně doladit `prompts/prepis.md` a `prompts/kontrola_preklad.md`.

**Zadání pro nový chat:**
```text
/plan Přečti si docs/PLAN_DALSI_KROKY.md (Okruh 1), GEMINI.md, prompts/prepis.md, prompts/kontrola_preklad.md a prepis.py.

Implementuj první část Okruhu 1 (bez volání placených API bez mého potvrzení):
1. Navrhni a vytvoř skript vyhodnot.py, který porovná opravený i surový přepis z --vystup (*.json) proti referenčním přepisům v --ground-truth (výchozí ground_truth/): spočítá CER, WER, přesnost řádek po řádku (i po normalizaci mezer/interpunkce pro čistou transliteraci) a vypíše přehledný rozpis odchylek.
2. Přidej offline testy do tests/test_vyhodnot.py (pouze v tmp_path, bez zásahu do skutečných složek) a projdi celý pytest.
3. Připrav jasný postup, jak mám vložit první revidované texty do ground_truth/ a jak následně otestujeme německý kurent (--jazyk de) a porovnáme modely.
```

---

## Okruh 2: Rozhodnutí a integrace režimu `--jen-prepis` (`wip/jen-prepis`)

- **Modely:** **`Gemini 4 Hydrogen`** (případně **`Orchestrator`**, pokud bude potřeba řešit konflikty nad aktuálním `main`).
- **Rozsah:**
  - Lokální větev `wip/jen-prepis` (`99f20c7`) vznikla před Fázemi 1–3 (`korpus.db`, `rag.py`) i před cloudovými kroky (`auth.py`, `DEMO=1`).
  - Po konzultaci s manželkou rozhodnout: buď větev čistě přenést nad aktuální `main` (včetně sladění s `davka.py`, `korpus.py`, `export_docx.py`, `sablony/prohlizec.html`, `tests/test_jen_prepis.py`), nebo ji po potvrzení odstranit.

**Zadání pro nový chat:**
```text
Přečti si docs/PLAN_DALSI_KROKY.md (Okruh 2), GEMINI.md a zkontroluj obsah zaparkované větve přes `git show --stat wip/jen-prepis` a `git diff main...wip/jen-prepis`.

Nejdřív mi srozumitelně shrň, co přesně větev wip/jen-prepis přináší a v čem by případně kolidovala s aktuálním main (davka.py, korpus.py, export_docx.py, prohlizec.html), a zeptej se mě, jestli ji po konzultaci s manželkou chceme přenést na main, nebo zrušit. Bez mého potvrzení větev nemaž ani nemerguj.
```

---

## Okruh 3: Ostrý provoz s manželkou, dávkové zpracování a UX zpětná vazba

- **Modely:** **`Gemini 4 Hydrogen`** (využívá existující lokální skill `cloud-nasazeni`).
- **Rozsah:**
  1. Dávkové zpracování větší sady fotografií přes `davka.py` + `vztahy.py` a nahrání přes `nasad_data.py` do soukromé Cloud Run služby.
  2. Ověření Google přihlášení manželky na jejím MacBooku Air, kontrola práce s aliasy a exportu `.docx`.
  3. Zapracování konkrétních UX vylepšení ze reálného používání (např. drobná oprava přepisu či poznámka v UI, filtry) a případné doplnění `/learn` pro opakované přepisovací workflow.

**Zadání pro nový chat:**
```text
Přečti si docs/PLAN_DALSI_KROKY.md (Okruh 3), GEMINI.md, davka.py, nasad_data.py a aktivuj skill cloud-nasazeni.

Pomoz mi s ostrým provozem:
1. Zkontroluj stav složek inbox/, hotovo/ a web_nahledy/ (jen read-only přehled, žádné úpravy ani spouštění placených API bez potvrzení).
2. Navrhni bezpečný postup dávkového zpracování nových fotek (davka.py + vztahy.py + nasad_data.py --dry-run) a synchronizace do soukromého Cloud Runu.
3. Jakmile napíšu konkrétní postřehy manželky z používání webu na jejím MacBooku Air, zapracuj je do prohlizec.py / sablony/prohlizec.html a ověř testy i v prohlížeči.
```

---

## Okruh 4: Vícestránkové listiny a volitelné napojení originálů z Google Disku

- **Modely:** Start s `/plan` na **`Gemini 4 Carbon` / `Neon`** (návrh datového modelu svazků a případné Drive integrace), implementace a testy na **`Gemini 4 Hydrogen`**.
- **Rozsah:**
  1. Využít pole `continuity` (`začátek`, `pokračování`, `konec` v `struktura.py`) pro seskupení vícestránkových listin do jednoho logického celku v `korpus.db`, webovém prohlížeči i Word exportu (`export_docx.py`).
  2. Volitelně (pokud webové náhledy v `web_nahledy/` přerostou 5 GB nebo bude potřeba plný zoom originálů v cloudu) přidat čtení originálů přímo z Google Disku přes Service Account.

**Zadání pro nový chat:**
```text
/plan Přečti si docs/PLAN_DALSI_KROKY.md (Okruh 4), struktura.py, korpus.py, prohlizec.py a export_docx.py.

Navrhni čisté řešení bez rozbití stávajících JSON záznamů v hotovo/:
1. Jak v korpus.db, webovém prohlížeči (--web) i export_docx.py logicky seskupovat vícestránkové listiny podle continuity / ručního propojení stran do jednoho dokumentu/svazku.
2. Jak volitelně napojit čtení originálních fotografií ze sdílené složky na Google Disku přes Service Account v gcs_store.py / novém modulu (pro případ, že 2000px web_nahledy přerostou limit nebo nestačí na detaily).

Nejprve předlož návrh k odsouhlasení.
```
