# Obliczenia na CPU z przypisaniem NUMA — czy karta graficzna jest potrzebna

> **Na podstawie:** sugestii drugiego agenta (wszystko na CPU, z odpowiednim zarządzaniem NUMA), DESIGN.md v2.41 (pkt 1.8, 3.3.A) i analizy kart w [gpu.md](gpu.md). Newton: 2× Xeon E5-2698 v4 (2 × 20 rdzeni, AVX2, bez AVX-512), 512 GB DDR4, dwa węzły NUMA (po jednym na procesor). Liczby oznaczone „szac.” to szacunki do pomiaru w etapie 0.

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

| Węzeł | Rdzenie | Co działa | Pamięć |
| :--- | :--- | :--- | :--- |
| **Węzeł 0** (gniazdo 1) | 6–8 dla maszyny HPS-u; kilka zarezerwowanych dla rozpoznawania poleceń; pozostałe dla Alfreda | HPS; rozpoznawanie mowy (polecenia i rozmowy), bramka audio, orkiestrator, router Gemini, `egress_guard`, Redis, PostgreSQL, Piper | z węzła 0 |
| **Węzeł 1** (gniazdo 2) | ok. 16–18 dla modelu ciągłego, reszta dla osadzeń, rerankera i — w szczycie — drugiego przejścia Canary | model ciągły (`llama.cpp`) | wagi i pamięć podręczna KV z węzła 1; tu trafi też ewentualna karta graficzna (gniazdo x16 przy CPU2) |
| **Noc** | węzeł 1 i wolne rdzenie węzła 0 (bez rdzeni HPS-u i poleceń) | model nocny; model ciągły zostaje wczytany, ale zwykle stoi | rozłożona na oba węzły (`--numa distribute`) albo tylko węzeł 1 — co okaże się szybsze w pomiarze, bo przy dwóch gniazdach dochodzi ruch między procesorami |

**Ustawienia:**
- **Proxmox:**
  - maszyna wirtualna Alfreda z dwoma wirtualnymi węzłami NUMA odwzorowanymi na fizyczne (`numa: 1`, `numaN: hostnodes=N, policy=bind`);
  - przypięte vCPU (`affinity`), duże strony pamięci (HugePages 1 GB), bez ballooningu i bez swapu;
  - maszyna HPS-u w całości na węźle 0.
- **W maszynie wirtualnej:**
  - model ciągły przez `numactl --cpunodebind=1 --membind=1`, `llama.cpp` z `--threads` równym liczbie rdzeni fizycznych i z `--mlock`;
  - rdzenie logiczne (Hyper-Threading) dla usług, nie dla wątków modelu;
  - pamięć podręczna KV w tmpfs na węźle 1 (`--slot-save-path`, `--cache-reuse`).
- **Ruch sieciowy:** rozpoznawanie mowy i bramka audio na węźle 0. Według dokumentacji płyty przy CPU1 są karty sieciowe 10GBase-T (do sprawdzenia), więc strumienie z mieszkania nie przechodzą między gniazdami.

## 3. Pomiary w etapie 0

- **`llama-bench`:**
  - Bocian S 1.0 (Q4_K_M, IQ4_XS) na węźle 1: prompt 512 i 2048 tokenów, generowanie 128 tokenów;
  - Qwen3.8-27B (Q4, Q5, Q6, Q8) na węźle 1 oraz rozłożony na dwa węzły.
- **Przepustowość pamięci każdego węzła** (np. `stream` albo Intel MLC) — konfiguracja modułów ma na nią duży wpływ (rozdz. 5).
- **Obciążenie gniazda 1** przy 6 węzłach audio i ciągłej transkrypcji: czy zostaje zapas dla poleceń.
- **Czasy:** przyrost L2 i pierwsze słowo trybu awaryjnego z pamięcią podręczną KV.
- **Przebieg nocny** na próbce danych i szacunek czasu głębokiej przebudowy.

## 4. Kiedy kupić kartę graficzną (kryteria)

Pierwszą kartę ([gpu.md](gpu.md), rozdz. 0h: używana RTX 3060 12 GB) warto kupić dopiero wtedy, gdy w normalnej pracy przez tydzień zdarza się choć jedno z poniższych:
- L2 opóźnia się w szczycie o więcej niż ok. 60 s albo podpowiedź Wingmana nie mieści się w 20 s;
- pierwsze słowo trybu awaryjnego pojawia się później niż po ok. 5 s;
- przebieg nocny nie kończy się do 6:00 albo głęboka przebudowa trwa dłużej niż 3 noce;
- rozpoznawanie mowy i model ciągły zabierają sobie rdzenie, przez co polecenia się opóźniają.

## 5. Pytanie

Jaka jest konfiguracja pamięci Newtona: ile modułów, jakiej pojemności i z jaką prędkością pracują (np. 16 × 32 GB DDR4-2400, po 2 moduły na kanał)? Od tego zależy przepustowość pamięci na gniazdo, a więc szybkość modeli na CPU. Najlepiej, gdy wszystkie 4 kanały obu procesorów są obsadzone jednakowo.
