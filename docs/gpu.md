# Karta graficzna dla Newtona: propozycja wymiany

> **Na podstawie:** odpowiedzi Q9 (wymiana wchodzi w grę, w serwerze jest standardowy zasilacz be quiet! 1200 W), budżetu obliczeniowego z [analizy sekcji 1](analiza-sekcji-1.md) i cen w Polsce z grudnia 2026. Ceny są orientacyjne, przed zakupem trzeba je sprawdzić.

## 0. Decyzja (15.12): zakup odłożony

Karty są teraz bardzo drogie, więc zakup odkładamy do spadku cen. Do tego czasu Alfred działa na RX 5500 XT:
- **GPU:** tylko zamiana poleceń na tekst (whisper) i mały model klasyfikujący — razem ok. 3 GB pamięci;
- **transkrypcja rozmów do L1 — na CPU,** szybkim modelem Parakeet TDT 0.6B v3. Model obsługuje polski, a w wersji INT8 przetwarza mowę wielokrotnie szybciej niż w czasie rzeczywistym na zwykłym procesorze. Jakość i obciążenie Newtona trzeba sprawdzić na nagraniach domowników;
- **modele percepcji i tryb awaryjny bez Gemini — na CPU,** wolniej i z zapowiedzią.

Bez nowej karty brakuje tylko szybkiego modelu lokalnego (tryb awaryjny jest wolny) i zapasu na percepcję na GPU. Nie blokuje to pierwszej wersji.

> **Aktualizacja (17.12, DESIGN.md v2.28): wariant B.** Całe rozpoznawanie mowy, także poleceń, działa na CPU (Parakeet, drugie przejście Canary — [transkrypcja.md](transkrypcja.md)), a polecenia są rozpoznawane bez modelu językowego. RX 5500 XT obsługuje mały model językowy do krótkich zadań w tle (np. Bielik-4.5B v3, [optymalizacja.md](optymalizacja.md), rozdz. 7.2). Analizę obrazu wykonuje Tracker na CPU, we własnej maszynie wirtualnej ([DESIGN-tracker.md](../DESIGN-tracker.md)). Nowa karta, gdy stanieje, może trafić do Alfreda (szybszy model lokalny, rozpoznawanie mowy na CUDA) albo do Trackera — jedna karta to jedna maszyna wirtualna.

## 0a. Czy pomoże Titan Z?

Niewiele. GeForce GTX Titan Z (2014) to dwa układy Kepler GK110B, każdy z własnymi 6 GB pamięci — razem 12 GB, ale nie jako wspólna pula.
- Obsługuje go tylko stary sterownik NVIDIA z serii 470 i CUDA 11. Nowe biblioteki (PyTorch, CTranslate2, aktualny llama.cpp z CUDA) już go nie wspierają; zostają Vulkan albo nieoficjalne poprawki.
- Każdy z układów ma moc zbliżoną do RX 5500 XT: więcej przepustowości pamięci, ale bez szybkich obliczeń FP16 i rdzeni tensorowych.
- Pobiera do 375 W.

Jedyna realna korzyść to dwa osobne układy po 6 GB, np. zamiana mowy na tekst na jednym i model klasyfikujący na drugim. Jeśli dostaniesz go za darmo, można go przetestować (Vulkan na sterowniku 470 w maszynie wirtualnej), ale nie warto za niego płacić ani opierać na nim projektu. Przy transkrypcji rozmów na CPU nie jest potrzebny.

## 1. W skrócie

- **Rekomendacja na później, gdy ceny spadną: używany GeForce RTX 3060 12 GB** (dziś ok. 1,1–1,45 tys. zł). Daje najlepszą relację ceny do możliwości:
  - 3 razy więcej pamięci niż obecny RX 5500 XT;
  - CUDA, czyli najlepiej wspierane biblioteki do zamiany mowy na tekst, analizy obrazu i modeli językowych;
  - ok. 170 W, 2 sloty, ok. 24 cm długości.
- **Co daje Alfredowi:**
  - zamiana mowy na tekst bez walki o pamięć;
  - modele percepcji (YOLO-Pose, twarze, wygląd) na GPU, więc gniazdo 1 ma więcej zapasu dla ścieżki krytycznej;
  - szybki lokalny model ok. 8 mld parametrów do krótkich odpowiedzi i trybu awaryjnego bez Gemini.
- **Większa karta (16–24 GB)** ma sens dopiero wtedy, gdy model w tle (MoE ok. 30B) ma działać na GPU. Dziś kosztuje 2,5–4 razy więcej.

## 2. Porównanie

| Karta | Pamięć | Cena (12.2026) | Zalety | Wady |
| :--- | :--- | :--- | :--- | :--- |
| Radeon RX 5500 XT (obecna) | 4 GB | — | już jest | zamiana mowy na tekst i mały klasyfikator ledwo się mieszczą |
| **GeForce RTX 3060 (używana)** | 12 GB | 1,1–1,45 tys. zł | CUDA, 170 W, niewielka | używana — kupować z testem albo gwarancją rozruchową (ryzyko karty po kopaniu kryptowalut) |
| Intel Arc B580 (nowa) | 12 GB | 1,5–1,9 tys. zł | nowa, z gwarancją | słabsze wsparcie bibliotek (SYCL, Vulkan) |
| Radeon RX 9060 XT (nowa) | 16 GB | 2,9–3,5 tys. zł | 16 GB, nowa | ROCm i Vulkan — mniej gotowych narzędzi niż dla CUDA |
| GeForce RTX 5060 Ti (nowa) | 16 GB | 3,6–3,95 tys. zł | 16 GB, CUDA, 180 W | droga (wysokie ceny pamięci w 2026) |
| GeForce RTX 3090 (używana) | 24 GB | 4–6,3 tys. zł | model w tle (MoE 30B) w całości na GPU, wielokrotnie szybciej niż na CPU | 350 W, 3 sloty, ok. 31 cm (w dużej obudowie się zmieści) |

## 3. Co zmieści się w 12 GB (szacunek)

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
- wolne złącze PCIe x16 (platforma Broadwell ma PCIe 3.0 — to wystarczy);
- przewód zasilania PCIe 8-pin z zasilacza be quiet! 1200 W;
- przekazanie karty do maszyny wirtualnej w Proxmoksie (IOMMU / VT-d). Karty NVIDIA działają w maszynach wirtualnych bez obejść od sterowników 465;
- co z RX 5500 XT: zapas albo karta dla innej maszyny wirtualnej.

Duża obudowa zmienia jedno: **RTX 3090 24 GB też się zmieści**, więc o wyborze decyduje już tylko budżet. RTX 3060 wystarczy do wszystkiego z pkt 3; RTX 3090 przyda się, jeśli model w tle ma działać na GPU zamiast na drugim gnieździe CPU.

## 5. Wpływ na DESIGN.md

- pkt 2.1: zasilacz 1200 W, możliwa wymiana karty;
- pkt 3.3.A: nowy przydział zadań (percepcja i szybki model lokalny na GPU);
- sekcja 5, moduł 1: wymiana karty i przekazanie jej do `VM-AI-Context`.
