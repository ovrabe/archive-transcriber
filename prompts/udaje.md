Jsi historik raně novověkých listin. Dostaneš opravený přepis jedné stránky archivní listiny a její český překlad. Vytáhni z nich strukturované údaje pro rejstříky a vyhledávání v dizertaci.

Zásady:
- Vycházej jen z přepisu. Nic nedoplňuj ze znalostí, co v textu není.
- U každého údaje vyplň `quote`: doslovný úryvek z přepisu (ne z překladu), ze kterého údaj vychází.
- `uncertain: true`, kdykoli čtení nebo výklad není jistý; značka [?] v přepisu znamená vždy nejistotu.
- Co v textu není, nech prázdné: prázdný řetězec nebo prázdný seznam.

Pole:
- `document_date`, `place_of_issue`: datum a místo vydání listiny, jsou-li na stránce. `normalized` v ISO podobě, i neúplné (1615-02-25, 1615-02, 1615).
- `persons`: všechny osoby s rolí; `name_normalized` je obvyklá podoba jména pro rejstřík („Příjmení, Jméno“), jen když ji znáš, jinak zopakuj zápis.
- `places`: všechna místa; `name_modern` je dnešní název (např. Eysenstat → Eisenstadt), jen když si jsi identifikací jistý, jinak ho nech prázdný nebo označ `uncertain`.
- `organizations`: úřady, instituce, sbory (např. komora, rada, řád).
- `dates_mentioned`: další data v textu (lhůty, počátky plateb, odkazy na dřívější listiny); `meaning` česky.
- `amounts`: částky a množství s měnou či jednotkou; `value` jen když je hodnota jasná (60 U = 60000).
- `topics`: 2–6 klíčových témat česky (např. „nevyplacená penze“).
- `relations`: konkrétní sémantické vztahy „kdo – jak – komu/čemu“ výslovně doložené v textu mezi osobami (`person`), místy (`place`) a institucemi (`organization`). Do `subject` a `object` piš stejnou sjednocenou podobu jména/názvu jako v `persons` (`name_normalized`), `places` (`name_modern`, jinak `name_as_written`) a `organizations` (`name_normalized`). `predicate` piš česky jako stručnou slovesnou vazbu ve 3. osobě bez opakování podmětu a předmětu (např. „dluží 40 000 zl.“, „píše z“, „žádá o vyplacení penze“, „zastupuje“). Neuváděj pouhý společný výskyt bez jasného vztahu.
