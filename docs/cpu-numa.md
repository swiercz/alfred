# Obliczenia na CPU z przypisaniem NUMA — czy karta graficzna jest potrzebna

> **Na podstawie:** sugestii drugiego agenta (wszystko na CPU, z odpowiednim zarządzaniem NUMA), DESIGN.md v2.41 (pkt 1.8, 3.3.A) i analizy kart w [gpu.md](gpu.md). Newton: 2× Xeon E5-2698 v4 (2 × 20 rdzeni, AVX2, bez AVX-512), 512 GB DDR4-2400 LRDIMM z ECC (po 256 GB na procesor, we wszystkich 4 kanałach), dwa węzły NUMA (po jednym na procesor). Liczby oznaczone „szac.” to szacunki do pomiaru w etapie 0.

## 0. W skrócie

- **Zgadzam się z drugim agentem.** Projekt i tak zakłada, że wszystko działa na CPU, a zakup karty graficznej jest odłożony. Teraz zapisuję to wprost jako zasadę: **najpierw CPU z przypisaniem procesów i pamięci do węzłów NUMA, karta graficzna dopiero wtedy, gdy pomiary pokażą wąskie gardło** (kryteria w rozdz. 4).
- **Na CPU zmieszczą się wszystkie zadania.** Płacimy za to opóźnieniami:
  - przyrosty L2 przy kilku rozmowach naraz,
  - tryb awaryjny bez Gemini (pierwsze słowo po kilku sekundach),
  - dłuższe przebiegi nocne — głęboka przebudowa co miesiąc może trwać kilka nocy.
- **Warunki, bez których CPU nie wystarczy:**
  - pamięć podręczna KV modelu ciągłego — stała część promptu nie jest liczona od nowa;
  - L2 jako stan z przyrostami — model wypisuje tylko zmiany, a nie całe streszczenie;
  - liczba wątków równa liczbie rdzeni fizycznych;
  - wagi modeli i pamięć KV przypięte do pamięci tego samego węzła co wątki.
- **Pamięć Newtona jest ułożona optymalnie dla modeli:** każdy z 4 kanałów obu procesorów ma 64 GB, więc cała pamięć przeplata się na 4 kanały. Do sprawdzenia tylko liczniki błędów ECC modułów 32 GB (rozdz. 5).

## 1. Czy CPU wystarczy (szac.)

| Zadanie | Na CPU | Warunek | Co dałaby karta graficzna |
| :--- | :--- | :--- | :--- |
| Rozpoznawanie mowy (Parakeet, drugie przejście Canary) | tak — od początku projektowane na CPU | zarezerwowane rdzenie dla poleceń (`PRIORITY_WAKE`) | niewiele |
| HPS (klatki kluczowe, twarze, sylwetka) | tak | własne, przypięte rdzenie | niewiele |
| Przyrosty L2 (model ciągły) | tak: ok. 5–15 s na przyrost przy jednej rozmowie; przy 2–3 rozmowach naraz kolejka (L2 co 30–60 s zamiast 15–30 s) | pamięć podręczna KV, wyjście tylko ze zmianami (ok. 50–150 tokenów) | kilka razy szybciej, wiele rozmów naraz |
| Wyzwalacze Wingmana (do 20 s) | tak, przy jednej rozmowie | pierwszeństwo przed innymi zadaniami w tle | zapas |
| Tryb awaryjny bez Gemini | tak, pierwsze słowo po ok. 2–4 s | pamięć podręczna KV | poniżej 1 s |
| Odczyt zdjęć paragonów | tak, kilkanaście–kilkadziesiąt sekund na zdjęcie | najniższy priorytet | kilka sekund |
| Osadzenia i reranker | tak | — | niewiele |
| Model nocny (co noc) | tak, ok. 0,5–3 h | Q5–Q8, oszczędny tryb rozumowania | kilkanaście minut |
| Głęboka przebudowa (co miesiąc) | tak, rozłożona na kilka nocy | zadanie wznawiane od miejsca przerwania | jedna noc |

**Skąd 5–15 s na przyrost L2** (szac.): stała część promptu (instrukcje, poprzedni stan L2) jest w pamięci podręcznej KV, więc liczony jest tylko nowy fragment rozmowy — ok. 200–500 tokenów, przy 80–150 tokenach/s to 2–5 s. Do tego zmiany w L2, ok. 50–150 tokenów przy 10–20 tokenach/s, czyli 3–10 s.

## 2. Przydział NUMA

**Numeracja na Newtonie** (`numactl -H`, 20.12): węzeł 0 to rdzenie fizyczne 0–19 i ich drugie wątki (Hyper-Threading) 40–59, węzeł 1 — rdzenie 20–39 i wątki 60–79. Na przykład CPU 0 i 40 to ten sam rdzeń.

**Najważniejsza zasada:** w Proxmoksie `affinity` przypina cały proces maszyny, a nie pojedyncze vCPU. **Decyzja (20.12): jedna maszyna na obu węzłach — Alfred i HPS.** Gość widzi dwa węzły NUMA (2 gniazda po 24 vCPU), pamięć przypinają wpisy `numa0` i `numa1`, a każdy vCPU — skrypt Proxmoksa (*hookscript*). Pozostałe maszyny leżą na jednym węźle. Konfiguracja i polecenia: [newton-przygotowanie.md](newton-przygotowanie.md), rozdz. 3.

| Pula | Rdzenie (+ drugie wątki) | Kto | Pamięć |
| :--- | :--- | :--- | :--- |
| Host | 0–1 (+40–41) | Proxmox, wątki wejścia-wyjścia maszyny Alfreda (przypina je skrypt) | — |
| HPS (w maszynie Alfreda) | 2–6 (+42–46) | usługi HPS-u, 10 vCPU maszyny | węzeł 0, przypięta (80 GB razem z usługami Alfreda) |
| Alfred — węzeł gościa 0 (usługi) | 7–13 (+47–53) | rozpoznawanie mowy (z rdzeniami zarezerwowanymi dla poleceń), bramka audio, orkiestrator, router Gemini, `egress_guard`, Redis, PostgreSQL, Piper; 14 vCPU | węzeł 0, przypięta (80 GB razem z HPS-em) |
| Pula węzła 0 | 14–19 (+54–59) | TrueNAS (12 vCPU; kontroler SATA w chipsecie przy CPU1), OPNsense (12 vCPU) i ingress (4 vCPU; karty sieciowe przy CPU1) | TrueNAS i OPNsense przypięte do węzła 0 |
| Alfred — węzeł gościa 1 (modele) | 26–39 | model ciągły, nocą model nocny; 14 vCPU = 14 wątków `llama.cpp` na rdzeniach fizycznych (generowanie nasyca pamięć już przy ok. 10–12 rdzeniach); drugie wątki 66–75 to 10 zapasowych vCPU maszyny (domyślnie nieużywane; oba gniazda gościa muszą mieć tyle samo vCPU), 76–79 wolne | 80 GB z węzła 1, przypięta |
| Pula węzła 1 | 20–25 (+60–65) | windows-server (12 vCPU), webtop (16 vCPU, decyzja z 20.12), debian-kruchy i docker (po 16, docelowo najwyżej 12) | bez przypięcia: jądro przydziela pamięć lokalnie, a gdy jej zabraknie — z drugiego węzła |

- Wielkość pul to punkt wyjścia. Korekta po pomiarach: jak `llama.cpp` skaluje się z 12, 14, 16 i 18 wątkami (generowanie zwykle nasyca pamięć już przy ok. 10–12 rdzeniach) i jak obciążone są pozostałe maszyny.
- Liczba vCPU maszyny w puli nie powinna przekraczać liczby wątków puli. Więcej vCPU niż wątków spowalnia gościa, zwłaszcza Windows.
- Model nocny działa tylko na węźle 1 (część modeli maszyny Alfreda) — przy zmierzonych 64,7 GB/s to szac. 1,5–3 tokena/s, co wystarcza na noc.

**Budżet pamięci (szac.):**
- **Węzeł 0:** TrueNAS 80 GB, OPNsense 16 GB, ingress 8 GB, HPS ok. 32 GB, usługi Alfreda ok. 48 GB — razem 184 GB z ok. 252 GB węzła (`numactl` podaje 257 811 MB, czyli MiB); reszta dla hosta i części ARC.
- **Węzeł 1:** pozostałe maszyny mają w konfiguracji 128 GB (4 × 32 GB po zmniejszeniu 20.12; z balonem pamięci zwykle używają mniej, ale z czasem mogą zająć całość) i część modeli maszyny Alfreda. Ta ma pamięć przypiętą (`policy=bind`), więc nie sięgnie do węzła 0: gdy węzeł 1 się zapełni, jądro zwalnia pamięć podręczną, a w ostateczności zabija proces (OOM). Dlatego na start 80 GB: 128 + 80 = 208 GB z ok. 252 GB i ok. 20 GB zapasu po odjęciu hosta i części ARC; przy 96 GB zapas spada do kilku GB ([newton-przygotowanie.md](newton-przygotowanie.md), rozdz. 4). Nieprzypięte maszyny przy braku miejsca biorą nowe strony z węzła 0.

**Ustawienia:**
- **Proxmox** — maszyna na jednym węźle:
  ```
  numa: 1
  numa0: cpus=0-<vCPU−1>,hostnodes=<węzeł>,memory=<MB, tyle co memory>,policy=bind
  affinity: <rdzenie i wątki puli>
  ```
  - suma `memory` we wpisach `numaN` równa się `memory` maszyny, a `cpus` obejmują wszystkie vCPU;
  - maszyna Alfreda na dwóch węzłach: `sockets: 2`, wpisy `numa0` (węzeł 0) i `numa1` (węzeł 1) oraz skrypt przypinający każdy vCPU ([newton-przygotowanie.md](newton-przygotowanie.md), rozdz. 3);
  - samo `numa: 1` bez wpisów `numaN` niczego nie przypina — pokazuje tylko gościowi topologię NUMA (potrzebną np. do dokładania pamięci w locie);
  - maszyny nieważne dla Alfreda: `affinity` ich puli i niższa waga (`cpuunits`), bez przypinania pamięci;
  - bez swapu; przezroczyste duże strony (THP) już działają (ok. 211 GB pamięci maszyn na stronach 2 MB), więc stałe strony 1 GB tylko wtedy, gdy pomiar pokaże zysk;
  - automatyczne równoważenie NUMA (`numa_balancing=1`) może zostać — przenosi pamięć nieprzypiętych maszyn bliżej ich procesorów;
  - maszyna Alfreda (z HPS-em) bez KSM (`allow-ksm: 0`) — scalanie stron mogłoby przenosić jej pamięć na drugi węzeł;
  - pamięć podręczna ZFS hosta (ARC) ograniczona do 32 GiB (było 64 GiB; decyzja z 20.12). Gdyby zabrakło pamięci, np. przy starcie maszyny z całą pamięcią zablokowaną (przekazane urządzenie PCI, w przyszłości karta graficzna), można zejść niżej (np. 16 GiB) — polecenia w rozdz. 6.
- **W maszynie Alfreda (węzeł gościa 1, modele):**
  - `llama.cpp` uruchamiany przez `numactl --cpunodebind=1 --membind=1`, z `--threads` równym liczbie vCPU tego węzła (na rdzeniach fizycznych) i z `--mlock` (w `llama.cpp` od wersji `c873d177` nie ma tej opcji; w Dockerze wagi w pamięci procesu, `--load-mode none` — maszyna bez swapu, więc nie wypadną z RAM);
  - pamięć podręczna KV w tmpfs (`--slot-save-path`, `--cache-reuse`).
- **Ruch sieciowy:** rozpoznawanie mowy i bramka audio na węźle 0. Według dokumentacji płyty przy CPU1 są karty sieciowe 10GBase-T (do sprawdzenia), więc strumienie z mieszkania nie przechodzą między gniazdami.

## 3. Pomiary w etapie 0

- **`llama-bench`:**
  - Bocian S 1.0 (Q4_K_M, IQ4_XS) na węźle 1: prompt 512 i 2048 tokenów, generowanie 128 tokenów;
  - Qwen3.8-27B (Q4, Q5, Q6, Q8) na węźle 1 oraz rozłożony na dwa węzły.
- **Przepustowość pamięci każdego węzła** (np. `stream` albo Intel MLC) — konfiguracja modułów ma na nią duży wpływ (rozdz. 5).
  - Pierwszy pomiar (20.12, `sysbench`, 1 wątek, zapis, blok 256 MB): ok. 6,9 GB/s. To typowy wynik jednego rdzenia Broadwella, który sam nie nasyci kontrolera pamięci; o szybkości modeli mówi dopiero test na wszystkich rdzeniach węzła.
  - Polecenie (po `apt install numactl`; blok musi być większy niż pamięć podręczna L3 procesora, czyli 50 MB):
    `numactl --cpunodebind=1 --membind=1 sysbench memory --threads=20 --memory-scope=local --memory-block-size=256M --memory-total-size=0 --memory-oper=read --time=30 run`
    — to samo z `--memory-oper=write`, dla węzła 0 (`--cpunodebind=0 --membind=0`) oraz krzyżowo (`--cpunodebind=1 --membind=0`), żeby zobaczyć koszt pamięci z drugiego gniazda.
  - Oczekiwane (szac.): odczyt ok. 50–65 GB/s na węzeł, zapis ok. 30–45 GB/s, odczyt z pamięci drugiego gniazda ok. 20–35 GB/s. Na węźle 0 wynik może być nieco niższy, bo działają tam maszyny wirtualne.
  - **Pomiar z 20.12:** odczyt na węźle 1, 20 wątków — 61 708 MiB/s, czyli ok. 64,7 GB/s (84% teoretycznych 76,8 GB/s), mimo działających maszyn wirtualnych. To górna granica oczekiwań.
- **Obciążenie gniazda 1** przy 6 węzłach audio i ciągłej transkrypcji: czy zostaje zapas dla poleceń.
- **Czasy:** przyrost L2 i pierwsze słowo trybu awaryjnego z pamięcią podręczną KV.
- **Przebieg nocny** na próbce danych i szacunek czasu głębokiej przebudowy.

**Polecenia w maszynie Alfreda (VM 107, od 20.12).** Część modeli to vCPU 24–37 (rdzenie hosta 26–39), część usług — vCPU 0–23 (węzeł 0), zapasowe drugie wątki — vCPU 38–47. `--physcpubind=24-37` pilnuje, żeby wątki trafiły na rdzenie fizyczne; gość nie wie, że vCPU 38–47 to drugie wątki tych samych rdzeni.

1. Przepustowość pamięci (sprawdza też, czy węzły gościa odpowiadają węzłom hosta — pamięć z drugiego węzła powinna być wyraźnie wolniejsza):
   ```bash
   sudo apt install -y sysbench
   S="sysbench memory --memory-scope=local --memory-block-size=256M --memory-total-size=0 --memory-oper=read --time=20"
   numactl --physcpubind=24-37 --membind=1 $S --threads=14 run | grep transferred   # modele, pamięć lokalna
   numactl --physcpubind=0-23 --membind=0 $S --threads=24 run | grep transferred    # HPS i usługi, pamięć lokalna
   numactl --physcpubind=24-37 --membind=0 $S --threads=14 run | grep transferred   # rdzenie węzła 1, pamięć węzła 0
   ```
   Oczekiwane (szac.): ok. 50–62 GB/s, ok. 45–60 GB/s i ok. 20–35 GB/s.

   **Wynik (20.12, 20:55):** 58 882 MiB/s, czyli **61,7 GB/s** na części modeli (14 wątków — 95% wyniku hosta z 20 wątkami), 59 226 MiB/s, czyli **62,1 GB/s** na części HPS-u i usług (24 wątki), oraz 28 779 MiB/s, czyli **30,2 GB/s** z pamięci drugiego węzła. Narzut maszyny wirtualnej jest pomijalny, a przypięcie działa: pamięć z drugiego węzła byłaby dla modeli o połowę wolniejsza. Szac. górna granica generowania z samej przepustowości: Bocian S w Q4 ok. 30–35 tokenów/s, Qwen3.8-27B ok. 3,7 (Q4) i 2,1 (Q8) — w praktyce zwykle 50–80% tego.
2. Budowa `llama.cpp` (na CPU, z instrukcjami procesora hosta):
   ```bash
   sudo apt install -y build-essential cmake git libcurl4-openssl-dev pipx
   sudo mkdir -p /srv/llama.cpp /srv/models && sudo chown $USER: /srv/llama.cpp /srv/models
   git clone https://github.com/ggml-org/llama.cpp /srv/llama.cpp
   cd /srv/llama.cpp && cmake -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build -j 24 --target llama-bench llama-cli llama-server
   ```
3. Modele (ok. 76 GB): Bocian S 1.01 — jeden model w dwóch plikach: wagi IQ3_S (18,4 GB) i osadzenia warstwowe `ple-Q4_0` (11,5 GB, bez tokenizera; w repozytorium nie ma Q4_K_M ani pliku `mmproj`) — oraz Qwen3.8-27B w UD-Q4_K_M (16,6 GB) i Q8_0 (29 GB):
   ```bash
   pipx install huggingface_hub
   for r in localhost-pl/Bocian-35B-A3B-GGUF unsloth/Qwen3.8-27B-GGUF; do echo "== $r"; python3 -c 'import sys,json,urllib.request; d=json.load(urllib.request.urlopen("https://huggingface.co/api/models/"+sys.argv[1]+"?blobs=true")); [print("%s  %.1f GB" % (s["rfilename"], s.get("size",0)/1e9)) for s in d.get("siblings",[]) if s["rfilename"].endswith(".gguf")]' $r; done
   ~/.local/bin/hf download localhost-pl/Bocian-35B-A3B-GGUF Bocian-S-1.01-IQ3_S.gguf Bocian-S-1.01-ple-Q4_0.gguf --local-dir /srv/models/bocian
   ~/.local/bin/hf download unsloth/Qwen3.8-27B-GGUF Qwen3.8-27B-UD-Q4_K_M.gguf Qwen3.8-27B-Q8_0.gguf --local-dir /srv/models/qwen
   ls -lh /srv/models/*
   ```
   Repozytoria według wyszukiwania z 20.12 — przed pobraniem sprawdzić, że to oficjalne źródła. Bocian jest na Hugging Face w dwóch postaciach: GGUF (gotowe kwantyzacje dla `llama.cpp` — ta jest potrzebna) i bez GGUF (`localhost-pl/Bocian-35B-A3B`, pełna precyzja ok. 70 GB — dla GPU albo do własnej kwantyzacji, na razie niepotrzebna). Pierwsze polecenie wypisuje pliki GGUF obu repozytoriów z rozmiarami (lista z 20.12: Bocian — tylko IQ3_S i `ple-Q4_0`; Qwen — m.in. UD-Q4_K_M, Q8_0, UD-Q5 i UD-Q6, plik `MTP` do dekodowania spekulatywnego i `mmproj` do obrazu). Pobieranie podaje nazwy plików wprost; przy wzorcach każdy wymaga osobnego `--include`, bo kolejne słowa `hf` traktuje jak nazwy plików. Jeśli repozytorium wymaga zgody na warunki, najpierw `~/.local/bin/hf auth login`.
4. `llama-bench` na węźle 1. Przed każdym testem `dd … iflag=nocache count=0` usuwa plik modelu z pamięci podręcznej plików (bez uprawnień roota). Dzięki temu przy wczytywaniu (`mmap`) strony wag trafiają na węzeł 1 (`--membind=1`), a nie zostają na węźle 0, gdzie mogły trafić przy pobieraniu. Opcji `-mmp` obecna wersja `llama-bench` nie ma (20.12):
   ```bash
   cd /srv/llama.cpp
   for f in /srv/models/bocian/*.gguf; do dd if=$f iflag=nocache count=0 status=none; numactl --physcpubind=24-37 --membind=1 build/bin/llama-bench -m $f -t 10,12,14 -p 512,2048 -n 128 -r 2; done
   numactl --physcpubind=24-47 --membind=1 build/bin/llama-bench -m /srv/models/bocian/Bocian-S-1.01-IQ3_S.gguf -t 24 -p 512 -n 128 -r 2      # z drugimi wątkami
   for f in /srv/models/qwen/*.gguf; do dd if=$f iflag=nocache count=0 status=none; numactl --physcpubind=24-37 --membind=1 build/bin/llama-bench -m $f -t 14 -p 512 -n 128 -r 2; done
   ```
   Oczekiwane (szac., rozdz. 5): Bocian S — ok. 15–25 tokenów/s generowania (`tg128`); Qwen3.8-27B — ok. 2,5–3 tokena/s w Q4 i ok. 1,5–2 w Q8.

   **Wynik Qwen3.8-27B (20.12, 22:00; `llama.cpp` ddf699022, 14 rdzeni, pamięć węzła 1):**

   | Wersja | Rozmiar | Wczytywanie promptu (`pp512`) | Generowanie (`tg128`) |
   | :--- | :--- | :--- | :--- |
   | Q8_0 | 29,0 GB | 9,02 tokena/s | 1,96 tokena/s |
   | UD-Q4_K_M | 16,6 GB | 12,01 tokena/s | 2,89 tokena/s |

   - Generowanie zgadza się z szacunkiem i ogranicza je pamięć: Q8_0 czyta ok. 57 GB/s, czyli ok. 92% zmierzonej przepustowości; Q4_K_M — ok. 48 GB/s (rozpakowywanie Q4 kosztuje już trochę obliczeń).
   - Wczytywanie promptu ogranicza moc obliczeniowa 14 rdzeni Broadwella (ok. połowa ich teoretycznej mocy) — to najwolniejsza część. Przy 20–60 tys. tokenów dziennego wejścia samo wczytanie trwa szac. ok. 30–110 min, a z generowaniem 5–10 tys. tokenów cały nocny przebieg ok. 1–3,5 h. Mieści się w nocy; głęboka przebudowa — kilka nocy, jak w założeniach.
   - Wybór wersji: Q5–Q6 (ok. 20–22 GB) jako kompromis między jakością Q8, szybkością Q4 i pamięcią (Bocian zajmuje ok. 30 GB). Do sprawdzenia: dekodowanie spekulatywne z plikiem `MTP` z repozytorium Qwena.

   **Wynik (20.12):** Bocian się nie wczytał. Z samym plikiem IQ3_S `llama.cpp` zgłasza brak tensora `per_layer_token_embd.weight`, a plik `ple-Q4_0` nie ma tokenizera (`tokenizer.ggml.model`) — to osadzenia warstwowe tego samego modelu, a nie osobny model. Według karty modelu osadzenia ładuje się opcją `--ple`, a `llama.cpp` wymaga dołączonej do modelu poprawki `nvfp4_act_sat.patch` (bez niej model pisze zepsuty tekst) i jest skrypt `run_bocian.sh`. Kolejność: pobrać poprawkę i skrypt, przejrzeć je (ten kod będzie przetwarzał surowe transkrypcje), nałożyć poprawkę, przebudować i zmierzyć z `--ple`; w `llama-server` jest też `--lazy-mode` (osadzenia czytane z dysku na żądanie) i `--spec-type draft-mtp` (dekodowanie spekulatywne z głowicą MTP).

   **Przegląd (20.12):** poprawka dodaje 115 linii obliczeń w `src/llama-graph.*` i `src/llama-model.*`, bez sieci i uruchamiania poleceń; skrypt uruchamia `llama-server` tylko na 127.0.0.1:18080 (`--reasoning off` przy `BOCIAN_THINK=off`, próbkowanie `--temp 0.6 --min-p 0.1`). Poprawka nie pasuje do bieżącej wersji `llama.cpp` — tylko do `c873d177` z karty modelu, więc Bocian dostaje osobną kopię `llama.cpp` (drugie drzewo robocze tego samego repozytorium). `llama-bench` w wersji autorów nie ma `--ple`, a `llama-batched-bench` przyjmuje `--ple`, ale nie wczytuje tego pliku (próba z 20.12) — Bociana mierzy się więc tylko przez `llama-server` (skrypt `/tmp/speed.py` i funkcja `test_bocian`, niżej). To i tak sposób, w jaki model będzie działał w Alfredzie. Budowa na vCPU 0–23, żeby nie przeszkadzać pomiarom na 24–37:
   ```bash
   git -C /srv/llama.cpp worktree add /srv/llama.cpp-bocian c873d177e151c955207439730fa5b6664d7ad5e0
   cd /srv/llama.cpp-bocian && git apply --check /srv/models/bocian/nvfp4_act_sat.patch && git apply /srv/models/bocian/nvfp4_act_sat.patch
   cmake -B build -DCMAKE_BUILD_TYPE=Release && taskset -c 0-23 cmake --build build -j 24 --target llama-server
   M=/srv/models/bocian/Bocian-S-1.01-IQ3_S.gguf; P=/srv/models/bocian/Bocian-S-1.01-ple-Q4_0.gguf
   dd if=$M iflag=nocache count=0 status=none; dd if=$P iflag=nocache count=0 status=none
   # pomiar: llama-server z --ple i zapytania do /completion (wyniki niżej)
   ```

   **Wynik Bociana (20.12, 22:55):** `llama-server` z poprawką (wersja `c873d177`), 14 rdzeni, osadzenia warstwowe czytane na żądanie (`--lazy-mode auto`), bez myślenia — wczytywanie promptu **45 tokenów/s** (722 tokeny), generowanie **9,2 tokena/s** (128 tokenów). Polszczyzna poprawna (poprawka działa), ale model zmyśla fakty (napisał, że Wrocław leży na obrzeżach Gór Sowich i Stołowych) — nie jest źródłem wiedzy, wiedza ogólna idzie do Gemini (pkt 3.3.A). Generowanie jest wolniejsze od szacunku (15–25) — ogranicza je raczej moc obliczeń niż pamięć: kwantyzacja IQ3_S, warstwy rekurencyjne i obliczenia z poprawki. Skutki (szac.): przyrost L2 (ok. 600 tokenów wejścia, 150 wyjścia) ok. 30 s — w kryterium 60 s; podpowiedź Wingmana z zapamiętanym prefiksem ok. 15–20 s — na granicy kryterium 20 s. Do sprawdzenia: dekodowanie spekulatywne z głowicą MTP (`--spec-type draft-mtp`), 24 wątki z drugimi wątkami rdzeni i osadzenia w całości w RAM (`--lazy-mode off`).

   **Warianty Bociana (20.12, 23:00; `llama-server`, prompt ok. 700 tokenów, generowanie zwykłego tekstu):**

   | Wariant | Wczytywanie promptu | Generowanie |
   | :--- | :--- | :--- |
   | 14 rdzeni (vCPU 24–37) | 45,1 tokena/s | 9,5 tokena/s |
   | 24 wątki z drugimi wątkami rdzeni (vCPU 24–47) | 39,2 tokena/s | 8,9 tokena/s |
   | 14 rdzeni, osadzenia w całości w RAM (`--lazy-mode off`) | 44,5 tokena/s | 9,5 tokena/s |
   | 14 rdzeni, dekodowanie spekulatywne MTP (`--spec-type draft-mtp`) | 42,3 tokena/s | 7,0 tokena/s |

   - Drugie wątki rdzeni szkodzą — wątki `llama.cpp` tylko na rdzeniach fizycznych; zapasowe vCPU 38–47 nie przydadzą się modelom.
   - MTP spowalnia: przy ograniczeniu mocą obliczeń sprawdzenie kilku przewidzianych tokenów kosztuje tyle obliczeń, co ich zwykłe wygenerowanie, a dochodzi praca głowicy.
   - Osadzenia czytane z dysku na żądanie nie kosztują nic — zostają na żądanie, więc model ciągły zajmuje ok. 19–20 GB zamiast 30 GB.
   - **Skalowanie (20.12, 23:10):** 10 wątków — prompt 35,5 i generowanie 8,7 tokena/s; 12 — 41,2 i 8,9; 14 — 45,1 i 9,5; powtórzony test 24 wątków — 44,1 i 9,4 (rozrzut między pomiarami ok. 5–10%, więc drugie wątki rdzeni raczej nic nie dają). Wczytywanie promptu rośnie z liczbą rdzeni (z 10 do 14 — 1,27 razy), generowanie prawie wcale (1,09 razy). Generowanie nie jest też ograniczone pamięcią: przy 9,5 tokena/s model czyta ok. 15 GB/s z 61,7 możliwych. Hamuje je narzut na każdy token: wiele małych operacji (eksperci o szerokości 512, warstwy rekurencyjne, synchronizacja wątków) i niskie taktowanie pojedynczego rdzenia Broadwella. Więcej rdzeni nie przyspieszy więc pojedynczej odpowiedzi; może za to pozwolić obsługiwać kilka zapytań naraz prawie bez straty szybkości każdego (do sprawdzenia: serwer z kilkoma gniazdami `-np` i zapytania równoległe).
   - Inna wersja niż IQ3_S (np. Q4_0) mogłaby liczyć się szybciej, ale autorzy jej nie udostępniają.
   - **Długi prompt (20.12, 23:15):** 2072 tokeny — 44,1 tokena/s, 4142 tokeny — 43,0 tokena/s. Szybkość nie spada z długością (warstwy rekurencyjne i rzadka uwaga), ale wczytanie 2 tys. tokenów trwa ok. 47 s, a 4 tys. — ok. 96 s. Podpowiedź Wingmana zmieści się w 20 s tylko ze stałym prefiksem w pamięci podręcznej i krótką częścią zmienną (do ok. 300–400 nowych tokenów: ok. 7–9 s wczytania i ok. 9 s generowania 80 tokenów). Do sprawdzenia, czy zapamiętany prefiks działa przy warstwach rekurencyjnych — w modelach hybrydowych `llama.cpp` zwykle wykorzystuje tylko identyczny początek promptu.
   - **Kilka zapytań naraz (serwer z `-np 4`):** 1 zapytanie — 9,2 tokena/s; 2 naraz — po 6,7 (razem 13,5); 4 naraz — po 4,4 (razem 17,7). Łączna przepustowość rośnie prawie dwukrotnie, ale każde zapytanie zwalnia. Wniosek: zadania w tle (przyrosty L2, streszczenia wiadomości) mogą iść równolegle, a ścieżka krytyczna (Wingman, tryb awaryjny) — sama: orkiestrator wstrzymuje albo ogranicza zadania w tle, gdy działa zapytanie pilne.
   - **Dwa procesy Bociana na tych samych 14 rdzeniach (20.12, 23:30; `-t 7 -tb 14`, po dwa miejsca):** jeden proces sam — prompt 45,9, generowanie 6,9 tokena/s; 2 zapytania (po jednym na proces) — po 6,2, razem 12,3 (gorzej niż jeden proces: 13,5); 4 zapytania — test nie skończył się po 15 min. 28 wątków na 14 vCPU dostaje po pół procesora, a wątki `llama.cpp` czekają na siebie aktywnie, więc dwa procesy na tych samych rdzeniach przeszkadzają sobie, aż do zablokowania. Zasada: jeden proces modelu na zestaw rdzeni; więcej zapytań naraz — przez miejsca w jednym serwerze (`-np`). vCPU 38–47 to drugie wątki tych samych rdzeni (bez zysku), a vCPU 0–23 należą do HPS-u i usług Alfreda — dodatkowy proces na nich wchodzi w grę najwyżej nocą, gdy te usługi są mało obciążone (do zmierzenia po ich uruchomieniu; Bocian czyta tylko ok. 15 GB/s, więc wagi z pamięci drugiego węzła mogą wystarczyć).
   - **Drugi proces na rdzeniach usług (20.12, 23:40):** pierwszy proces na 14 rdzeniach modeli (`-np 2`), drugi na 7 rdzeniach fizycznych części usług (vCPU 10–16, `-t 7`, wagi z pamięci węzła 1). 1 zapytanie — 9,0 tokena/s; 2 (po jednym na proces) — po 5,9, razem 11,8 (gorzej niż jeden proces: 13,5 — proces czytający pamięć drugiego węzła spowalnia też pierwszy); 4 — po 4,9, razem 19,7 (o 11% więcej niż jeden proces). Zysk jest mały, a rdzenie należą do HPS-u i usług, więc w dzień — jeden proces. Granicą dla Bociana na tym procesorze jest ok. 18–20 tokenów/s łącznie i ok. 9,5 na jedno zapytanie; więcej da dopiero karta graficzna. Przepustowość i tak wystarcza (szac. 30–100 tys. tokenów zadań w tle dziennie to ok. 0,5–3 h pracy modelu) — ograniczeniem jest czas pojedynczej odpowiedzi, którego dodatkowe procesy nie skracają.
   - **Noc:** Bocian i Qwen to dwa procesy. Na tych samych rdzeniach naraz przeszkadzałyby sobie jak w teście dwóch procesów, więc orkiestrator nie uruchamia ich jednocześnie: w czasie nocnego przebiegu Qwena zadania Bociana czekają, a pilne (np. tryb awaryjny) idą przez Bociana na rdzeniach usług (vCPU 10–16) — dom śpi, rozpoznawanie mowy i HPS mają wtedy mało pracy.
   - **Docker, Q4_K_M — pamięć podręczna promptu (22.12, `deploy/alfred-vm/tools/cache-test.sh`):** pierwsze pytanie z promptem systemowym 2127 tokenów — 41,3 s (51,6 tokena/s); drugie z tym samym początkiem — serwer wziął 2102 tokeny z pamięci i przetworzył tylko 25 (0,8 s); po dwóch obcych zapytaniach, które zajęły oba sloty, znowu 25 tokenów (0,8 s) — stan wrócił z pamięci podręcznej w RAM. Większa partia przy wczytywaniu (`-ub 2048` zamiast 512) nic nie zmienia (41,4 s), więc wczytywanie promptu ogranicza co innego niż mnożenia macierzy ekspertów (szac. warstwy rekurencyjne). Duże strony pamięci działają: `AnonHugePages` ≈ `Rss` procesu (THP `always`).
   - **Docker, Q4_K_M — test umiejętności (22.12, `bench/llm/skills_test.py`):** 24 zapytania takie jak z orkiestratora w 4,4 min; wczytywanie promptu ok. 50 tokenów/s, generowanie 12,5 tokena/s (IQ3_S: 9,2). Prompt systemowy z narzędziami (1293 tokeny) wczytany raz w 24,7 s; kolejne polecenia i pytania przetwarzają tylko ostatnią wiadomość (80–230 tokenów, 2–4,6 s) i są gotowe w całości w 2,7–8,1 s; wywołanie narzędzia to 27–74 tokeny wyjścia (2–6 s), trzy produkty na liście zakupów naraz — 12,6 s. Zadania w tle: 2–28 s na zadanie (ocena TAK/NIE ok. 2 s, przyrost L2 28 s). Po zmianie promptu systemowego (ponowny test) serwer wziął z pamięci 777 tokenów opisu narzędzi, który szablon Bociana stawia przed tekstem promptu — pierwsze polecenie 15,7 s zamiast 29,6 s.

**Ocena responsywności (20.12, szac.; cele z DESIGN.md pkt 1.9).** Modele lokalne nie są na ścieżce krytycznej poleceń ani pytań — szybkość Bociana dotyczy głównie zadań w tle:

| Sytuacja | Kto odpowiada | Szac. czas do pierwszej reakcji | Cel z pkt 1.9 |
| :--- | :--- | :--- | :--- |
| Polecenie domowe („zgaś światło”) | lokalnie bez modelu językowego: rozpoznawanie mowy, dopasowanie polecenia, Home Assistant | ok. 0,5–1,5 s | dżingiel ≤ 1,0 s (mediana) / 1,8 s |
| Pytanie, rozmowa | Gemini z kontekstem przygotowanym wcześniej w tle | ok. 1–3 s do pierwszych słów | ≤ 2,0 / 3,5 s; wtrącenie po 1,2 s |
| Brak Gemini (tryb awaryjny) | Bocian z zapamiętanym początkiem promptu i zmienną końcówką | ok. 1–3 s do pierwszych słów przy końcówce do ok. 100 tokenów (zmierzone 22.12: 25 tokenów w 0,8 s; końcówka 80–230 tokenów w 2–4,6 s, cała krótka odpowiedź albo polecenie w 2,7–8,1 s); szac. 6–14 s z faktami do pytania na 300–700 tokenów; potem ok. 12 tokenów/s — szybciej, niż Alfred mówi | pierwsze słowo ≤ ok. 5 s (rozdz. 4) — tylko przy krótkiej końcówce |
| Pytanie o dosłowną treść rozmów (surowe transkrypcje nie mogą trafić do Gemini) | Bocian z dłuższym kontekstem | kilkanaście–kilkadziesiąt sekund — Alfred zapowiada, że sprawdza | wtrącenie po 1,2 s |
| Podpowiedź Wingmana | Bocian | 7–14 s (zmierzone 22.12; nie jest odpowiedzią na pytanie) | ≤ 20 s |
| Przyrosty L2, streszczenia, noc | Bocian i Qwen w tle | bez wpływu na rozmowę | L2 ≤ ok. 60 s (rozdz. 4) |

Do potwierdzenia pomiarami z etapu 0 (rozpoznawanie mowy, czas pierwszego tokenu Gemini, pierwszy dźwięk ElevenLabs, opóźnienie VPN) i w etapie 2. Warunki: zadania w tle ustępują pilnym zapytaniom, a stała część promptu modelu ciągłego jest zapamiętana.

**Bielik zamiast Bociana? (21.12, szac. z pomiarów Qwena na tych samych rdzeniach).** Model gęsty przy każdym generowanym tokenie czyta wszystkie wagi, więc jego szybkość wynika z rozmiaru pliku i przepustowości zmierzonej dla Qwen3.8-27B (ok. 57 GB/s w Q8_0, ok. 48 GB/s w Q4_K_M); wczytywanie promptu rośnie z liczbą parametrów. Bocian (MoE) czyta przy tokenie tylko ok. 1,3–1,5 GB wag, czyli wykorzystuje ok. 13–14 GB/s z ok. 62 GB/s — ogranicza go moc obliczeniowa (8 małych ekspertów na token, rozpakowywanie IQ3_S na AVX2, warstwy rekurencyjne, poprawka aktywacji), a nie pamięć.

| Model | Aktywne parametry na token | Plik | Generowanie (tokeny/s) | Wczytywanie promptu (tokeny/s) | Polski |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Bocian S 1.01 (zmierzone) | ok. 3 mld z 35 (MoE) | IQ3_S 18,4 GB i osadzenia `ple` | 9,2–9,5 | ok. 45 | poprawny, ale zmyśla fakty |
| Bielik 11B v3.2, Q8_0 | 11,2 mld (gęsty) | 11,9 GB | ok. 4,5–5 | ok. 22 | najlepszy w tej wielkości |
| Bielik 11B v3.2, Q4_K_M | 11,2 mld | 6,7 GB | ok. 6,5–7,5 | ok. 29 | nieco słabszy niż Q8_0 |
| Bielik-Minitron 7B v3.0, Q8_0 / Q4_K_M | 7,35 mld (przycięty i dodestylowany Bielik 11B v3.0) | ok. 7,8 / 4,5 GB | ok. 7 / 10–11 | ok. 33 / 45 | według autorów ok. 90% jakości Bielika 11B v3.0; wariant PL-Minitron z polskim tokenizerem |
| Bielik-4.5B v3, Q8_0 / Q4_K_M | ok. 4,8 mld | ok. 5,1 / 3,0 GB | ok. 10–11 / 14–16 | ok. 50 / 60 | bardzo dobry jak na rozmiar (według autorów na poziomie wielu modeli 7–14B); polski tokenizer APT4 |
| Bielik-1.5B v3, Q8_0 | ok. 1,6 mld | ok. 1,7 GB | ok. 25–30 | ok. 100–150 | tylko proste zadania (klasyfikacja, krótka ekstrakcja) |

- Bielik 11B bez dekodowania spekulatywnego spowolniłby Alfreda: generowanie ok. 20–50% wolniejsze, wczytywanie promptu ok. 35–50% wolniejsze.
- **Bielik 11B z DFlash** (21.12, według wyszukiwania): SpeakLeash udostępnia modele szkicujące DFlash dla Bielika 11B v3.1 i v3.2 (także GGUF), a `llama.cpp` je obsługuje (`--spec-type draft-dflash`; sprawdzić w naszej wersji: `llama-server --help | grep -i dflash`). Model gęsty na CPU czeka na pamięć, więc sprawdzenie kilku tokenów szkicu kosztuje niewiele więcej niż wygenerowanie jednego — inaczej niż u Bociana, którego ogranicza moc obliczeniowa (MTP go spowolniło). Szac. ok. 8–12 tokenów/s w Q4_K_M (zależnie od trafności szkicu dla polskiego tekstu), czyli generowanie porównywalne z Bocianem. Wczytywanie promptu zostaje jednak ok. 22–29 tokenów/s, a w zadaniach w tle (przyrosty L2, streszczenia, wyciąganie faktów) wejście jest wielokrotnie dłuższe niż wyjście, więc tam Bocian zostaje szybszy; zbliżone byłyby odpowiedzi trybu awaryjnego (krótkie nowe wejście, dłuższa odpowiedź).
- Bielik 11B ma sens, jeśli test jakości (DESIGN.md, sekcja 6 pkt 18) pokaże wyraźną przewagę — np. w nocnych streszczeniach (ok. 2,5 razy szybszy od Qwen3.8-27B) albo w trybie awaryjnym z DFlash.
- **Bielik-One** (SpeakLeash, listopad 2026) to nie model do pisania tekstu, tylko rodzina modeli decyzyjnych: 4B (na bazie Qwen3.5-4B), 7B (Bielik-Minitron) i 11B (Bielik 11B v3). Zwraca decyzję z rozkładem prawdopodobieństw z osobnych głowic decyzyjnych (np. obsługa zgłoszeń, moderacja, wstępna ocena dokumentów). Modele są gęste, więc szybkość jak modeli bazowych, a decyzja to praktycznie samo wczytanie wejścia: szac. ok. 50–70 tokenów/s dla 4B i ok. 22–29 dla 11B na 14 rdzeniach — wiadomość z 300 tokenów to ok. 5 s (4B) albo 10–14 s (11B), a Bocian odpowie na to samo pytanie w ok. 7 s. Na CPU nie przyspiesza więc decyzji; zyskiem jest skalibrowane prawdopodobieństwo (progi: decyzja automatyczna albo przekazanie wyżej). Głowice decyzyjne działają z dodatkiem SpeakLeash do vLLM — `llama.cpp` ich nie obsługuje, oficjalnych plików GGUF nie ma, a vLLM na Broadwellu (tylko AVX2, bez bf16) byłby wolny i ciężki. Kandydat na stopień 4 kaskady ([optymalizacja.md](optymalizacja.md)), gdy będzie karta graficzna. Dziś podobny efekt daje Bocian z prawdopodobieństwami tokenów (`n_probs` przy odpowiedzi jednym tokenem; gorzej skalibrowane), a stałe kategorie — klasyfikatory na osadzeniach (milisekundy).
- **Bielik-Minitron 7B v3.0** (21.12, według wyszukiwania; oficjalne GGUF) to pierwszy Bielik, który na tym CPU dorównuje Bocianowi: w Q4_K_M generowanie ok. 10–11 tokenów/s i wczytywanie promptu ok. 45 (Q6_K szac. ok. 8 i 38). Wariant Bielik-PL-Minitron ma polski tokenizer, więc ten sam polski tekst to mniej tokenów — w słowach na sekundę może być szybszy od Bociana. Który model lepiej robi zadania Alfreda (przyrosty L2, JSON, odmiana imion), rozstrzygnie dopiero test jakości.
- **Modele v3 Small** (1.5B i 4.5B, na bazie Qwen2.5) mają polski tokenizer APT4. Bielik-4.5B v3 jest szybszy od Bociana (generowanie ok. 1,5 raza, prompt ok. 1,3 raza w Q4_K_M) i według autorów dorównuje wielu modelom 7–14B — kandydat na mały model kaskady (krótkie decyzje, ekstrakcja, wstępne przyrosty L2, [optymalizacja.md](optymalizacja.md)), np. jako drugi proces na rdzeniach usług obok Bociana, po pomiarze ich obciążenia. Bielik-1.5B v3 — tylko proste zadania.
- **Test (21.12):** [bench/llm](../bench/llm/README.md) — Bocian S, Bielik-Minitron 7B v3.0 i Bielik-4.5B v3 w kwantyzacji jak Bocian (IQ3_S albo najbliższa 3-bitowa): `llama-bench`, szybkość na serwerze w tokenach i słowach na sekundę oraz 16 polskich zadań Alfreda z kontrolami automatycznymi i raportem do oceny na ślepo.
- **Wynik `llama-bench` (21.12, 11:10; `llama.cpp` ddf699022, 14 rdzeni, pamięć węzła 1).** Oficjalne repozytoria SpeakLeash nie mają kwantyzacji 3-bitowych, więc IQ3_S jest własne (macierz ważności z polskiej Wikipedii); Bielik-4.5B nie ma też oficjalnego Q4_K_M. Ostatnia kolumna: ile GB wag model czyta na sekundę przy generowaniu (rozmiar pliku × szybkość):

  | Model i kwantyzacja | Plik | Prompt 512 | Prompt 2048 | Generowanie 128 | Odczyt wag |
  | :--- | :--- | :--- | :--- | :--- | :--- |
  | Bielik-4.5B v3, IQ3_S (własne) | 1,94 GiB | 56,9 | 52,6 | 6,73 | ok. 14 GB/s |
  | Bielik-4.5B v3, Q8_0 | 4,71 GiB | 45,9 | 43,5 | 9,83 | ok. 50 GB/s |
  | Bielik-Minitron 7B v3.0, IQ3_S (własne) | 3,06 GiB | 38,7 | 36,1 | 4,37 | ok. 14 GB/s |
  | Bielik-Minitron 7B v3.0, Q4_K_M | 4,19 GiB | 43,0 | 40,1 | 10,95 | ok. 49 GB/s |
  | Bielik-Minitron 7B v3.0, Q8_0 | 7,40 GiB | 30,5 | 29,0 | 6,59 | ok. 52 GB/s |
  | Bocian S 1.01, IQ3_S (serwer, 21.12) | 18 GB, aktywne ok. 1,3–1,5 GB na token | 45,3 (722 tokeny) | 43,0 (4142 tokeny, 20.12) | 9,6 | ok. 13–14 GB/s |

  - **IQ3_S na Broadwellu ogranicza moc obliczeniowa:** wszystkie trzy modele w IQ3_S czytają tylko ok. 14 GB/s wag, a w Q4_K_M i Q8_0 — ok. 49–52 GB/s, blisko zmierzonych 62 GB/s. Dlatego Minitron w IQ3_S generuje 2,5 raza wolniej niż w Q4_K_M, choć plik jest mniejszy. Wczytywanie promptu (liczone partiami) IQ3_S tak nie spowalnia.
  - **Szacunki się potwierdziły:** Minitron Q4_K_M — 10,95 i 43 tokeny/s (szac. 10–11 i 45), Q8_0 — 6,59 i 30,5 (szac. 7 i 33); Bielik-4.5B Q8_0 — 9,83 i 45,9 (szac. 10–11 i 50).
  - **Bocian czyta wagi tak samo wolno (ok. 14 GB/s), więc jego szybkość ogranicza format IQ3_S, a nie budowa MoE.** Q4_K potrafi prawie dokładnie zapisać wartości IQ3_S (16 poziomów ±1…±15 razy skala bloku), więc przepakowanie Bociana z IQ3_S do Q4_K_M (`llama-quantize --allow-requantize`) powinno zachować jakość i przyspieszyć generowanie szac. 1,5–2 razy (ok. 1,8 GB aktywnych wag na token przy ok. 49 GB/s to do ok. 27 tokenów/s, zanim dojdą narzuty MoE). **Wynik (21.12, [bench/llm](../bench/llm/README.md)):** generowanie 12,4 tokena/s zamiast 9,4 (1,32 raza), prompt 52,0 zamiast 45,2 (1,15 raza) — mniej niż szacunek, przy tej samej jakości (niżej); plik ma 22,0 GB zamiast 18,4.
  - Bieliki: Minitron w Q4_K_M (najszybszy i bez strat jakości jak IQ3_S); Bielik-4.5B w Q8_0 albo we własnym Q4_K_M.
  - **Na serwerze i w słowach (21.12; prompt „Wrocław to miasto nad Odrą.” × 80, czyli 480 słów, i 128 tokenów wyjścia):** Bocian IQ3_S — 722 tokeny, prompt 45,3 tokena/s (25,1 słowa/s), generowanie 9,6 (5,5 słowa/s); Bielik-4.5B Q8_0 — 562 tokeny, 45,3 (32,3 słowa/s) i 9,4 (6,6 słowa/s); Bielik-4.5B IQ3_S — 53,9 (38,4 słowa/s) i 6,6; Minitron IQ3_S — 881 tokenów, 37,4 (17,0 słowa/s) i 4,0. Polski tokenizer Bielika-4.5B (APT4) zapisuje ten tekst w 1,17 tokenu na słowo, Bocian w 1,50, a Minitron (tokenizer Mistrala) w 1,84. Przy tej samej liczbie tokenów na sekundę Bielik-4.5B czyta więc polski tekst o ok. 29% szybciej niż Bocian, a Minitron o ok. 18% wolniej.
- **Wynik testu jakości (21.12, seria 2; [raport](../bench/llm/results/report.md)).** 16 polskich zadań Alfreda, 91 kontroli automatycznych (9 z nich to wywołania narzędzi), to samo próbkowanie dla wszystkich, JSON bez gramatyki serwera. Szybkość z serwera (`speed.py`) w słowach na sekundę, bo modele mają różne tokenizery:

  | Model i kwantyzacja | Kontrole | Bez narzędzi (82) | Narzędzia (9) | Czas 16 zadań | Prompt / generowanie (słowa/s) |
  | :--- | :--- | :--- | :--- | :--- | :--- |
  | Bocian S 1.01, IQ3_S | 86 (95%) | 77 (94%) | 9 | 4,2 min | 25,0 / 5,4 |
  | Bocian S 1.01, Q4_K_M (przepakowane z IQ3_S)¹ | 73 (80%) | 64 (78%) | 9 | 3,5 min | 28,8 / 6,4 |
  | Bielik-Minitron 7B, Q4_K_M | 72 (79%) | 72 (88%) | 0 | 3,7 min | 18,9 / 3,6 |
  | Bielik-Minitron 7B, Q8_0 | 71 (78%) | 71 (87%) | 0 | 5,5 min | 13,6 / 2,6 |
  | Bielik-4.5B v3, Q4_K_M (własne) | 68 (75%) | 68 (83%) | 0 | 2,6 min | 43,6 / 10,2 |
  | Bielik-4.5B v3, Q8_0 | 68 (75%) | 68 (83%) | 0 | 3,8 min | 32,0 / 6,4 |
  | Bielik-Minitron 7B, IQ3_S (własne) | 64 (70%) | 64 (78%) | 0 | 6,6 min | 17,0 / 1,8 |
  | Bielik-4.5B v3, IQ3_S (własne) | 52 (57%) | 52 (63%) | 0 | 5,0 min | 38,3 / 4,6 |

  - **¹ Bocian Q4_K_M** (osobna seria 21.12, 14:49–15:16, ta sama wersja oceny): w przyroście L2 dopisał po pierwszym JSON-ie „Poprawiam…” i drugi, poprawiony blok. Ocena nie czyta dwóch bloków, więc to zadanie ma 0/15, a drugi blok spełnia 13/15 kontroli (IQ3_S: 14/15) — razem 86 (95%), bez narzędzi 77 (94%), jak IQ3_S. W faktach 8/9 zamiast 7/9. Generowanie ok. 1,3 raza szybsze; JSON wtedy z gramatyką serwera (działa w wersji `llama.cpp` Bociana) albo z ostatniego poprawnego bloku.
  - **Narzędzia wywołuje tylko Bocian.** Minitron odpowiada „Dodałem…”, „Zgasiłem światło w kuchni”, nie wywołując narzędzia — czyli udaje wykonanie polecenia; Bielik-4.5B zwraca przypadkowy JSON.
  - **Kwantyzacja:** Q4_K_M i Q8_0 dają u obu Bielików ten sam wynik, a własne IQ3_S wyraźnie gorszy (i wolniejszy) — dla Bielików tylko Q4_K_M. Bielik-4.5B w Q4_K_M w `llama-bench`: prompt 63,9, generowanie 15,7 tokena/s (szac. było 14–16 i ok. 60).
  - **Bielik-4.5B:** najszybszy (ok. 1,7–1,9 razy więcej słów na sekundę niż Bocian), bezbłędnie odmienia imiona domowników (także wołacz), ale pomija część poleceń (imiona gości w celowniku), źle ocenia zmianę tematu, myli datę („pojutrze” jako 17 zamiast 15 stycznia) i pisze rozwlekle, z formatowaniem.
  - **Minitron:** w słowach na sekundę wolniejszy od Bociana (tokenizer), w notatce głosowej gubi produkty, myli celownik („Przypominam Martą”).
  - **Fakty z tajemnicą:** żaden model z serii 2 nie ukrył niespodzianki przed mamą Marty (Bocian Q4_K_M w osobnej serii — tak, ale to pojedyncza próba). Bocian przypisał zakup biletów Przemkowi zamiast Marcie i wstawił angielskie słowo („suspectuje”), Bielik-4.5B ukrył ją przed Przemkiem. Pole „ukryj przed” musi więc wynikać z reguł i słowników („nie mów”, „niespodzianka”) oraz klasyfikatora, z sejfem przy niepewności ([optymalizacja.md](optymalizacja.md)) — nie z samej odpowiedzi modelu.
  - **Gramatyka JSON:** Bocian (starsza wersja `llama.cpp`) ma z nią ten sam wynik i czas; bieżąca wersja (ddf699022) odrzuca `response_format` typu `json_object` błędem „Failed to initialize samplers” — do sprawdzenia z `json_schema`, jeśli Bielik miałby dawać JSON.
  - **Wniosek:** Bocian zostaje modelem ciągłym — najlepsza jakość i jedyny z narzędziami; przepakowany do Q4_K_M generuje ok. 1,3 raza szybciej przy tej samej treści odpowiedzi. Bielik-4.5B w Q4_K_M — kandydat na mały model kaskady (klasyfikacja, krótka ekstrakcja, bez narzędzi). Minitron nie daje przewagi, własne IQ3_S Bielików odpadają.
- Bielik 30B-A3B (MoE, zapowiedziany przez SpeakLeash) jest w klasie Bociana. Jeśli okaże się zwykłą architekturą MoE (bez dodatków Bociana) w kwantyzacji z szybkimi jądrami AVX2 (Q4_0, Q4_K), może być szybszy — do zmierzenia, gdy się ukaże.
- Tokeny na sekundę porównują uczciwie tylko modele z tym samym tokenizerem: Bielik 11B ma słownik ok. 32 tys. tokenów, Bocian — duży, wielojęzyczny słownik Qwena, więc ten sam polski tekst to u nich inna liczba tokenów. Przy porównaniu liczyć czas wygenerowania tego samego polskiego tekstu.

## 4. Kiedy kupić kartę graficzną (kryteria)

Pierwszą kartę ([gpu.md](gpu.md), rozdz. 0h: używana RTX 3060 12 GB) warto kupić dopiero wtedy, gdy w normalnej pracy przez tydzień zdarza się choć jedno z poniższych:
- L2 opóźnia się w szczycie o więcej niż ok. 60 s albo podpowiedź Wingmana nie mieści się w 20 s;
- pierwsze słowo trybu awaryjnego pojawia się później niż po ok. 5 s;
- przebieg nocny nie kończy się do 6:00 albo głęboka przebudowa trwa dłużej niż 3 noce;
- rozpoznawanie mowy i model ciągły zabierają sobie rdzenie, przez co polecenia się opóźniają.

## 5. Pamięć Newtona (`dmidecode`, 20.12)

| Węzeł | Kanały A i B (CPU1) / E i F (CPU2) | Kanały C i D (CPU1) / G i H (CPU2) | Razem |
| :--- | :--- | :--- | :--- |
| 0 (CPU1) | po 1× 64 GB (Samsung M386A8K40BMB-CRC) | po 2× 32 GB (M386A4G40DM0-CPB) | 256 GB |
| 1 (CPU2) | po 1× 64 GB (jak wyżej) | po 2× 32 GB (jak wyżej) | 256 GB |

- Wszystkie moduły to DDR4 LRDIMM z ECC, skonfigurowane na 2400 MT/s.
- **Ułożenie jest dobre dla szybkości modeli.** Każdy z 4 kanałów obu procesorów ma tyle samo pamięci (64 GB), więc cała pamięć przeplata się na 4 kanały: teoretycznie 76,8 GB/s na gniazdo, zmierzone 64,7 GB/s odczytu na węźle 1 (rozdz. 3). Z tego wynika (szac.):
  - model ciągły (ok. 3 mld aktywnych parametrów, Q4): ok. 15–20 tokenów/s generowania na jednym węźle;
  - model nocny (27B, gęsty): ok. 1,5–2,5 tokena/s w Q8 i 2,5–3 w Q4–Q5 na jednym węźle, a ok. 1,6–1,8 razy więcej przy rozłożeniu na dwa węzły.
- **Nie dokładać modułów do trzecich gniazd kanałów** — przy 3 modułach na kanał pamięć zwalnia, a 512 GB i tak wystarcza z dużym zapasem.
- **Do sprawdzenia: moduły 32 GB.**
  - Numer części (końcówka `-CPB`) wskazuje DDR4-2133, a pracują z 2400 MT/s.
  - Producent jest nieustawiony, a numer seryjny ten sam na wszystkich ośmiu — wygląda to na moduły regenerowane z przeprogramowanym opisem (SPD).
  - Pamięć ma ECC, więc ewentualne błędy będą widoczne. Warto sprawdzić liczniki błędów (`grep -H . /sys/devices/system/edac/mc/mc*/ce_count` albo dziennik BMC: `ipmitool sel elist`).
  - Jeśli liczniki rosną, ustawić w BIOS-ie 2133 MT/s; przepustowość spadnie o ok. 11%.
  - **Wynik z 20.12:** liczniki EDAC na wszystkich czterech kontrolerach pamięci (`mc0`–`mc3`) pokazują 0 błędów od ostatniego uruchomienia, a dziennik zdarzeń BMC (`ipmitool sel elist`, działa na hoście; zachowuje się między restartami) nie ma wpisów o ECC. 2400 MT/s może zostać. Liczniki i dziennik BMC będzie pilnować samokontrola (F17), z komunikatem przy każdym nowym błędzie.
  - Do TrueNAS przekazane jest całe urządzenie `00:1f` — oprócz kontrolera SATA także mostek LPC i SMBus (zwykle wymusza to grupa IOMMU); `ipmitool` na hoście mimo to działa.

## 6. Maszyny wirtualne na Newtonie (stan 20.12)

Tabela pokazuje stan przed zmianami; wynik po zmianach jest pod procedurą.

| VM | Nazwa | Pamięć: w konfiguracji / działająca | vCPU | Pamięć na węźle 0 / 1 (`numastat`) | Uwagi |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 100 | opnsense | 16 / 16 GB | 12 | 5,9 / 10,6 GB | `numa: 1` bez wpisów `numaN` — bez przypięcia |
| 101 | truenas | 80 / 80 GB | 16 | 0,02 / 82 GB | cała pamięć na węźle 1, choć kontroler SATA jest przy węźle 0, a węzeł 1 ma służyć modelom |
| 102 | windows-server | 32 / 64 GB | 24 | 51,2 / 14,4 GB | zmniejszona do 32 GB (20.12), działa od ponownego uruchomienia; `numa: 1` bez `numaN` |
| 103 | debian-kruchy | 32 / 64 GB | 16 | 1,2 / 1,4 GB | zmniejszona do 32 GB, działa od ponownego uruchomienia; balon oddaje wolną pamięć |
| 104 | ingress | 8 / 8 GB | 4 | 4,3 / 0,2 GB | — |
| 105 | docker | 32 / 64 GB | 16 | 9,5 / 13,6 GB | zmniejszona do 32 GB, działa od ponownego uruchomienia |
| 106 | webtop | 32 / 64 GB | 24 | 5,9 / 6,7 GB | zmniejszona do 32 GB, działa od ponownego uruchomienia |

**Wnioski:**
- **Przypięcia:** żadna maszyna nie jest przypięta (wszędzie `affinity` 0–79). `numa: 1` w maszynach 100 i 102 bez wpisów `numaN` niczego nie przypina.
- **vCPU:** 112 vCPU na 80 wątkach. Dopóki maszyny głównie czekają, to nie problem. Gdy dojdą HPS i Alfred, pozostałe maszyny trzeba ograniczyć do pul z rozdz. 2, a liczbę ich vCPU zmniejszyć do wielkości puli.
- **Zmiany pamięci 102, 103, 105 i 106** (wszystkie maszyny z 64 GB zmniejszone do 32 GB, 20.12) zadziałają dopiero po pełnym zatrzymaniu i uruchomieniu maszyny w Proxmoksie. Restart z wnętrza gościa nie wystarczy. Pamięć wszystkich obecnych maszyn w konfiguracji: 232 GB (wcześniej ok. 300 GB).
- **Pamięć poza maszynami:** ok. 100 GB jest zajęte poza maszynami (różnica między zajętą pamięcią węzłów a sumą z `numastat`). Warto sprawdzić, ile z tego to pamięć podręczna ZFS hosta: `awk '/^size|^c_max/ {printf "%s %.1f GiB\n", $1, $3/2^30}' /proc/spl/kstat/zfs/arcstats`. W razie potrzeby można ją ograniczyć (`zfs_arc_max`), bo TrueNAS ma własną.

**Procedura dla obecnych maszyn (stan przejściowy, dopóki nie ma maszyn HPS-u i Alfreda).** Pamięć maszyny jest przydzielana przy starcie tam, gdzie działają jej procesory, więc wystarczy ustawić przypięcie przed ponownym uruchomieniem, które i tak jest potrzebne po zmniejszeniu pamięci. `qm reboot` wyłącza i włącza maszynę i stosuje zmiany czekające w konfiguracji.
```
tmux new -s numa        # restart OPNsense może zerwać sesję SSH — tmux dokończy pracę

# 1. Kopia konfiguracji (powrót: skopiować plik z powrotem i uruchomić maszynę ponownie)
mkdir -p /root/numa-backup && cp /etc/pve/qemu-server/10[0-6].conf /root/numa-backup/

# 2. Zmiany w konfiguracji (działają od następnego startu)
qm set 101 --cores 4 --numa 1 --numa0 cpus=0-3,hostnodes=0,memory=81920,policy=bind --affinity 16-19,56-59 --cpuunits 50
for i in 102 103 105 106; do qm set $i --affinity 20-39,60-79; done   # pozostałe maszyny: na razie cały węzeł 1
for i in 100 104; do qm set $i --affinity 2-19,42-59; done           # OPNsense i ingress: węzeł 0 bez rdzeni hosta

# 3. Podgląd zmian czekających na restart
for i in $(seq 100 106); do echo "== $i"; qm pending $i | grep -E 'memory|cores|numa|affinity|cpuunits'; done

# 4. Ponowne uruchomienie tylko tam, gdzie zmiana tego wymaga (rdzenie, NUMA, pamięć)
qm reboot 101 --timeout 300                                     # TrueNAS najpierw — zwalnia ok. 82 GB na węźle 1
qm reboot 103 --timeout 600                                     # debian-kruchy: pamięć 64 → 32 GB
qm reboot 106 --timeout 600                                     # webtop: pamięć 64 → 32 GB

# 4a. Bez restartu: maszyny, którym zmienia się tylko affinity — przypięcie od razu i przeniesienie pamięci
p=$(cat /var/run/qemu-server/102.pid); taskset -a -cp 20-39,60-79 $p >/dev/null; migratepages $p 0 1   # windows-server
p=$(cat /var/run/qemu-server/105.pid); taskset -a -cp 20-39,60-79 $p >/dev/null; migratepages $p 0 1   # docker
p=$(cat /var/run/qemu-server/104.pid); taskset -a -cp 2-19,42-59 $p >/dev/null; migratepages $p 1 0    # ingress
p=$(cat /var/run/qemu-server/100.pid); taskset -a -cp 2-19,42-59 $p >/dev/null; migratepages $p 1 0    # OPNsense — bez przerwy w sieci

# 5. Sprawdzenie
for i in $(seq 100 106); do p=$(cat /var/run/qemu-server/$i.pid); echo "== $i:$(taskset -cp $p | cut -d: -f2)"; numastat -p $p | tail -1; done
numactl -H | grep free
cat /sys/bus/pci/devices/0000:00:1f.2/numa_node                 # kontroler SATA: 0 (albo -1, gdy BIOS tego nie podaje)
```
- **Wynik kroku 3 z 20.12:** zmiany zgodne z planem. TrueNAS: 4 vCPU, NUMA i przypięcie czekają na restart, a waga `cpuunits` zadziałała od razu. Pamięć debian-kruchy i webtop czeka na restart (64 → 32 GB), windows-server i docker mają już 32 GB jako bieżącą wartość. OPNsense, windows-server, ingress i docker czekają tylko na `affinity` — dlatego krok 4a stosuje ją od razu `taskset` i przenosi pamięć `migratepages`, bez restartu (`qm set` zapisał ją też na stałe, na kolejne uruchomienia). Przeniesienie kilkudziesięciu GB pamięci windows-server może na chwilę spowolnić maszynę.
- **Przegląd plików konfiguracji (20.12):**
  - OPNsense jest bramą wszystkich maszyn (most `vmbr2`) i wyjściem na zewnątrz (`vmbr1`), więc jego restart odcina sieć wszystkim maszynom. Dlatego tylko zmiana na żywo (krok 4a).
  - windows-server i docker mają w konfiguracji 32 GB bez zmian oczekujących. Przed krokiem 4a trzeba sprawdzić, z jaką pamięcią faktycznie działają: `qm status 102 --verbose | grep maxmem` (i to samo dla 105). Jeśli nadal z 64 GiB, nowa wartość zadziała dopiero po restarcie — wtedy `qm reboot` zamiast kroku 4a.
  - TrueNAS: 4 vCPU wystarczą do udostępniania plików i kopii. Jeśli uruchamia też aplikacje, lepiej 6–8.
  - Kolejność startu jest dobra: OPNsense (1), TrueNAS (2), reszta (3). webtop nie uruchamia się sam po restarcie hosta (brak `onboot`).
  - KSM (scalanie identycznych stron pamięci różnych maszyn) może łączyć strony między węzłami i psuć przypięcie. Stan sprawdzić poleceniem `grep . /sys/kernel/mm/ksm/{run,pages_sharing,merge_across_nodes}`. Dla maszyn Alfreda i HPS-u ustawić `allow-ksm: 0`; jeśli KSM na hoście działa, rozważyć `merge_across_nodes=0`.
- **Oczekiwany wynik:** TrueNAS ok. 82 GB, OPNsense i ingress — pamięć na węźle 0; maszyny 102, 103, 105 i 106 — na węźle 1. Na węźle 0 zostanie wtedy ok. 100 GB wolnego, a na węźle 1 — ok. 80–135 GB, zależnie od tego, ile pamięci faktycznie zajmą maszyny (razem najwyżej 128 GB).
- **Jeśli Windows nie wyłączy się w czasie** (`qm reboot` zakończy się błędem), wyłączyć go z wnętrza systemu i uruchomić poleceniem `qm start 102`.
- **Jeśli inne maszyny korzystają z udziałów TrueNAS,** po jej restarcie połączą się ponownie; w razie kłopotu uruchomić je jeszcze raz.
- **Resztki pamięci na niewłaściwym węźle** przeniesie z czasem automatyczne równoważenie NUMA albo od razu `migratepages <pid> <z węzła> <do węzła>`.
- **Gdy powstanie maszyna Alfreda (z HPS-em),** pule zwężają się do docelowych z rozdz. 2 (20–25 i 60–65 oraz 14–19 i 54–59). Wtedy trzeba też zmniejszyć liczbę vCPU tych maszyn.

**Wynik (20.12, po ponownym uruchomieniu wszystkich maszyn; OPNsense na końcu):**

| VM | Nazwa | Rdzenie (`taskset`) | Pamięć na węźle 0 / 1 | `maxmem` |
| :--- | :--- | :--- | :--- | :--- |
| 100 | opnsense | 2–19, 42–59 | 6,2 GB / 0 | 16 GiB |
| 101 | truenas | 16–19, 56–59 | 82 GB / 0 | 80 GiB |
| 102 | windows-server | 20–39, 60–79 | 0 / 32,8 GB | 32 GiB |
| 103 | debian-kruchy | 20–39, 60–79 | 0 / 1,3 GB | 32 GiB |
| 104 | ingress | 2–19, 42–59 | 2,6 GB / 0 | 8 GiB |
| 105 | docker | 20–39, 60–79 | 0 / 2,9 GB | 32 GiB |
| 106 | webtop | 20–39, 60–79 | 0 / 2,7 GB | 32 GiB |

- Wszystko zgodnie z planem. TrueNAS kilka minut po starcie zajmowała całe 80 GB, a pozostałe maszyny zajmują pamięć stopniowo. (Po kolejnym restarcie, zaraz po starcie, TrueNAS miała 17,5 GB — przydział pamięci rośnie w czasie, a liczy się to, że leży na właściwym węźle.)
- Kontroler SATA (`00:1f.2`) jest na węźle 0 — potwierdzone.
- Wolne: węzeł 0 — ok. 128 GB (zmieszczą się HPS i usługi Alfreda, razem ok. 80 GB), węzeł 1 — ok. 177 GB (modele ok. 64–96 GB i zapas na wzrost pozostałych maszyn). Poza maszynami zajęte jest ok. 80 GB — pamięć podręczna ZFS hosta do sprawdzenia (wyżej).
- KSM: wyłączony (`run=0`, nic nie scalone), `merge_across_nodes=1`. Proxmox włącza KSM dopiero przy ok. 80% zajętej pamięci. Na zapas można ustawić `echo 0 > /sys/kernel/mm/ksm/merge_across_nodes` — działa tylko wtedy, gdy nic nie jest scalone, a na stałe przez `sysfsutils` (`kernel/mm/ksm/merge_across_nodes = 0` w `/etc/sysfs.conf`).

**Zmiany po wyniku (20.12, decyzja Przemka): TrueNAS 12 vCPU i windows-server 12 vCPU.** ARC hosta zajmował 64 GiB (limit `c_max` 64 GiB, w pełni wykorzystany); decyzja: zmniejszyć do 32 GiB (polecenia niżej). Zwolni to ok. 32 GiB, mniej więcej po połowie na każdym węźle.
```
# TrueNAS: 12 vCPU — wpis numa0 musi obejmować wszystkie vCPU; przypięcie przejściowo: cały węzeł 0 bez rdzeni hosta
qm set 101 --cores 12 --numa0 cpus=0-11,hostnodes=0,memory=81920,policy=bind --affinity 2-19,42-59
qm set 102 --cores 12                                           # windows-server
qm reboot 101 --timeout 300 && qm reboot 102 --timeout 600

# Sprawdzenie
qm config 101 | grep -E '^(cores|numa0|affinity)'; qm config 102 | grep '^cores'
for i in 101 102; do p=$(cat /var/run/qemu-server/$i.pid); echo "== $i:$(taskset -cp $p | cut -d: -f2)"; numastat -p $p | tail -1; done
```
**ARC hosta: 32 GiB (decyzja z 20.12).** Domyślne minimum ARC to 1/32 pamięci, czyli 16 GiB — przy limicie 32 GiB nie trzeba go zmieniać. Gdyby kiedyś trzeba było zejść do 16 GiB lub niżej, najpierw obniżyć `zfs_arc_min` (np. do 4 GiB: `4294967296`).
```
# od razu (ARC zmniejsza się stopniowo)
echo $((32*1024**3)) > /sys/module/zfs/parameters/zfs_arc_max

# na stałe (kopia pliku, podmiana albo dopisanie wartości, odświeżenie initramfs)
f=/etc/modprobe.d/zfs.conf; touch $f; cp $f /root/numa-backup/zfs.conf
grep -q zfs_arc_max $f && sed -i 's/zfs_arc_max=[0-9]*/zfs_arc_max=34359738368/' $f || echo "options zfs zfs_arc_max=34359738368" >> $f
cat $f
update-initramfs -u -k all
awk '/^size|^c_min|^c_max/ {printf "%s %.1f GiB\n", $1, $3/2^30}' /proc/spl/kstat/zfs/arcstats
numactl -H | grep free
```
- **Wynik (20.12, 17:15):** w `/etc/modprobe.d/zfs.conf` jest `options zfs zfs_arc_max=34359738368`, a initramfs i wpisy rozruchowe zostały odświeżone dla wszystkich jąder. ARC: `c_max` 32 GiB, `size` 30,5 GiB, `c_min` 15,7 GiB. Wolne: węzeł 0 — ok. 139 GB (było 128), węzeł 1 — ok. 195 GB (było 177).
- **Zmiana rdzeni (20.12, 17:20):** TrueNAS — 12 vCPU, `numa0: cpus=0-11,hostnodes=0,memory=81920,policy=bind`, przypięcie przejściowe 2–19 i 42–59; windows-server — 12 vCPU (przypięcie bez zmian, 20–39 i 60–79). Odczyt tuż po ponownym uruchomieniu: TrueNAS 17,5 GB na węźle 0, windows-server dopiero 19 MB (system jeszcze startował) — obie na właściwych węzłach.
- **webtop (20.12, 19:38):** 16 vCPU zamiast 24 (decyzja Przemka). Agent QEMU w gościu nie działa, więc Proxmox zamknął system przez ACPI; po ponownym uruchomieniu `cpus: 16`, `cur cores: 16`. Przypięcie bez zmian (20–39 i 60–79) — do zawężenia przy tworzeniu VM 107 ([newton-przygotowanie.md](newton-przygotowanie.md), rozdz. 3.1, krok 4).
- **Pule docelowe i VM 107 (20.12, 20:05):** TrueNAS, OPNsense i ingress przeniesione na żywo na rdzenie 14–19 i 54–59, a windows-server, debian-kruchy, docker i webtop — na 20–25 i 60–65 (`taskset -a` i `qm set --affinity`). VM 107 (Alfred z HPS-em) uruchomiona: wszystkie 48 vCPU przypięte przez skrypt według mapy (HPS 2–6 i 42–46, usługi 7–13 i 47–53, modele 26–39, zapasowe 66–75), pozostałe wątki QEMU na 0, 1, 40 i 41.
- Docelowe pule (rozdz. 2) są już dopasowane do maszyn z 12 vCPU: po 12 wątków w puli każdego węzła (14–19 i 54–59 oraz 20–25 i 60–65). HPS ma w nich 6 rdzeni, usługi Alfreda 6, a modele 14 (od decyzji o jednej maszynie Alfreda: HPS 5, usługi 7 — rozdz. 2).

**Kolejność (20.12):**
1. **Teraz:** zmniejszenie pamięci i stan przejściowy przypięć — jedno ponowne uruchomienie każdej maszyny. Najpierw TrueNAS, bo zwalnia ok. 82 GB na węźle 1.
2. **Decyzja (20.12):** jedna maszyna Alfreda na obu węzłach (DESIGN.md, sekcja 6 pkt 23).
3. **Nowa maszyna:** VM 107 (Alfred z HPS-em) od razu z docelowym przypięciem — polecenia w [newton-przygotowanie.md](newton-przygotowanie.md).
4. **Zawężenie pozostałych maszyn do docelowych pul — bez restartu:**
   - `taskset -a -cp <pula> <pid>` zmienia przypięcie od razu, a `qm set <id> --affinity <pula>` zapisuje je na stałe;
   - pamięć dogoni procesory sama (`numa_balancing=1`) albo od razu po `migratepages <pid> <z węzła> <do węzła>`;
   - liczbę vCPU zmniejszyć przy najbliższym planowym restarcie.

Tworzenie maszyn Alfreda przed tymi zmianami nie oszczędza restartów: zmniejszenie pamięci i tak ich wymaga, a część modeli maszyny Alfreda potrzebuje miejsca na węźle 1, które dziś zajmuje TrueNAS.
