# Prompty i umiejętności Alfreda

Jedno miejsce na teksty, które Alfred wysyła modelom: prompty systemowe, wspólne fragmenty promptów i umiejętności (*skills*), czyli zadania z poleceniem, opisem wejścia i formatem wyniku. Orkiestrator i agenci (DESIGN.md, pkt 3.3.A i 3.3.M) biorą je stąd, a nie z kodu, więc zmiana promptu nie wymaga zmiany programu.

## Układ

| Katalog lub plik | Co zawiera |
| :--- | :--- |
| [system/](system/) | prompty systemowe: [local-voice](system/local-voice.md) (odpowiedzi głosowe modelu lokalnego), [local-tasks](system/local-tasks.md) (zadania w tle na modelach lokalnych), [gemini-voice](system/gemini-voice.md) (odpowiedzi głosowe Gemini) |
| [fragments/](fragments/) | wspólne części promptów: [turn-context](fragments/turn-context.md) (ostatnia wiadomość z faktami do pytania i sytuacją w domu), [untrusted-data](fragments/untrusted-data.md) (blok danych z zewnątrz) |
| [skills/](skills/) | umiejętności pogrupowane katalogami według agenta (`skills/<agent>/<skill>/`): `SKILL.md`, dla wyniku w JSON także `schema.json`, dla krótkiej odpowiedzi gramatyka `grammar.gbnf` |
| [validate.py](validate.py) | sprawdza format wszystkich plików i unikalność nazw skilli między agentami: `python3 prompts/validate.py` |
| [loader.py](loader.py) | wczytuje prompty i umiejętności (obsługuje `load_skill("house-control")` oraz `load_skill("home_ops/house-control")`, a także `list_skills_by_agent()`) i wypełnia miejsca `{{nazwa}}` |

## Umiejętności według agentów (19 skilli, 8 agentów)

| Agent | Umiejętność | Docelowy model (3+1-modelowy) | Wynik | Stan |
| :--- | :--- | :--- | :--- | :--- |
| **`concierge`** *(ścieżka live < 2 s)* | [gemini-voice-answer](skills/concierge/gemini-voice-answer/SKILL.md) — zwięzła odpowiedź głosowa Gemini (ogólna / hybrydowa) | Gemini API (`gemini-3.1-flash-lite`) | tekst na głos | `tested` (×3, 93/93) |
| **`concierge`** | [mediator-fact-check](skills/concierge/mediator-fact-check/SKILL.md) — bezstronny mediator i fact-checker w sporach (U6) | Gemini API (`gemini-3.1-flash-lite`) | JSON | `tested` (×3, 90/90) |
| **`concierge`** | [web-research-brief](skills/concierge/web-research-brief/SKILL.md) — porównania, plany i rekomendacje (głos + Signal) | Gemini API (`gemini-3.1-flash-lite`) | JSON | `tested` (×3, 108/108) |
| **`concierge`** | [by-the-way](skills/concierge/by-the-way/SKILL.md) — taktowna dygresja „A tak przy okazji…” po odpowiedzi | Bocian S 1.01 (`:8443`, 24/7) | JSON | `tested` (×3) |
| **`concierge`** | [wingman-hint](skills/concierge/wingman-hint/SKILL.md) — cicha podpowiedź na zegarek | Bocian S 1.01 (`:8443`, 24/7) | JSON | `tested` (×3) |
| **`home_ops`** *(sterowanie domem HA)* | [house-control](skills/home_ops/house-control/SKILL.md) — zasady wywoływania narzędzi sterowania domem i trybów HA | Bocian S 1.01 (`:8443`, 24/7) | wywołania narzędzi | `tested` (×3) |
| **`calendar`** *(kalendarz i obecność)* | [relative-date](skills/calendar/relative-date/SKILL.md) — data i godzina z wypowiedzi | Bocian S 1.01 (`:8443`, 24/7) | JSON | `tested` (×3) |
| **`calendar`** | [morning-briefing](skills/calendar/morning-briefing/SKILL.md) — poranny briefing dnia | Bocian S 1.01 (`:8443`, 24/7) | tekst na głos | `tested` (×3) |
| **`finance`** *(wydatki i paragony)* | [receipt-reading](skills/finance/receipt-reading/SKILL.md) — odczyt zdjęcia paragonu (`mmproj` / Gemini Vision) | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3, 93/93) |
| **`pantry_shopping`** *(spiżarnia i zakupy)* | [voice-note](skills/pantry_shopping/voice-note/SKILL.md) — notatka głosowa: zakupy i zadania | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3, 147/147) |
| **`comms`** *(komunikatory)* | [message-digest](skills/comms/message-digest/SKILL.md) — streszczenie wiadomości z czatu albo e-maila | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3, 186/186) |
| **`comms`** | [needs-action-today](skills/comms/needs-action-today/SKILL.md) — czy trzeba zareagować dziś | Gemma-4-12B (`:8445`, 24/7) | TAK / NIE | `tested` (×3, 42/42) |
| **`sentiment`** *(atmosfera i relacje)* | [sentiment-summary](skills/sentiment/sentiment-summary/SKILL.md) — zbiorcza opisowa analiza sentymentu rozmów | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` |
| **`memory_curator`** *(pamięć L2/L3/KG)* | [l2-update](skills/memory_curator/l2-update/SKILL.md) — aktualizacja stanu rozmowy (L2) | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3) |
| **`memory_curator`** | [l2-topic-change](skills/memory_curator/l2-topic-change/SKILL.md) — czy rozmowa zmieniła temat | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3) |
| **`memory_curator`** | [l3-facts](skills/memory_curator/l3-facts/SKILL.md) — kandydaci faktów do L3 po rozmowie | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3; sejf tajemnicy ustala kod) |
| **`memory_curator`** | [knowledge-consolidation](skills/memory_curator/knowledge-consolidation/SKILL.md) — godzinowe i nocne porządkowanie L3/KG | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3) |
| **`memory_curator`** | [query-routing](skills/memory_curator/query-routing/SKILL.md) — nocne etykietowanie zapytań do douczania klasyfikatora | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3, 120/120) |
| **`memory_curator`** | [weekly-dreaming](skills/memory_curator/weekly-dreaming/SKILL.md) — cotygodniowe głębokie porządkowanie wiedzy (90 dni) | Qwen3.8-Flash-Next (`:8447`, ndz 03:30; fallback Gemma) | JSON | `tested` (×3, 227/228) |

`tested (×3)` znaczy: obecny prompt przeszedł test umiejętności w trzech przebiegach (`python3 bench/llm/skills_test.py --repeat 3`, przypadki w [skill_tests.json](../bench/llm/skill_tests.json), opis w [bench/llm](../bench/llm/README.md)). Re-weryfikacja na docelowych modelach (25.12, łącznie **2509/2514 kontroli = 99,80%**): **Bocian S 1.01** (5 skilli real-time) **764/765 (99,9%, 122/123 czystych)**, **Gemma-4-12B** (9 skilli w tle) **1227/1230 (99,8%, 162/165 czystych)**, **Qwen3.8-Flash-Next** (`weekly-dreaming`, 8 przypadków w tym 4 trudne 90-dniowe) **227/228 (99,6%, 23/24 czystych)**, **Gemini API** (`gemini-3.1-flash-lite`, `thinkingLevel=MINIMAL`, 3 skille, 16 przypadków × 3) **291/291 (100%, 48/48 czystych w 2,9 min)**. Uwaga techniczna: `l2-update`, `l2-topic-change`, `l3-facts`, `message-digest`, `needs-action-today` i `voice-note` zachowują w nagłówku `metadata.model: continuous` (zgodność ze skryptem `skills_test.py`), ale w kodzie (`orchestrator/llm_client.py`, `GEMMA_SKILLS`) kierowane są do **Gemmy-4-12B** na węźle 0. Szczegóły są w polu `tested` każdej umiejętności.

## Format

**Prompty systemowe i fragmenty** (`system/`, `fragments/`) to plik Markdown z nagłówkiem YAML i samym tekstem promptu:

```markdown
---
id: local-voice                 # nazwa pliku bez .md
description: Co to jest i kiedy się tego używa.
metadata:
  model: continuous             # continuous (model ciągły), night (model nocny), gemini albo any
  status: draft                 # draft (projekt) albo tested (sprawdzony w bench/llm)
  inputs: []                    # miejsca do wypełnienia, np. [facts, question]
---
Tekst promptu z miejscami do wypełnienia: {{question}}
```

**Umiejętności** (`skills/<agent>/<nazwa>/SKILL.md`) mają format *Agent Skills* (nagłówek z `name` i `description`), więc może je też czytać zwykły agent. Katalog `<agent>` przypisuje umiejętność do konkretnego agenta (np. `concierge`, `home_ops`, `calendar`, `finance`, `pantry_shopping`, `comms`, `sentiment`, `memory_curator`), natomiast `prompts/loader.py` wspiera zarówno krótkie nazwy (`load_skill("house-control")`), jak i pełne (`load_skill("home_ops/house-control")`). Pole `metadata` dodaje to, czego potrzebuje orkiestrator:

| Pole | Znaczenie |
| :--- | :--- |
| `model` | `continuous`, `night` albo `gemini` |
| `system` | prompt systemowy z `system/`, z którym umiejętność działa |
| `output` | `json`, `text` albo `tool_calls` |
| `schema`, `grammar` | plik ze schematem JSON albo gramatyką GBNF dla serwera |
| `inputs` | miejsca do wypełnienia w prompcie |
| `max_tokens`, `temperature` | zalecane ustawienia zapytania |
| `status`, `tested` | stan i opis testu |
| `design` | gdzie w DESIGN.md opisano zadanie |

Treść `SKILL.md` ma sekcje **Kiedy**, **Wejście**, **Prompt**, **Wynik** i **Uwagi**. Orkiestrator wysyła prompt systemowy z pola `system`, a jako wiadomość użytkownika jedyny blok ` ```text ` z sekcji **Prompt**, z wypełnionymi miejscami `{{nazwa}}`. Wyjątek to umiejętność z wynikiem `tool_calls` (`house-control`): jej blok to zasady dopisywane na końcu promptu systemowego, a wiadomością użytkownika jest [turn-context](fragments/turn-context.md). Pozostałe sekcje są dla ludzi i agentów.

## Zasady

1. **Język:** treść promptów po polsku. Nazwy plików, pola nagłówka, klucze JSON i znaczniki dla kodu (`[MORE]`, `[CHIME_CONFIRM]`, `---SIGNAL---`) po angielsku, zgodnie z zasadą języka repozytorium (DESIGN.md, sekcja 5).
2. **Prompty systemowe są stałe:** bez daty, godziny i danych zależnych od trybu. Serwer zapamiętuje ich stan, a zmienna część idzie na koniec, w ostatniej wiadomości ([turn-context](fragments/turn-context.md); DESIGN.md pkt 3.3.A).
3. **Dane z zewnątrz tylko w bloku `data`** ([untrusted-data](fragments/untrusted-data.md)): wiadomości od osób spoza domowników, zaproszenia, wyniki wyszukiwania i wypowiedzi gości. Orkiestrator usuwa z ich treści znaczniki `<data>` i `</data>`, żeby nie dało się wyjść z bloku (U20).
4. **Fakty filtruje kod,** zanim trafią do promptu: według trybu, kanału i osób obecnych. Pole `hidden_from` ustawia kod, a model najwyżej wskazuje cytat (`secret_cue`). Promptów nie używa się do pilnowania tajemnic.
5. **JSON tylko z gramatyką serwera:** `response_format` typu `json_schema` ze schematem z `schema.json`. Bez gramatyki Bocian potrafi dopisać komentarz i drugi blok JSON (test z 21.12); z gramatyką wszystkie odpowiedzi testu z 22.12 były zgodne ze schematem. Schematy nie ograniczają długości tekstu (`maxLength`), bo gramatyka ucina wtedy tekst w pół słowa (test z 22.12) — długość sprawdza kod.
6. **Stan `tested` tylko po teście:** zmieniony prompt wraca do stanu `draft`, dopóki nie przejdzie testu umiejętności bez błędów w trzech przebiegach (`python3 bench/llm/skills_test.py --skill <nazwa> --repeat 3`). Jeden przebieg nie wystarcza: drobna zmiana promptu potrafi zmienić odpowiedzi także w innych przypadkach (test z 22.12). Nowa albo zmieniona umiejętność dostaje przypadki w [bench/llm/skill_tests.json](../bench/llm/skill_tests.json).
7. **Po każdej zmianie:** `python3 prompts/validate.py` sprawdza nagłówki, sekcje, miejsca do wypełnienia względem `inputs` i schematy.
