# Prompty i umiejętności Alfreda

Jedno miejsce na teksty, które Alfred wysyła modelom: prompty systemowe, wspólne fragmenty promptów i umiejętności (*skills*), czyli zadania z poleceniem, opisem wejścia i formatem wyniku. Orkiestrator i agenci (DESIGN.md, pkt 3.3.A i 3.3.M) biorą je stąd, a nie z kodu, więc zmiana promptu nie wymaga zmiany programu.

## Układ

| Katalog lub plik | Co zawiera |
| :--- | :--- |
| [system/](system/) | prompty systemowe: [local-voice](system/local-voice.md) (odpowiedzi głosowe modelu lokalnego), [local-tasks](system/local-tasks.md) (zadania w tle na modelach lokalnych), [gemini-voice](system/gemini-voice.md) (odpowiedzi głosowe Gemini) |
| [fragments/](fragments/) | wspólne części promptów: [turn-context](fragments/turn-context.md) (ostatnia wiadomość z faktami do pytania i sytuacją w domu), [untrusted-data](fragments/untrusted-data.md) (blok danych z zewnątrz) |
| [skills/](skills/) | umiejętności, każda w osobnym katalogu: `SKILL.md`, dla wyniku w JSON także `schema.json`, dla krótkiej odpowiedzi gramatyka `grammar.gbnf` |
| [validate.py](validate.py) | sprawdza format wszystkich plików: `python3 prompts/validate.py` |
| [loader.py](loader.py) | wczytuje prompty i umiejętności i wypełnia miejsca `{{nazwa}}`; korzystają z niego `validate.py`, test umiejętności, a później orkiestrator |

## Umiejętności (18 skilli, 120 przypadków testowych — wszystkie `tested (×3)`)

| Umiejętność | Docelowy model (3+1-modelowy) | Wynik | Stan |
| :--- | :--- | :--- | :--- |
| [house-control](skills/house-control/SKILL.md) — zasady wywoływania narzędzi sterowania | Bocian S 1.01 (`:8443`, 24/7) | wywołania narzędzi | `tested` (×3) |
| [by-the-way](skills/by-the-way/SKILL.md) — taktowna dygresja „A tak przy okazji…” po odpowiedzi | Bocian S 1.01 (`:8443`, 24/7) | JSON | `tested` (×3) |
| [wingman-hint](skills/wingman-hint/SKILL.md) — cicha podpowiedź na zegarek | Bocian S 1.01 (`:8443`, 24/7) | JSON | `tested` (×3) |
| [morning-briefing](skills/morning-briefing/SKILL.md) — poranny briefing | Bocian S 1.01 (`:8443`, 24/7) | tekst na głos | `tested` (×3) |
| [relative-date](skills/relative-date/SKILL.md) — data i godzina z wypowiedzi | Bocian S 1.01 (`:8443`, 24/7) | JSON | `tested` (×3) |
| [message-digest](skills/message-digest/SKILL.md) — streszczenie wiadomości z czatu albo e-maila | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3, 186/186) |
| [needs-action-today](skills/needs-action-today/SKILL.md) — czy trzeba zareagować dziś | Gemma-4-12B (`:8445`, 24/7) | TAK / NIE | `tested` (×3, 42/42) |
| [voice-note](skills/voice-note/SKILL.md) — notatka głosowa: zakupy i zadania | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3, 147/147) |
| [l2-update](skills/l2-update/SKILL.md) — aktualizacja stanu rozmowy (L2) | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3) |
| [l2-topic-change](skills/l2-topic-change/SKILL.md) — czy rozmowa zmieniła temat | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3) |
| [l3-facts](skills/l3-facts/SKILL.md) — kandydaci faktów do L3 po rozmowie | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3; sejf tajemnicy ustala kod) |
| [knowledge-consolidation](skills/knowledge-consolidation/SKILL.md) — godzinowe i nocne porządkowanie L3/KG | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3) |
| [query-routing](skills/query-routing/SKILL.md) — nocne etykietowanie zapytań do douczania klasyfikatora | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3, 120/120) |
| [receipt-reading](skills/receipt-reading/SKILL.md) — odczyt zdjęcia paragonu (`mmproj`) | Gemma-4-12B (`:8445`, 24/7) | JSON | `tested` (×3, 93/93) |
| [weekly-dreaming](skills/weekly-dreaming/SKILL.md) — cotygodniowe głębokie porządkowanie wiedzy (90 dni) | Qwen3.8-Flash-Next (`:8447`, ndz 03:30; fallback Gemma) | JSON | `tested` (×3, 227/228) |
| [gemini-voice-answer](skills/gemini-voice-answer/SKILL.md) — zwięzła odpowiedź głosowa Gemini (ogólna / hybrydowa) | Gemini API (`gemini-3.1-flash-lite`) | tekst na głos | `tested` (×3, 93/93) |
| [mediator-fact-check](skills/mediator-fact-check/SKILL.md) — bezstronny mediator i fact-checker w sporach (U6) | Gemini API (`gemini-3.1-flash-lite`) | JSON | `tested` (×3, 90/90) |
| [web-research-brief](skills/web-research-brief/SKILL.md) — porównania, plany i rekomendacje (głos + Signal) | Gemini API (`gemini-3.1-flash-lite`) | JSON | `tested` (×3, 108/108) |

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

**Umiejętności** (`skills/<nazwa>/SKILL.md`) mają format *Agent Skills* (nagłówek z `name` i `description`), więc może je też czytać zwykły agent. Pole `metadata` dodaje to, czego potrzebuje orkiestrator:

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
