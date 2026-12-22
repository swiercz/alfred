# Przekazanie pracy — stan na 22.12.2026, wieczór

> Dla agenta, który przejmuje pracę nad Alfredem po rozmowie z 14–22.12.2026. Plik porządkuje, jak pracujemy, co jest gotowe, co czeka i gdzie są szczegóły. Źródłem prawdy pozostaje [DESIGN.md](../DESIGN.md) (wersja 2.93); przy sprzeczności ma pierwszeństwo DESIGN.md i stan repozytorium.

## 1. Jak pracujemy

- **Role:** Przemek decyduje i obsługuje sprzęt. Agent pisze dokumentację, kod, prompty i testy. **Newtona i maszynę Alfreda (VM 107) obsługuje wyłącznie Przemek:** agent podaje dokładne polecenia z krótkim wyjaśnieniem, a Przemek wkleja wyniki albo wypycha wyniki testów do repozytorium.
- **Repozytorium:** `git@github.com:swiercz/alfred.git`, gałąź `main`. Katalog roboczy agenta na Macu (`/Users/swiercz/git/alfred`) to repozytorium Przemka — Przemek robi w nim `git pull` i `git push`, więc commity z maszyny wirtualnej pojawiają się tu po jego `git pull`. **Agent commituje, ale nie pushuje**; autor commitów: `git -c user.name="Przemysław Świercz" -c user.email="przemyslaw.swiercz@gmail.com" commit …`. Klon na maszynie wirtualnej: `swiercz@alfred:~/git/alfred`.
- **Typowy cykl testu:** agent commituje zmianę → Przemek pushuje z Maca → na VM `git pull`, test, `git add bench/llm/results/skills && git commit && git push` → agent czyta wyniki z repozytorium. Uwaga: polecenie dla VM zawsze zaczynaj od `git pull` — raz test poszedł przed pobraniem nowego commita i nic nie powtórzył.
- **Komunikacja:** po polsku i zwięźle, szacunki oznaczone „szac.”, odnośniki do plików. Pytania o decyzje — do Przemka; sekcję 2 DESIGN.md (sprzęt, fakty o domu) zmienia się tylko na podstawie jego informacji.
- **Środowisko agenta (Antigravity na macOS):** git (commit, fetch, pull) i sieć działają tylko poza piaskownicą. Python uruchamiaj w piaskownicy (`python3`); poza nią `python3` trafia na asdf bez ustawionej wersji — wtedy `/opt/homebrew/bin/python3`. W zsh nie używaj `echo ======` (rozwijanie `=`). Przy uruchamianiu skryptów z repozytorium ustaw `PYTHONDONTWRITEBYTECODE=1` (katalogi `__pycache__` są w `.gitignore`, ale lepiej ich nie tworzyć).

### Zasady repozytorium

1. **Język** (DESIGN.md, sekcja 5): kod, klucze danych, nazwy plików z kodem i znaczniki dla kodu po angielsku; dokumentacja (`DESIGN*.md`, `docs/`, README), prompty i dane testowe po polsku; raporty generowane przez skrypty — po angielsku.
2. **Wersje:** każda zmiana DESIGN.md → nowa wersja w nagłówku i wiersz w historii (sekcja 8). Dokumenty towarzyszące (`DESIGN-hps.md` v0.9, `DESIGN-domofon.md`, `DESIGN-wydatki.md`) mają własne wersje; `docs/` jest bez wersji.
3. **Prompty** ([prompts/README.md](../prompts/README.md)): po każdej zmianie `python3 prompts/validate.py`; zmieniony prompt wraca do stanu `draft`; stan `tested` dopiero po trzech przebiegach testu umiejętności bez błędów (zasada 6).
4. **Bezpieczeństwo:** STRICT_LOCAL — surowe dane (transkrypcje L1, surowe wiadomości, biometria, pozycje) nigdy nie trafiają do chmury; dane z zewnątrz w blokach `<data>`; `hidden_from` i sejf faktu z tajemnicą ustala kod, nie model; pliki GGUF tylko oficjalne albo własne; kod z zewnątrz (np. poprawka Bociana) przeglądać przed użyciem.
5. **Dysk Newtona jest słaby** (rozdz. 2): bez zbędnych dużych zapisów — pobrań i kwantyzacji tylko wtedy, gdy trzeba.

## 2. Infrastruktura

| Element | Stan |
| :--- | :--- |
| Newton | Proxmox VE 9.3, Supermicro X10DRi-T4+, 2 gniazda Broadwell (AVX2) po 20 rdzeni, 2 × 256 GB; bez karty graficznej; ARC ZFS ograniczony do 32 GiB; maszyny 100–106 przypięte do pul 14–19 i 20–25 (z drugimi wątkami) |
| VM 107 `alfred` | Debian, 48 vCPU na dwóch węzłach NUMA, każdy wątek przypięty hookscriptem `alfred-pin` ([newton-przygotowanie.md](newton-przygotowanie.md)); 160 GB (80 + 80 GB przypięte do węzłów), dysk 256 GB, bez swapu; IP 172.23.0.7/16 (`vmbr2`). vCPU 0–9 HPS, 10–23 usługi Alfreda, 24–37 modele (węzeł 1), 38–47 zapas |
| Modele (`/srv/models`) | Bocian S 1.01: IQ3_S (oryginał), **Q4_K_M przepakowany — domyślny**, osadzenia `ple-Q4_0`; Qwen3.8-27B (UD-Q4_K_M i Q8_0) jako model nocny; Bielik-4.5B Q4_K_M (kandydat na mały model kaskady) |
| Docker ([deploy/alfred-vm](../deploy/alfred-vm/README.md)) | `bocian`: `llama.cpp` w wersji `c873d177` z poprawką autorów (`nvfp4_act_sat.patch`), `-c 65536 -np 2`, `--load-mode none --lazy-mode off`, bez myślenia; `qwen`: profil `night`, uruchamiany zamiast Bociana (w Dockerze myśli domyślnie); `webui`: Caddy, czat i API `https://172.23.0.7:8443` (Bocian) i `:8444` (Qwen), bez logowania — maszyna jest dostępna tylko z domu przez VPN (OPNsense). Sieci Dockera w 10.217.0.0/16 |
| Szybkość Bociana Q4_K_M | wczytywanie promptu ok. 50 tokenów/s, generowanie 12,5 tokena/s; pamięć podręczna promptu działa (2,1 tys. tokenów: 41 s na zimno, 0,8 s dla tego samego początku); z narzędziami w prompcie polecenie albo krótka odpowiedź gotowe w 2,7–8,1 s ([cpu-numa.md](cpu-numa.md), rozdz. 3) |
| Dysk | jedyny NVMe Netac 1 TB, wspólny dla wszystkich maszyn: zużycie 49%, 1 błąd integralności danych, 22 niebezpieczne wyłączenia; przy długim zapisie ok. 33 MB/s i zacięcia całego hosta. Wymiana zalecona przed bazami Alfreda (DESIGN.md, sekcja 6 pkt 25); na czas dużych zapisów limit dysku VM 107 (polecenie w [bench/llm/README.md](../bench/llm/README.md)) |
| Kopie | `vzdump` w niedziele o 01:00 na udział CIFS `newton-backups` (TrueNAS) |

## 3. Przebieg rozmowy (14–22.12)

- **14–19.12 — projekt:** DESIGN.md od wersji 2.8 do ok. 2.40 — analiza wymagań i poprawki ([analiza-sekcji-1.md](analiza-sekcji-1.md), [przeglad-calosci.md](przeglad-calosci.md)), plany mieszkania ([plan/](plan/)), mikrofony, czujniki mmWave, HPS ([DESIGN-hps.md](../DESIGN-hps.md)), domofon, wydatki, wybór karty graficznej (zakup odłożony, [gpu.md](gpu.md)).
- **20.12 — Newton:** NUMA i przypięcie maszyn, ARC, maszyna Alfreda (jedna, bez szyfrowania), kopie, pomiar przepustowości pamięci, pobranie modeli i pierwsze pomiary Bociana; kłopoty z dyskiem NVMe.
- **21.12 — modele:** porównanie Bociana z Bielikami ([bench/llm/results/report.md](../bench/llm/results/report.md)). Decyzje Przemka: **model ciągły Bocian S w Q4_K_M**, model nocny Qwen3.8-27B. Wdrożenie w Dockerze.
- **22.12 — prompty i test:** kod po angielsku (zasada języka), czat bez logowania, strojenie `llama-server` (pamięć podręczna promptu), katalog [prompts/](../prompts/README.md) z 13 umiejętnościami, test umiejętności i kilka rund poprawek promptów (DESIGN.md v2.85–2.93). Rozważone i odrzucone: *disaggregated serving* (jeden komputer bez GPU, rdzenie modeli już wysycone — lokalną odmianą jest wariant 1 z [gpu.md](gpu.md)), vLLM (bez GPU, AVX2, Bocian działa tylko w `llama.cpp` z poprawką), Hermes Agent jako rdzeń (model prywatności jednej osoby, samodzielnie dopisywana pamięć; ewentualnie osobno, bez dostępu do danych Alfreda).

## 4. Prompty i test umiejętności

**[prompts/](../prompts/README.md):** prompty systemowe (`local-voice` i `local-tasks` — `tested`, `gemini-voice` — `draft`), fragmenty (`turn-context`, `untrusted-data`), 13 umiejętności w formacie *Agent Skills* (`SKILL.md` + `schema.json` albo `grammar.gbnf`), [loader.py](../prompts/loader.py) (wczytywanie i wypełnianie miejsc `{{nazwa}}` — do użycia w orkiestratorze) i [validate.py](../prompts/validate.py).

| Umiejętność | Stan | Uwagi |
| :--- | :--- | :--- |
| l2-topic-change, message-digest, needs-action-today, voice-note, relative-date, wingman-hint, by-the-way | `tested` | 3 z 3 przebiegów bez błędów we wszystkich przypadkach |
| house-control | `tested` | 12 przypadków, w tym tryb gości i polecenie wstrzyknięte w wiadomość |
| l3-facts | `tested` | osoby, dosłowne cytaty i sygnały tajemnicy poprawne; zakres niespodzianki model podaje źle (5 z 6 przebiegów), więc sejf faktu z tajemnicą ustala kod według `source` |
| l2-update | `draft` | 2 z 3: raz „stolik dla 18 osób” zamiast „na osiemnastą” |
| morning-briefing | `draft` | po przeniesieniu wyboru pozycji do kodu 5 z 6 przebiegów bez błędów w kontrolach, ale w odpowiedziach zły wołacz „Cześć Marty” (2 razy), raz „To wszystko, co jest w danych” i raz 5 zdań na spokojny dzień |
| receipt-reading | `draft` | potrzebne zdjęcia paragonów i model nocny z `mmproj` |
| knowledge-consolidation | `draft` | model nocny, jeszcze nietestowana (1 przypadek gotowy) |

**Test:** [bench/llm/skills_test.py](../bench/llm/skills_test.py) z przypadkami w [skill_tests.json](../bench/llm/skill_tests.json) — 40 przypadków modelu ciągłego i 1 nocnego, dane syntetyczne. Zapytania są takie jak z orkiestratora: prompt systemowy z pola `system`, prompt umiejętności jako wiadomość użytkownika, gramatyka serwera ze `schema.json`; dla `house-control` zasady dopisane do `local-voice`, fragment `turn-context` i narzędzia testowe. Opis i polecenia: [bench/llm/README.md](../bench/llm/README.md), rozdz. „Test umiejętności”.

```bash
# na VM 107 (Przemek)
cd ~/git/alfred && git pull
python3 bench/llm/skills_test.py --repeat 3              # wszystko od nowa, szac. 20 min
python3 bench/llm/skills_test.py --resume --repeat 3     # tylko przypadki ze zmienionym zapytaniem albo z błędem
# u agenta (bez serwera)
python3 bench/llm/skills_test.py --dry-run               # gotowe zapytania
python3 bench/llm/skills_test.py --recheck               # nowe kontrole na zapisanych odpowiedziach
```

- Wyniki: [results/skills/Bocian-S-1.01-Q4_K_M.md](../bench/llm/results/skills/Bocian-S-1.01-Q4_K_M.md) i `.json` (wszystkie przebiegi, z ziarnami). Ostatni wynik (22.12, 18:05): 874/876 kontroli, 118 ze 120 przebiegów bez błędów. Raport oznacza jako *stale* przypadki, których zapytanie zmieniło się od przebiegu.
- **Czytaj odpowiedzi, nie tylko kontrole.** Kilka razy kontrole przeszły, a odpowiedź była zła: tekst ucięty przez gramatykę, „18 osób”, zmienione imię, rady spoza danych, cytaty przetłumaczone na angielski, wymyślony pusty kalendarz. Po każdym przebiegu przejrzyj odpowiedzi i dopisz kontrolę na każdy nowy błąd. Jeden przebieg to jedna próbka — drobna zmiana promptu zmienia odpowiedzi także w innych przypadkach.
- **Testy offline poza repozytorium** (w danych tej rozmowy, mogą zniknąć): `/Users/swiercz/.gemini/antigravity/brain/897e020f-7315-44be-b432-8d29278e30af/scratch/` — `test_skills_test.py` (atrapa serwera: wzorcowe odpowiedzi przechodzą wszystkie kontrole, błędne są wyłapywane, scalanie wyników, `--resume`, `--recheck`, `--repeat`, przypadki nieaktualne, przekroczenie czasu), `test_validate.py` (test negatywny walidatora), `check_md.py` (tabele i odnośniki w Markdownie). Przy dalszej pracy nad `skills_test.py` warto je przenieść do repozytorium.

## 5. Ustalenia z testów — do wdrożenia w orkiestratorze

Opisane w DESIGN.md (wersje 2.86–2.93) i w plikach umiejętności; orkiestratora jeszcze nie ma.

1. **JSON tylko z gramatyką serwera** (`response_format` typu `json_schema`); bez `maxLength` w schematach — gramatyka ucina tekst w pół słowa, długość sprawdza kod.
2. **Fakty L3** (pkt 3.3.B): pole `source` — dosłowna wypowiedź z imieniem — przed treścią; kod sprawdza, czy `source` i `secret_cue` są dosłownymi fragmentami transkrypcji (tak jak kontrola `quotes_from_input` w teście); fakt z `secret_cue` zawsze do sejfu osoby z `source`; niedosłowny `secret_cue` → tajemnica do sprawdzenia; pytanie na Signalu pokazuje źródło.
3. **Tryby domu** (pkt 3.3.A, część 4 układu promptu): w miejsce faktów niedozwolonych w trybie kod wstawia informację, że są dostępne kanałem prywatnym.
4. **Narzędzia:** szablon Bociana stawia opis narzędzi przed tekstem promptu systemowego, więc zmiana zestawu narzędzi kasuje cały zapamiętany początek — w trybie awaryjnym jeden pełny zestaw, uprawnienia w kodzie (`SafetyPolicy`).
5. **Odpowiedzi głosowe:** limit trzech zdań i znacznik `[MORE]` pilnuje też kod; odmowa niedozwolonych akcji stałym zdaniem „Tego nie mogę zrobić.”.
6. **Poranny briefing:** wybór pozycji w całości w kodzie; dane z perspektywy odbiorcy jako gotowe zdania („odbierasz Romka z basenu”), terminy z datą.
7. **Dygresja** (pkt 1.1, sekcja 3 krok 5 pkt 8): warunki w kodzie, zdanie pisze w tle model ciągły (`by-the-way`), orkiestrator dopowiada je po najbliższej odpowiedzi.
8. **Streszczenia wiadomości** bez numerów kont.
9. **Pamięć podręczna promptu:** stały początek identyczny co do znaku, historia jako osobne wiadomości, zmienna końcówka (`turn-context`); rozgrzewanie początku po każdej jego zmianie.

## 6. Co dalej

**Najpierw:**

1. **Briefing** — wynik po zmianie z v2.93 już jest (5 z 6 w kontrolach). Do poprawienia: wołacz — prompt dostaje tylko dopełniacz („Marty”), a model pisze „Cześć Marty”; propozycja: wejście `recipient_vocative` z form imienia w `persons` (DESIGN.md pkt 4.2) albo zakaz powitania po imieniu; do tego kontrola na komentarze o danych („to wszystko, co jest w danych”) i na błędny wołacz. Potem przebieg obu przypadków (`--resume --repeat 3`) i stan `tested` przy 6 z 6 przebiegów bez błędów. Przed każdym przebiegiem Przemek musi wypchnąć commity z Maca.

**Potem — do wyboru z Przemkiem:**

- **l2-update:** błąd z „na osiemnastą” — np. dosłowne źródło jak w L3, temperatura 0 albo akceptacja (L2 to roboczy stan rozmowy).
- **Test modelu nocnego (Qwen):** `cd deploy/alfred-vm && docker compose stop bocian && docker compose --profile night up -d qwen`, po starcie `LLM_URL=https://172.23.0.7:8444 LLM_TIMEOUT=1800 python3 ../../bench/llm/skills_test.py --model night`, na koniec `docker compose stop qwen && docker compose start bocian`. Qwen w Dockerze myśli przed odpowiedzią — szac. kilkanaście minut na przypadek; model ciągły i nocny nie działają jednocześnie.
- **receipt-reading:** zdjęcia paragonów (bez danych osobowych) i test z modelem nocnym.
- **Orkiestrator** — kolejne etapy według DESIGN.md, sekcja 5 (etap 0: infrastruktura, profile osób, `SafetyPolicy`, `egress_guard`); `prompts/loader.py` jest gotowy, a reguły z rozdz. 5 tego pliku trzeba zaprogramować.
- **Więcej przypadków testowych** dla nowych scenariuszy (każdy nowy przypadek wyłapał dotąd coś nowego).

**Otwarte sprawy infrastruktury:**

- Wymiana dysku NVMe; zaległe sprawdzenia dysku (`zpool status -v`, dziennik jądra, łącze PCIe, `dd` przy spokojnym hoście).
- RX 5500 XT ([gpu.md](gpu.md), wariant 1): wszystko poza ekspertami Bociana na karcie (szac. 1,5–2 razy szybsze generowanie) i wczytywanie długich promptów na karcie (`--op-offload`). Poprawka Bociana używa tylko standardowych operacji ggml (sprawdzone 22.12); niewiadoma — jądra Vulkan dla warstw rekurencyjnych w wersji `c873d177`; przy przekazaniu karty do VM moduł `vendor-reset`.
- Bielik Guard (Sójka) jako filtr treści przy dzieciach — propozycja w [optymalizacja.md](optymalizacja.md), nieprzetestowana.
- Pozostałe otwarte kwestie: DESIGN.md, sekcja 6.

## 7. Gdzie szukać

| Temat | Plik |
| :--- | :--- |
| Pełna specyfikacja, decyzje, historia zmian | [DESIGN.md](../DESIGN.md) (sekcje: 1 wymagania, 2 sprzęt, 3 architektura, 3.3.A modele i kontekst, 3.3.B pamięć, 4 dane i narzędzia, 5 plan wdrożenia, 6 otwarte kwestie, 8 historia) |
| Przygotowanie Newtona i polecenia | [newton-przygotowanie.md](newton-przygotowanie.md) |
| Pomiary CPU, NUMA, szybkość modeli, responsywność | [cpu-numa.md](cpu-numa.md) |
| Karta graficzna (zakup, RX 5500 XT) | [gpu.md](gpu.md) |
| Kaskada modeli i odciążanie | [optymalizacja.md](optymalizacja.md), [modele.md](modele.md) |
| Wdrożenie w VM 107 (Docker, czat, Qwen) | [deploy/alfred-vm/README.md](../deploy/alfred-vm/README.md) |
| Porównanie modeli i test umiejętności | [bench/llm/README.md](../bench/llm/README.md) |
| Prompty i umiejętności | [prompts/README.md](../prompts/README.md) |
| Śledzenie osób (HPS) | [DESIGN-hps.md](../DESIGN-hps.md) |
