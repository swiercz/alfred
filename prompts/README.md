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

## Umiejętności

| Umiejętność | Model | Wynik | Stan |
| :--- | :--- | :--- | :--- |
| [l2-update](skills/l2-update/SKILL.md) — aktualizacja stanu rozmowy (L2) | ciągły | JSON | sprawdzona w teście |
| [l2-topic-change](skills/l2-topic-change/SKILL.md) — czy rozmowa zmieniła temat | ciągły | JSON | sprawdzona w teście |
| [l3-facts](skills/l3-facts/SKILL.md) — kandydaci faktów do L3 po rozmowie | ciągły | JSON | sprawdzona w teście (sejf faktu z tajemnicą ustala kod) |
| [message-digest](skills/message-digest/SKILL.md) — streszczenie wiadomości z czatu albo e-maila | ciągły | JSON | sprawdzona w teście |
| [needs-action-today](skills/needs-action-today/SKILL.md) — czy trzeba zareagować dziś | ciągły | TAK / NIE | sprawdzona w teście (także wstrzyknięte polecenie) |
| [voice-note](skills/voice-note/SKILL.md) — notatka głosowa: zakupy i zadania | ciągły | JSON | sprawdzona w teście |
| [relative-date](skills/relative-date/SKILL.md) — data i godzina z wypowiedzi | ciągły | JSON | sprawdzona w teście |
| [house-control](skills/house-control/SKILL.md) — zasady wywoływania narzędzi sterowania | ciągły | wywołania narzędzi | sprawdzona w teście |
| [wingman-hint](skills/wingman-hint/SKILL.md) — cicha podpowiedź na zegarek | ciągły | JSON | sprawdzona w teście |
| [by-the-way](skills/by-the-way/SKILL.md) — taktowna dygresja „A tak przy okazji…” po odpowiedzi | ciągły | JSON | sprawdzona w teście |
| [morning-briefing](skills/morning-briefing/SKILL.md) — poranny briefing | ciągły | tekst na głos | sprawdzona w teście |
| [receipt-reading](skills/receipt-reading/SKILL.md) — odczyt zdjęcia paragonu | nocny | JSON | sprawdzona w teście (Gemma-4-12B + mmproj) |
| [knowledge-consolidation](skills/knowledge-consolidation/SKILL.md) — nocne porządkowanie wiedzy i grafu | nocny | JSON | sprawdzona w teście (Gemma-4-12B) |
| [weekly-dreaming](skills/weekly-dreaming/SKILL.md) — cotygodniowe głębokie porządkowanie wiedzy (90 dni) | nocny | JSON | sprawdzona w teście (Qwen3.8-Flash-Next) |
| [query-routing](skills/query-routing/SKILL.md) — nocne etykietowanie zapytań do douczania klasyfikatora | nocny | JSON | sprawdzona w teście (Gemma-4-12B) |
| [gemini-voice-answer](skills/gemini-voice-answer/SKILL.md) — zwięzła odpowiedź głosowa Gemini (ogólna / hybrydowa) | gemini | tekst na głos | projekt (czeka na test na Gemini API) |
| [mediator-fact-check](skills/mediator-fact-check/SKILL.md) — bezstronny mediator i fact-checker w sporach (U6) | gemini | JSON | projekt (czeka na test na Gemini API) |
| [web-research-brief](skills/web-research-brief/SKILL.md) — porównania, plany i rekomendacje (głos + Signal) | gemini | JSON | projekt (czeka na test na Gemini API) |

„Sprawdzona w teście” znaczy: obecny prompt przeszedł bez błędów test umiejętności na Bocianie (`python3 bench/llm/skills_test.py`, przypadki w [skill_tests.json](../bench/llm/skill_tests.json), opis w [bench/llm](../bench/llm/README.md), rozdz. „Test umiejętności”; wynik z 23.12: [raport](../bench/llm/results/skills/Bocian-S-1.01-Q4_K_M.md)). „Poprawiona” znaczy: prompt zmieniony po teście czeka na ponowny. Szczegóły są w polu `tested` każdej umiejętności.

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
