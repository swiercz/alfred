# Porównanie modeli lokalnych na Newtonie — szybkość i jakość

Test do [DESIGN.md](../../DESIGN.md), sekcja 6 pkt 18: **Bocian S 1.01** wobec **Bielik-Minitron 7B v3.0** i **Bielik-4.5B v3.0** (Bielik 4.5B istnieje tylko w wersji v3). Najpierw `llama-bench`, potem ocena jakości na polskich zadaniach Alfreda. Szacunki i wcześniejsze pomiary: [docs/cpu-numa.md](../../docs/cpu-numa.md), rozdz. 3.

**Stan (25.12):** porównanie modeli ciągłych (Bocian vs Bieliki, 21.12 — [raport](results/report.md)), wybór układu 3-modelowego (23–24.12) oraz testy `ik_llama.cpp` + MTP na wszystkich 3 modelach (25.12) zakończone. Katalog `/srv/models` leży na **TrueNAS po NFS** (`172.23.0.2:/mnt/dual-six-mirror/alfred-models`) i zawiera wyłącznie aktywne modele: **Bocian S 1.01** (`Q4_K_M`, `IQ3_S`, `ple-Q4_0`), **Gemma-4-12B** (`Q4_K_M` + `mmproj-F16`), **Qwen3.8-Flash-Next** (`UD-IQ4_XS` + `mtp-shared-Q8_0` 2,6 GiB), modele `stt/` (Parakeet + Whisper), `tts/` (Piper PL) oraz `bielik/` (Bielik-4.5B). Nieużywane modele (`Qwen3.8-27B`, `NemoChonk-95B`, `Muse-Glimmer-30B` oraz zbędny `mtp-Q8_0` 3,9 GiB) zostały usunięte z NFS. Poniższe polecenia dla Bielików zostają jako dokumentacja historycznej serii z 21.12.

**Kwantyzacja (zmiana z 21.12):** każdy model w tej, w której naprawdę by działał na Newtonie. Bocian istnieje tylko w IQ3_S (autorzy nie dają innej). Bieliki — w oficjalnym Q4_K_M z konta `speakleash`: pamięci jest dużo, a na Broadwellu (tylko AVX2) IQ3_S szac. nie jest szybsze od Q4_K_M (rozpakowywanie IQ kosztuje obliczenia), za to traci na jakości. Własne IQ3_S (równa liczba bitów jak w Bocianie) zostaje jako dodatkowy punkt pomiaru — z zastrzeżeniem, że nasza macierz ważności może być gorsza od autorskiej. Plików GGUF od innych autorów nie używamy (zasada z [newton-przygotowanie.md](../../docs/newton-przygotowanie.md), rozdz. 3.2).

| Plik | Co robi |
| :--- | :--- |
| [series.sh](series.sh) | **cała seria jednym poleceniem**, bez powtarzania zrobionych kroków (rozdz. „Seria jednym poleceniem”) |
| [gguf_check.py](gguf_check.py) | sprawdza, czy plik GGUF jest kompletny (wykrywa przerwane pobieranie albo kwantyzację) |
| [download.py](download.py) | szuka oficjalnych GGUF i pobiera wybraną kwantyzację (`--quant`, np. Q4_K_M) albo najbliższą IQ3_S do `/srv/models/bielik/<model>/` (gdy brak 3-bitowej — plik źródłowy Q8_0) |
| [quantize.sh](quantize.sh) | własne IQ3_S: tekst z polskiej Wikipedii ([calibration.py](calibration.py)), `llama-imatrix`, `llama-quantize` |
| [bench.sh](bench.sh) | `llama-bench` dla Bielików (jak Qwen 20.12) |
| [serve.sh](serve.sh) | `llama-server` z jednym modelem na rdzeniach modeli (port 18080); `stop` go zatrzymuje |
| [speed.py](speed.py) | szybkość na serwerze tym samym promptem co testy Bociana z 20.12, w tokenach/s i słowach/s |
| [evaluate.py](evaluate.py), [tasks.json](tasks.json) | 16 polskich zadań z 91 kontrolami automatycznymi; wynik w `results/<model>.json` |
| [report.py](report.py) | podsumowanie i raporty: `results/report.md` oraz `results/report-blind.md` do oceny na ślepo |
| [skills_test.py](skills_test.py), [skill_tests.json](skill_tests.json) | **test umiejętności** z [prompts/](../../prompts/README.md) z zapytaniami takimi jak w orkiestratorze (120 przypadków / 18 skilli, w tym obrazy paragonów, 90-dniowe dreaming i żywe Gemini API); wynik w `results/skills/` (rozdz. „Test umiejętności”) |

## Test umiejętności

Sprawdza prompty z [prompts/](../../prompts/README.md) na modelu w Dockerze, z zapytaniami takimi, jakie wyśle orkiestrator: prompt systemowy z pola `system` umiejętności, prompt umiejętności jako wiadomość użytkownika i gramatyka serwera ze `schema.json` (`response_format` typu `json_schema`) albo z `grammar.gbnf`. Dla `house-control` zasady są dopisane do promptu systemowego `local-voice`, wiadomością użytkownika jest fragment `turn-context`, a zapytanie ma narzędzia testowe (światła, klimatyzacja, tryby domu, lista zakupów); są tam też pytania bez polecenia (odpowiedź głosowa, brak informacji, znacznik `[MORE]`). Przypadki z danymi syntetycznymi są w [skill_tests.json](skill_tests.json). Kontrole: jak w `evaluate.py`, a do tego zgodność odpowiedzi ze schematem, wartości pól, długość pól i liczba zdań, brak wywołania narzędzia i to, czy `max_tokens` nie uciął odpowiedzi.

```bash
cd ~/git/alfred && git pull
python3 bench/llm/skills_test.py --dry-run | less   # same zapytania, bez serwera
python3 bench/llm/skills_test.py                    # Bocian w Dockerze (https://172.23.0.7:8443), szac. 5–10 min
```

**Wynik (25.12, pełna re-weryfikacja ×3 wszystkich 18 skilli / 120 przypadków na 3 modelach lokalnych `ik_llama.cpp` + żywym Gemini API, łącznie 2509/2514 = 99,80%):**
- **Bocian S 1.01 `Q4_K_M` (`:8443`, `ik_llama.cpp` + `nvfp4_act_sat_ik.patch` FP32, `-rtr --parallel-tool-calls`, 5 skilli real-time: `house-control`, `wingman-hint` 111/111, `by-the-way` 144/144, `morning-briefing` 153/153, `relative-date` 90/90):** **764/765 kontroli (99,9%, 122/123 czystych)** (oraz 1139/1140 na pełnych 8 skillach w 11,5 min) — [raport](results/skills/Bocian-S-1.01-Q4_K_M.md);
- **Gemma-4-12B `Q4_K_M` + `mmproj-F16` (`:8445`, `ik_llama.cpp` `-rtr -fa 1 -ctk q8_0 -ctv q8_0`, 9,85 GiB RAM, 9 skilli w tle: L2, L3, konsolidacja 180/180, `query-routing` 120/120, `receipt-reading` 93/93, `message-digest` 186/186, `needs-action-today` 42/42, `voice-note` 147/147):** **1227/1230 kontroli (99,8%, 162/165 czystych)** — [raport](results/skills/gemma-4-12b-it-Q4_K_M.md);
- **Qwen3.8-Flash-Next `UD-IQ4_XS` (`:8447`, `ik_llama.cpp` + `-rtr` + MTP `shared-Q8_0` `n_max=3`, `weekly-dreaming`, 8 przypadków w tym 4 trudne 90-dniowe):** **227/228 kontroli (99,6%, 23/24 czystych)** w **11,7 min** (94,0% akceptacji MTP, 2,69× szybciej niż mainline; na 4 trudnych 90-dniowych 134/135 = 99% wobec 121/135 = 90% Gemmy) — [raport](results/skills/Qwen3.8-Flash-Next-UD-IQ4_XS-00001-of-00004.md);
- **Gemini API (`gemini-3.1-flash-lite`, `thinkingLevel=MINIMAL`, `responseJsonSchema`, 3 skille, 16 przypadków × 3 = 48 przebiegów):** **291/291 kontroli (100%, 48/48 czystych)** w **2,9 min** (`gemini-voice-answer` 93/93, `mediator-fact-check` 90/90, `web-research-brief` 108/108; wszystkie 3 skille i `gemini-voice.md` promowane do `tested`) — [raport](results/skills/gemini-3.1-flash-lite.md).

- Domyślnie umiejętności modelu ciągłego (`--model continuous`). Jedna umiejętność: `--skill message-digest` (można powtarzać), jeden przypadek: `--case house_light`. Taki przebieg zastępuje w zapisanych wynikach tylko swoje przypadki.
- Wynik: `results/skills/<plik modelu>.json` i raport `.md` (po angielsku), zapisywane po każdym przypadku. Raport oznacza jako *stale* przypadki, których zapytanie zmieniło się od przebiegu (zmieniony prompt, metadane umiejętności albo dane testowe); `--report` odświeża raporty bez serwera.
- Pamięć podręczna promptu jest włączona, jak w działaniu Alfreda, więc czasy zależą od tego, co serwer już miał; przy każdym przypadku są tokeny przetworzone i wzięte z pamięci.
- `--no-grammar` — JSON tylko z polecenia, wynik osobno (`-no-grammar`); pokazuje, ile daje gramatyka.
- `--repeat 3` — każdy przypadek trzy razy, z ziarnami 42, 43 i 44; raport pokazuje, ile przebiegów przeszło bez błędów. Z `--resume` powtarza tylko przypadki, które mają mniej zapisanych przebiegów albo zmienione zapytanie.
- Kontrole nie są częścią zapytania: po ich zmianie w `skill_tests.json` `--recheck` ocenia zapisane odpowiedzi od nowa, bez serwera (`--resume` robi to samo z przypadkami, które pomija).
- Zapytanie bez odpowiedzi przez `LLM_TIMEOUT` s (domyślnie 600) przerywa przebieg. Po restarcie serwera `--resume` (z tymi samymi opcjami) powtarza tylko przypadki z błędem albo ze zmienionym zapytaniem.
- Certyfikat Caddy (własny urząd certyfikacji) skrypt przyjmuje bez sprawdzania, chyba że `LLM_CA` wskazuje jego certyfikat główny. Inny serwer: `LLM_URL`.
- **Gemma-4-12B (działa 24/7 obok Bociana, w tym `receipt-reading` z syntetycznymi PNG paragonów):** `LLM_URL=https://172.23.0.7:8445 python3 bench/llm/skills_test.py --skill l2-update --skill l2-topic-change --skill l3-facts --skill knowledge-consolidation --skill query-routing --skill receipt-reading --repeat 3`.
- **Qwen3.8-Flash-Next (profil `night`, zamiast Bociana):** `cd deploy/alfred-vm && docker compose stop bocian && docker compose --profile night up -d qwen-flash`, po starcie `LLM_URL=https://172.23.0.7:8447 python3 ../../bench/llm/skills_test.py --skill weekly-dreaming --repeat 3`, na koniec `docker compose --profile night stop qwen-flash && docker compose start bocian`.
- **Gemini API (3 skille, 16 przypadków):** `set -a; source deploy/alfred-vm/.env; set +a; PYTHONDONTWRITEBYTECODE=1 python3 bench/llm/skills_test.py --model gemini --repeat 3` (domyślnie `GEMINI_MODEL=gemini-3.1-flash-lite`, `thinkingLevel=MINIMAL`, nagłówek `x-goog-api-key`, z automatycznym ponawianiem 429/503/timeout).

## Seria jednym poleceniem (zalecane)

```bash
cd ~/git/alfred && git pull
sh bench/llm/series.sh --plan                      # co jest zrobione, a co zostanie zrobione (nic nie uruchamia)
nohup sh bench/llm/series.sh > /dev/null 2>&1 &   # seria w tle - działa dalej po zerwaniu SSH
tail -f bench/llm/results/series.log               # postęp; Ctrl+C kończy tylko podgląd
```

- Każdy krok sprawdza, czy jego wynik już jest: modele (każdy plik sprawdza [gguf_check.py](gguf_check.py); urwane własne kwantyzacje usuwa i robi od nowa), `llama-bench` (`results/bench/`), szybkość (`results/speed/`) i ocena (`results/<model>.json`; przerwaną wznawia, wynik poprzedniej wersji oceny przenosi do `results/old/`). Po zawieszeniu albo restarcie wystarczy uruchomić ją jeszcze raz.
- Jedna seria naraz (blokada); na czas serii zatrzymuje Bociana w Dockerze i potem go uruchamia. Odmawia startu, gdy działa jeszcze `llama-quantize`, `llama-imatrix` albo `llama-bench` z poprzedniej próby.
- Kwantyzacje i pobieranie z najniższym priorytetem (`nice`, `ionice`).
- **Przepakowanie Bociana do Q4_K_M tylko z `--bocian-q4`:** to ok. 21 GB zapisu na wspólny dysk NVMe hosta, który przy długim zapisie zwalnia do ok. 33 MB/s i blokuje pozostałe maszyny ([newton-przygotowanie.md](../../docs/newton-przygotowanie.md), rozdz. 1 i 3.2). Przedtem ogranicz dysk VM 107 na hoście: zapis do 20 MB/s, czyli poniżej tego, co dysk utrzymuje (50 MB/s to więcej niż te 33 MB/s), odczyt do 400 MB/s. Działa od razu, bez restartu; wypisana linia to konfiguracja do przywrócenia. Przepakowanie potrwa wtedy szac. 20 min:
  ```bash
  c=$(qm config 107 | sed -n 's/^scsi0: //p' | sed -E 's/,mbps_(rd|wr)=[0-9]+//g'); echo "$c"
  qm set 107 --scsi0 "$c,mbps_rd=400,mbps_wr=20" && qm config 107 | grep scsi0
  ```
- Na końcu raport i polecenie do zapisania wyników w repozytorium.

Poniżej te same kroki ręcznie.

## Polecenia (VM 107, użytkownik `swiercz`)

### 0. Przygotowanie

```bash
cd ~/git/alfred && git pull
docker compose -f deploy/alfred-vm/compose.yaml stop bocian 2>/dev/null; pkill -f llama-server; sleep 2; pgrep -a llama-server
```

Testy liczą na rdzeniach modeli (vCPU 24–37), więc nic innego nie może na nich działać — `pgrep` nie powinien nic wypisać.

### 1. Pobranie Bielików

```bash
python3 bench/llm/download.py --quant Q4_K_M --list
python3 bench/llm/download.py --quant Q4_K_M
```

Pierwsze polecenie tylko pokazuje oficjalne pliki i to, co zostanie wybrane; drugie pobiera (szac. 3–5 GB na model) do `/srv/models/bielik/<model>/`.

**Opcjonalnie — równa liczba bitów jak w Bocianie (IQ3_S):** `python3 bench/llm/download.py` szuka oficjalnej kwantyzacji 3-bitowej, a gdy jej nie ma, pobiera plik źródłowy Q8_0 do `/srv/models/bielik/zrodla/<model>/`; z niego własne IQ3_S (szac. 15–30 min na model; pierwsze uruchomienie dobuduje `llama-imatrix` i `llama-quantize`):

```bash
sh bench/llm/quantize.sh minitron
sh bench/llm/quantize.sh bielik45
```

Tekst kalibracyjny (wstępy losowych artykułów polskiej Wikipedii, ok. 300 tys. znaków) pobiera się raz, z przerwami między zapytaniami; gdy Wikipedia odmawia (HTTP 429), skrypt czeka tyle, ile każe serwer. Zamiast tego można wstawić własny polski tekst do `/srv/models/bielik/kalibracja-pl.txt` (co najmniej 200 tys. znaków). Sam plik Q8_0 też można zmierzyć (najlepsza jakość, najwolniejszy): `mv /srv/models/bielik/zrodla/<model>/*Q8_0*.gguf /srv/models/bielik/<model>/`.

### 2. `llama-bench`

```bash
sh bench/llm/bench.sh
```

Dla każdego pobranego pliku Bielika (wszystkie kwantyzacje w `/srv/models/bielik/<model>/`): wczytanie promptu 512 i 2048 tokenów oraz generowanie 128 tokenów, po 2 powtórzenia, 14 rdzeni, pamięć węzła 1. Bociana tu nie ma — `llama-bench` nie obsługuje jego osadzeń `--ple`, więc wszystkie modele porównuje też krok 3 na serwerze.

### 3. Szybkość na serwerze i ocena jakości

```bash
for m in "bocian" "minitron Q4_K_M" "bielik45 Q4_K_M" "bielik45 Q8_0" "minitron IQ3_S" "bielik45 IQ3_S" "minitron Q8_0"; do
  sh bench/llm/serve.sh $m && python3 bench/llm/speed.py && python3 bench/llm/evaluate.py
  sh bench/llm/serve.sh stop
done
python3 bench/llm/report.py
```

Drugie słowo to wzorzec pliku, gdy w katalogu modelu jest kilka kwantyzacji; najważniejsze konfiguracje są na początku listy, więc przerwana seria też daje użyteczne wyniki. Bielik-4.5B nie ma oficjalnego Q4_K_M — własne robi się z Q8_0 w sekundę (rozdz. „Własne Q4_K_M” niżej).

- `serve.sh` uruchamia `llama-server` jak w testach Bociana: 14 wątków na vCPU 24–37, pamięć węzła 1, `-fa on`, kontekst 8192. Bocian — z wersji z poprawką, z `--ple` i bez myślenia; Bieliki — z bieżącego `llama.cpp`. Plik modelu czyta z dysku tylko wtedy, gdy trzeba: jeśli po starcie ponad 5% jego stron leży na węźle 0 (np. po pobraniu albo kwantyzacji), restartuje serwer z wyczyszczoną pamięcią podręczną tego pliku; kolejne starty biorą wagi z pamięci podręcznej maszyny (wspólny dysk NVMe hosta jest wolny — [newton-przygotowanie.md](../../docs/newton-przygotowanie.md), rozdz. 3.2).
- `speed.py` — prompt „Wrocław to miasto nad Odrą.” × 80 i 128 tokenów wyjścia. Modele mają różne tokenizery, dlatego także słowa na sekundę.
- `evaluate.py` — zadania: przyrosty L2, streszczenia wiadomości, notatka głosowa, odmiana imion, fakty w JSON, wywołania narzędzi, data względna, krótkie decyzje, brak informacji i odpowiedź głosowa. Wszystkie modele dostają te same zapytania i to samo próbkowanie (temperatura 0,2, min_p 0,1, seed 42), bez pamięci podręcznej promptu. Kontrole automatyczne sprawdzają fakty, format i formy wyrazów; stylu nie oceniają. JSON tylko z polecenia, bez gramatyki serwera: w pierwszej serii (21.12) zapytania Bielików z `response_format` kończyły się od razu błędem w nowej wersji `llama.cpp` (Bocian w starszej przeszedł), a koszt gramatyki zależy od wersji i słownika, więc czasy nie byłyby porównywalne. `--grammar` ją włącza i zapisuje wynik osobno (`<model>-grammar`) — z treścią błędu serwera, jeśli wystąpi.
- Szac. 5–10 min na model. Wynik zapisuje się po każdym zadaniu.

### Gdy seria stanie

Zapytanie bez odpowiedzi przez 10 min (`LLM_TIMEOUT`, sekundy) przerywa serię dla tego modelu — kolejne czekałyby w kolejce za zawieszonym. Wtedy:

```bash
tail -n 20 /tmp/llm-<model>.log           # ostatnie zdarzenia serwera
top -b -n 1 | head -12                    # czy llama-server liczy (ok. 1400% CPU), czy stoi
sh bench/llm/serve.sh stop                # po 15 s bez reakcji kill -9
sh bench/llm/serve.sh <model> [wzorzec] && python3 bench/llm/evaluate.py --resume
```

`--resume` pomija zadania zapisane wcześniej bez błędu. Gdy tylko ekran przestał się zmieniać, sprawdź najpierw, czy seria nie idzie dalej (plik `bench/llm/results/<model>.json` zmienia się po każdym zadaniu): w tmux tryb przewijania zatrzymuje widok (wyjście: `q`), a Ctrl+S zamraża terminal (Ctrl+Q go odmraża).

### 4. Wyniki

- Do rozmowy: tabele z `bench.sh`, wiersze z `speed.py` i podsumowanie z `report.py`.
- Ocena na ślepo: `bench/llm/results/report-blind.md` (modele jako A, B, C). Oceń odpowiedzi w skali 1–5 (tabela na końcu), dopiero potem otwórz `key.json`. Pełny raport z niezaliczonymi kontrolami: `report.md`.
- Na Maca: `scp -r swiercz@172.23.0.7:git/alfred/bench/llm/results ~/Downloads/alfred-results`. Dane są syntetyczne (imiona domowników tylko w zadaniach z odmianą), więc wyniki mogą trafić do repozytorium.

### 5. Na koniec

```bash
docker compose -f ~/git/alfred/deploy/alfred-vm/compose.yaml start bocian
```

## Opcjonalnie

- **Własne Q4_K_M** (Bielik-4.5B nie ma oficjalnego), z oficjalnego Q8_0 i macierzy ważności z kroku 1. Jak wszystkie kwantyzacje — robi się raz: gotowy plik zostaje na dysku, a polecenie go pomija (plik tymczasowy `.tmp`, żeby przerwana kwantyzacja nie zostawiła niepełnego modelu):
  ```bash
  f=/srv/models/bielik/bielik45/Bielik-4.5B-v3.0-Instruct-Q4_K_M-wlasna.gguf
  [ -f $f ] || { /srv/llama.cpp/build/bin/llama-quantize --allow-requantize --imatrix /srv/models/bielik/zrodla/bielik45/imatrix.gguf \
    /srv/models/bielik/bielik45/Bielik-4.5B-v3.0-Instruct.Q8_0.gguf $f.tmp Q4_K_M 14 && mv $f.tmp $f; }
  sh bench/llm/bench.sh 'bielik45.*Q4_K_M'
  ```
- **Bocian przepakowany do Q4_K_M (eksperyment).** IQ3_S na tym CPU czyta tylko ok. 14 GB/s wag ([docs/cpu-numa.md](../../docs/cpu-numa.md), rozdz. 3), a Q4_K potrafi prawie dokładnie zapisać wartości IQ3_S — przepakowanie powinno zachować jakość i przyspieszyć generowanie. Narzędzie z wersji z poprawką (zna architekturę Bociana); osadzenia `ple` zostają bez zmian. Też raz:
  ```bash
  [ -x /srv/llama.cpp-bocian/build/bin/llama-quantize ] || (cd /srv/llama.cpp-bocian && cmake --build build -j 24 --target llama-quantize)
  f=/srv/models/bocian/Bocian-S-1.01-Q4_K_M.gguf
  [ -f $f ] || { /srv/llama.cpp-bocian/build/bin/llama-quantize --allow-requantize /srv/models/bocian/Bocian-S-1.01-IQ3_S.gguf $f.tmp Q4_K_M 14 && mv $f.tmp $f; }
  sh bench/llm/serve.sh bocian Q4_K_M && python3 bench/llm/speed.py && python3 bench/llm/evaluate.py; sh bench/llm/serve.sh stop
  ```
  Plik ma szac. ok. 21 GB (zapis obciąży dysk hosta na kilka minut). Porównanie `bocian-IQ3_S` z `bocian-Q4_K_M` w raporcie pokaże, czy jakość została.
- **Inne kwantyzacje:** `python3 bench/llm/download.py minitron --quant Q6_K` (albo Q5_K_M, Q8_0), potem `"minitron Q6_K"` w pętli z kroku 3.
- **Bielik-PL-Minitron** (polski tokenizer): `python3 bench/llm/download.py pl-minitron --quant Q4_K_M` i `"pl-minitron Q4_K_M"` w pętli z kroku 3.
- **Inny serwer:** skrypty Pythona czytają adres z `LLM_URL` (domyślnie `http://127.0.0.1:18080`).
