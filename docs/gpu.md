# Karta graficzna dla Newtona: propozycja wymiany

> **Na podstawie:** odpowiedzi Q9 (wymiana wchodzi w grę, w serwerze jest standardowy zasilacz be quiet! 1200 W), budżetu obliczeniowego z [analizy sekcji 1](analiza-sekcji-1.md) i cen w Polsce z grudnia 2026. Ceny są orientacyjne, przed zakupem trzeba je sprawdzić.

> **Aktualizacja (19.12, DESIGN.md v2.31):** porównanie sześciu kart z listy Przemka i nowa rekomendacja — rozdz. 0b, lista kontrolna przed zakupem — rozdz. 4. Rozdz. 1–3 opisują wcześniejszą propozycję (RTX 3060 12 GB) i zostają dla historii.

## 0. Decyzja (15.12): zakup odłożony

Karty są teraz bardzo drogie, więc zakup odkładamy do spadku cen. Do tego czasu Alfred działa na RX 5500 XT:
- **GPU:** tylko zamiana poleceń na tekst (whisper) i mały model klasyfikujący — razem ok. 3 GB pamięci;
- **transkrypcja rozmów do L1 — na CPU,** szybkim modelem Parakeet TDT 0.6B v3. Model obsługuje polski, a w wersji INT8 przetwarza mowę wielokrotnie szybciej niż w czasie rzeczywistym na zwykłym procesorze. Jakość i obciążenie Newtona trzeba sprawdzić na nagraniach domowników;
- **modele percepcji i tryb awaryjny bez Gemini — na CPU,** wolniej i z zapowiedzią.

Bez nowej karty brakuje tylko szybkiego modelu lokalnego (tryb awaryjny jest wolny) i zapasu na percepcję na GPU. Nie blokuje to pierwszej wersji.

> **Aktualizacja (17.12, DESIGN.md v2.28): wariant B.** Całe rozpoznawanie mowy, także poleceń, działa na CPU (Parakeet, drugie przejście Canary — [transkrypcja.md](transkrypcja.md)), a polecenia są rozpoznawane bez modelu językowego. RX 5500 XT obsługuje mały model językowy do krótkich zadań w tle (np. Bielik-4.5B v3, [optymalizacja.md](optymalizacja.md), rozdz. 7.2). Analizę obrazu wykonuje HPS na CPU, we własnej maszynie wirtualnej ([DESIGN-hps.md](../DESIGN-hps.md)). Nowa karta, gdy stanieje, może trafić do Alfreda (szybszy model lokalny, rozpoznawanie mowy na CUDA) albo do HPS-u — jedna karta to jedna maszyna wirtualna.

## 0a. Czy pomoże Titan Z?

Niewiele. GeForce GTX Titan Z (2014) to dwa układy Kepler GK110B, każdy z własnymi 6 GB pamięci — razem 12 GB, ale nie jako wspólna pula.
- Obsługuje go tylko stary sterownik NVIDIA z serii 470 i CUDA 11. Nowe biblioteki (PyTorch, CTranslate2, aktualny llama.cpp z CUDA) już go nie wspierają; zostają Vulkan albo nieoficjalne poprawki.
- Każdy z układów ma moc zbliżoną do RX 5500 XT: więcej przepustowości pamięci, ale bez szybkich obliczeń FP16 i rdzeni tensorowych.
- Pobiera do 375 W.

Jedyna realna korzyść to dwa osobne układy po 6 GB, np. zamiana mowy na tekst na jednym i model klasyfikujący na drugim. Jeśli dostaniesz go za darmo, można go przetestować (Vulkan na sterowniku 470 w maszynie wirtualnej), ale nie warto za niego płacić ani opierać na nim projektu. Przy transkrypcji rozmów na CPU nie jest potrzebny.

## 0b. Porównanie kart z listy Przemka (19.12)

**Co karta będzie robić** (wariant B, DESIGN.md pkt 3.3.A): lokalny model językowy, rozpoznawanie mowy na CUDA oraz osadzenia i reranker. Żadna z tych kart nie obsługuje podziału między maszyny wirtualne (vGPU), więc trafi do maszyny Alfreda; RX 5500 XT można wtedy przekazać HPS-owi albo wyjąć.

**O wyborze decyduje pamięć karty, nie szybkość.** Alfred obsługuje jeden dom i odpowiada krótko, a każda z tych kart (poza A1000) wczytuje prompt kilkadziesiąt razy szybciej niż gniazdo CPU.

| Co ma się zmieścić | Pamięć (szac.) |
| :--- | :--- |
| Bielik 11B v3.2 (Q8 / Q4) | ok. 12 / 7 GB |
| Gemma 4 26B-A4B (Q4 / IQ4_XS) | ok. 16 / 14 GB |
| Qwen3.5-35B-A3B (Q4 / IQ4_XS) | ok. 20 / 18 GB |
| Canary-1B-v2 i Parakeet (FP16) | ok. 3–4 GB |
| osadzenia i reranker | ok. 1–2 GB |
| pamięć kontekstu (KV) | 1–3 GB |

- **8 GB:** tylko małe modele (Bielik 4.5B, rozpoznawanie mowy, osadzenia); główny model zostaje na CPU.
- **16 GB:** Bielik 11B (najlepsza polszczyzna w tej wielkości) w całości na GPU razem z rozpoznawaniem mowy (w kwantyzacji Q4–Q6; Q8 tylko bez rozpoznawania mowy na GPU); Gemma 4 26B-A4B tylko w mniejszej kwantyzacji; Qwen3.5-35B-A3B częściowo (eksperci na CPU).
- **20 GB:** Gemma 4 26B-A4B w Q4 w całości; Qwen3.5-35B-A3B na granicy.
- **24 GB:** Qwen3.5-35B-A3B w Q4 w całości, razem z rozpoznawaniem mowy.

| Karta | Pamięć | Przepustowość pamięci | Pobór i zasilanie | Cena (12.2026, orientacyjnie) | Ocena |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **GeForce RTX 5060 Ti 16 GB** (nowa) | 16 GB GDDR7 | 448 GB/s | ok. 180 W, 1× 8-pin | ok. 3,8–4,9 tys. zł | **polecana**: najtańsze 16 GB z gwarancją, mały pobór; złącze x8 w PCIe 3.0 wystarcza, gdy model mieści się w pamięci karty |
| GeForce RTX 5070 Ti 16 GB (nowa) | 16 GB GDDR7 | 896 GB/s | ok. 300 W | ok. 6,5–7,5 tys. zł | tyle samo pamięci co 5060 Ti za ok. 1,6× ceny; tej szybkości Alfred nie wykorzysta |
| **GeForce RTX 3090 24 GB** (używana) | 24 GB GDDR6X | 936 GB/s | ok. 350 W (chwilowo więcej), 2–3× 8-pin, 3 sloty | ok. 4,8–6,3 tys. zł | **alternatywa**: najwięcej pamięci za złotówkę; używana, duży pobór, gorąca pamięć — kupować z testem |
| RTX 2000 Ada 16 GB | 16 GB GDDR6 z ECC | 224 GB/s | 70 W, bez dodatkowego zasilania | ok. 3,7–5,5 tys. zł | oszczędna, ale o połowę wolniejsza od 5060 Ti przy podobnej cenie |
| RTX A1000 8 GB | 8 GB GDDR6 | ok. 192 GB/s | 50 W, bez dodatkowego zasilania | ok. 2,4–2,95 tys. zł | za mało pamięci na główny model; najwyżej akcelerator obrazu dla HPS-u |
| **RTX 4000 Ada 20 GB** | 20 GB GDDR6 z ECC | 360 GB/s | 130 W, jeden slot, wentylator wydmuchujący powietrze na zewnątrz, 1× 16-pin | ok. 5,2–8,8 tys. zł | **opcja serwerowa**: mały pobór, ECC, jeden slot; drogo za GB (nie mylić z RTX 4000 SFF Ada: 70 W, 280 GB/s) |

**Rekomendacja:**
1. **RTX 5060 Ti 16 GB** — Bielik 11B w całości na GPU i rozpoznawanie mowy na CUDA. Nowa, z gwarancją, ok. 180 W, najtańsza droga do 16 GB. Można ją później uzupełnić drugą taką kartą (razem 32 GB, llama.cpp dzieli model między karty), o ile płyta ma drugie wolne gniazdo (wystarczy x8).
2. **RTX 3090 24 GB (używana)** — jeśli główny model MoE ok. 30B ma od razu działać w całości na GPU. Kosztuje ok. 1–1,5 tys. zł więcej i ma wady sprzętu używanego: kupować z testem obciążeniowym i kontrolą temperatur pamięci.
3. **RTX 4000 Ada 20 GB** — jeśli ważniejsza jest praca 24/7 (130 W, ECC, jeden slot), a cena spadnie w okolice 5,5 tys. zł.

**Odpadają:** RTX 5070 Ti (ta sama pamięć co 5060 Ti, dużo droższa), RTX 2000 Ada (wolna pamięć za podobną cenę), RTX A1000 (8 GB to za mało).

**Na Newtonie:** platforma ma PCIe 3.0 — wszystkie karty działają, a przy modelu mieszczącym się w pamięci karty różnica jest pomijalna (dłużej trwa tylko wczytanie modelu). Zasilacz 1200 W wystarczy dla każdej z nich. Co sprawdzić przed zakupem (gniazda, zasilanie, firmware kart RTX 50) — rozdz. 4.

## 1. W skrócie (15.12 — nieaktualne, zastąpione rozdz. 0b)

> Przy obecnych modelach (Bielik 11B, Gemma 4 26B-A4B, Qwen3.5-35B-A3B) 12 GB to za mało — rekomendacja jest w rozdz. 0b.

- **Rekomendacja na później, gdy ceny spadną: używany GeForce RTX 3060 12 GB** (dziś ok. 1,1–1,45 tys. zł). Daje najlepszą relację ceny do możliwości:
  - 3 razy więcej pamięci niż obecny RX 5500 XT;
  - CUDA, czyli najlepiej wspierane biblioteki do zamiany mowy na tekst, analizy obrazu i modeli językowych;
  - ok. 170 W, 2 sloty, ok. 24 cm długości.
- **Co daje Alfredowi:**
  - zamiana mowy na tekst bez walki o pamięć;
  - modele percepcji (YOLO-Pose, twarze, wygląd) na GPU, więc gniazdo 1 ma więcej zapasu dla ścieżki krytycznej;
  - szybki lokalny model ok. 8 mld parametrów do krótkich odpowiedzi i trybu awaryjnego bez Gemini.
- **Większa karta (16–24 GB)** ma sens dopiero wtedy, gdy model w tle (MoE ok. 30B) ma działać na GPU. Dziś kosztuje 2,5–4 razy więcej.

## 2. Porównanie (15.12 — nieaktualne, zastąpione rozdz. 0b)

| Karta | Pamięć | Cena (12.2026) | Zalety | Wady |
| :--- | :--- | :--- | :--- | :--- |
| Radeon RX 5500 XT (obecna) | 4 GB | — | już jest | zamiana mowy na tekst i mały klasyfikator ledwo się mieszczą |
| **GeForce RTX 3060 (używana)** | 12 GB | 1,1–1,45 tys. zł | CUDA, 170 W, niewielka | używana — kupować z testem albo gwarancją rozruchową (ryzyko karty po kopaniu kryptowalut) |
| Intel Arc B580 (nowa) | 12 GB | 1,5–1,9 tys. zł | nowa, z gwarancją | słabsze wsparcie bibliotek (SYCL, Vulkan) |
| Radeon RX 9060 XT (nowa) | 16 GB | 2,9–3,5 tys. zł | 16 GB, nowa | ROCm i Vulkan — mniej gotowych narzędzi niż dla CUDA |
| GeForce RTX 5060 Ti (nowa) | 16 GB | 3,6–3,95 tys. zł | 16 GB, CUDA, 180 W | droga (wysokie ceny pamięci w 2026) |
| GeForce RTX 3090 (używana) | 24 GB | 4–6,3 tys. zł | model w tle (MoE 30B) w całości na GPU, wielokrotnie szybciej niż na CPU | 350 W, 3 sloty, ok. 31 cm (w dużej obudowie się zmieści) |

## 3. Co zmieści się w 12 GB (15.12 — nieaktualne)

| Zadanie | Pamięć |
| :--- | :--- |
| zamiana mowy na tekst (whisper large-v3-turbo, CTranslate2) | 1,5–3 GB |
| mały model klasyfikujący (ok. 1,7–4 mld parametrów, Q4) | 1,2–2,6 GB |
| percepcja: YOLO-Pose, twarze, wygląd, ECAPA-TDNN | ok. 1 GB |
| szybki model lokalny (ok. 8 mld parametrów, Q4) | ok. 5 GB |
| **razem** | **ok. 9–11,5 GB** |

Model w tle (MoE ok. 30B) zostaje na drugim gnieździe CPU, jak w DESIGN.md, pkt 3.3.A.

## 4. Do sprawdzenia przed zakupem

- ~~miejsce w obudowie~~ — obudowa 4U jest duża, a w razie potrzeby karta może stać poziomo na przedłużce PCIe (riser). Przedłużka powinna być ekranowana i przeznaczona co najmniej do PCIe 3.0, a karta musi mieć dopływ chłodnego powietrza;
- **model płyty głównej Supermicro** — ile ma gniazd PCIe x16 i jakie są między nimi odstępy: czy trzyslotowa RTX 3090 nie zasłoni innych kart i czy później zmieści się druga RTX 5060 Ti (wystarczy jej gniazdo x8). Platforma Broadwell ma PCIe 3.0 — to wystarczy;
- zasilanie z zasilacza be quiet! 1200 W: RTX 5060 Ti — 1× 8-pin; RTX 3090 — 2–3× 8-pin (osobne przewody, bez rozgałęźników); RTX 4000 Ada — złącze 16-pin (przejściówka z 8-pin albo przewód 12VHPWR, jeśli zasilacz go ma). Przy RTX 3090 sprawdzić też zapas mocy UPS-a w serwerowni — karta chwilowo pobiera wyraźnie więcej niż 350 W;
- karty RTX 50 bywają niezgodne ze starszymi płytami z PCIe 3.0 (czarny ekran przy starcie) — przed montażem zaktualizować firmware karty narzędziem NVIDIA (*GPU UEFI Firmware Update Tool*);
- przekazanie karty do maszyny wirtualnej w Proxmoksie (IOMMU / VT-d). Karty NVIDIA działają w maszynach wirtualnych bez obejść od sterowników 465;
- co z RX 5500 XT: przekazać maszynie HPS-u (dekodowanie obrazu, modele obrazu przez Vulkan — do sprawdzenia) albo wyjąć;
- używana RTX 3090: test obciążeniowy przy odbiorze, temperatura pamięci (GDDR6X), stan wentylatorów i termopadów.

## 5. Wpływ na DESIGN.md

- pkt 2.1: zasilacz 1200 W i duża obudowa — możliwa wymiana karty;
- pkt 3.3.A (v2.31): propozycja na później — RTX 5060 Ti 16 GB, alternatywa: używana RTX 3090 24 GB; karta dla maszyny Alfreda (model językowy, rozpoznawanie mowy, osadzenia), RX 5500 XT ewentualnie dla HPS-u;
- sekcja 6 pkt 3 (v2.31): kandydaci i model płyty głównej do sprawdzenia;
- [DESIGN-hps.md](../DESIGN-hps.md) v0.4, rozdz. 8: nowa karta nie trafia do HPS-u.
