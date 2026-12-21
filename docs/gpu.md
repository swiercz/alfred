# Karta graficzna dla Newtona: propozycja wymiany

> **Na podstawie:** odpowiedzi Q9 (wymiana wchodzi w grę, w serwerze jest standardowy zasilacz be quiet! 1200 W), budżetu obliczeniowego z [analizy sekcji 1](analiza-sekcji-1.md) i cen w Polsce z grudnia 2026. Ceny są orientacyjne, przed zakupem trzeba je sprawdzić.

> **Aktualizacja (19.12, DESIGN.md v2.31–2.38):** porównanie sześciu kart z listy Przemka i rekomendacja — rozdz. 0b (po doprecyzowaniu zasilania, płyty głównej i montażu: używana RTX 3090 24 GB), karty serwerowe (Tesla V100 i podobne) — rozdz. 0c, Tesla V100 32 GB a RTX 3090 — rozdz. 0d, Radeon AI PRO R9700 32 GB — rozdz. 0e, ceny sprawdzone przez Przemka i wniosek — rozdz. 0f, Intel Arc B580 12 GB — rozdz. 0g (tam też Arc Pro B65 32 GB), **najlepszy stosunek szybkości do ceny i aktualna rekomendacja — rozdz. 0h**, lista kontrolna przed zakupem — rozdz. 4. Rozdz. 1–3 opisują wcześniejszą propozycję (RTX 3060 12 GB) i zostają dla historii.

> **Zasada (20.12, DESIGN.md v2.41):** najpierw wszystko na CPU z przypisaniem NUMA; karta graficzna dopiero wtedy, gdy pomiary pokażą wąskie gardło — kryteria w [cpu-numa.md](cpu-numa.md), rozdz. 4. Porównania poniżej dotyczą tej ewentualnej karty.

> **Stan (20.12, DESIGN.md v2.52):** w Newtonie nie ma dziś żadnej karty graficznej (`lspci` pokazuje tylko grafikę kontrolera BMC). Fragmenty o pracy na RX 5500 XT poniżej są nieaktualne — wszystko działa na CPU.

> **RX 5500 XT po pomiarach z 21.12 (szac., do sprawdzenia):** żaden z głównych modeli nie zmieści się w 4 GB, ale karta (Navi 14, 224 GB/s, Vulkan w `llama.cpp`; ROCm jej nie obsługuje) może dać trzy rzeczy:
> 1. **Część Bociana na GPU** — wszystko poza ekspertami (uwaga, warstwy rekurencyjne, ekspert wspólny, warstwa wyjściowa; szac. ok. 0,7 GB w IQ3_S), eksperci zostają na CPU (`-ot exps=CPU`). Bociana ogranicza rozpakowywanie IQ3_S na CPU (ok. 14 GB/s wag, [cpu-numa.md](cpu-numa.md), rozdz. 3), a karta przejęłaby ok. połowę wag czytanych przy każdym tokenie — szac. 1,5–2 razy szybsze generowanie. Warunek: wersja `llama.cpp` z poprawką Bociana (`c873d177`) musi się zbudować z Vulkanem i mieć jądra Vulkan dla wszystkich operacji tej architektury; inaczej operacje wrócą na CPU z kopiowaniem danych i zysk zniknie.
> 2. **Mały model kaskady w całości na GPU** — np. Bielik-4.5B w Q4_K_M (ok. 2,9 GB): szac. 25–35 tokenów/s generowania i 250–450 tokenów/s wczytywania promptu (na CPU ok. 10–15 i 50–60), bez zajmowania rdzeni modeli. Wywołań narzędzi Bielik nie robi (test z 21.12), więc tylko klasyfikacja i krótka ekstrakcja.
> 3. **HPS i osadzenia** — sprzętowe dekodowanie obrazu z kamer (VA-API; HPS jest w tej samej maszynie, więc jedna karta służy obu) oraz osadzenia i reranker przy hurtowym indeksowaniu.
>
> Nie da: rozpoznawania mowy (Parakeet w ONNX nie ma zaplecza dla tej karty), głównych modeli w całości, kilku rzeczy naraz (4 GB). Koszty: znany problem z resetem kart AMD przy przekazaniu do maszyny wirtualnej (moduł `vendor-reset` na hoście, bez niego restart VM może wymagać restartu serwera), przy przekazanym urządzeniu cała pamięć VM 107 jest rezerwowana od startu (już uwzględnione w pkt 3.3.A), jedno gniazdo — karta używa 8 linii, więc wystarczy gniazdo x8 przy CPU2 (jeśli zmieści się fizycznie albo na riserze), a oba x16 zostają na przyszłą kartę. Wniosek: karta i tak jest, więc warto ją sprawdzić po teście modeli — najpierw wariant 1; jeśli nie przyspieszy Bociana, zostają warianty 2 i 3 albo wyjęcie karty.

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

> **Warunki od Przemka (19.12):** karty mogą pobierać łącznie do ok. 700 W (zasilacz 1200 W), płyta główna to Supermicro X10DRi-T4+ (2× PCIe 3.0 x16, 3× x8), a kartę można zamontować poziomo nad płytą na riserze. Pobór i liczba slotów przestają więc ograniczać wybór — pierwsza wersja tego porównania polecała RTX 5060 Ti głównie z tych powodów.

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
- **24 GB:** Qwen3.5-35B-A3B w całości: w Q4 (rozpoznawanie mowy zostaje na CPU) albo w IQ4_XS razem z rozpoznawaniem mowy; Gemma 4 26B-A4B w Q4 z dużym zapasem.

| Karta | Pamięć | Przepustowość pamięci | Pobór i zasilanie | Cena (12.2026, orientacyjnie) | Ocena |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **GeForce RTX 5060 Ti 16 GB** (nowa) | 16 GB GDDR7 | 448 GB/s | ok. 180 W, 1× 8-pin | ok. 3,8–4,9 tys. zł | **alternatywa**: najtańsze 16 GB, nowa, z gwarancją; złącze x8 w PCIe 3.0 wystarcza, gdy model mieści się w pamięci karty |
| GeForce RTX 5070 Ti 16 GB (nowa) | 16 GB GDDR7 | 896 GB/s | ok. 300 W | ok. 6,5–7,5 tys. zł | tyle samo pamięci co 5060 Ti za ok. 1,6× ceny; tej szybkości Alfred nie wykorzysta |
| **GeForce RTX 3090 24 GB** (używana) | 24 GB GDDR6X | 936 GB/s | ok. 350 W (chwilowo więcej), 2–3× 8-pin, 3 sloty | ok. 4,8–6,3 tys. zł | **polecana**: najwięcej pamięci za złotówkę i dwa razy szybsza pamięć niż w 5060 Ti; używana, gorąca pamięć — kupować z testem |
| RTX 2000 Ada 16 GB | 16 GB GDDR6 z ECC | 224 GB/s | 70 W, bez dodatkowego zasilania | ok. 3,7–5,5 tys. zł | oszczędna, ale o połowę wolniejsza od 5060 Ti przy podobnej cenie |
| RTX A1000 8 GB | 8 GB GDDR6 | ok. 192 GB/s | 50 W, bez dodatkowego zasilania | ok. 2,4–2,95 tys. zł | za mało pamięci na główny model; najwyżej akcelerator obrazu dla HPS-u |
| RTX 4000 Ada 20 GB | 20 GB GDDR6 z ECC | 360 GB/s | 130 W, jeden slot, wentylator wydmuchujący powietrze na zewnątrz, 1× 16-pin | ok. 5,2–8,8 tys. zł | przestaje mieć sens: jej zalety (mały pobór, jeden slot) nie są już potrzebne, a 20 GB kosztuje więcej niż 24 GB w 3090 (nie mylić z RTX 4000 SFF Ada: 70 W, 280 GB/s) |

> **Zastąpione rozdz. 0h** (kryterium Przemka: szybkość dla Alfreda na złotówkę, prąd bez znaczenia).

**Rekomendacja** (przy warunkach z 19.12, przed rozdz. 0h):
1. **RTX 3090 24 GB (używana)** — główny model lokalny (Qwen3.5-35B-A3B albo Gemma 4 26B-A4B) w całości na GPU. Za ok. 1–1,5 tys. zł więcej niż 5060 Ti daje o połowę więcej pamięci i dwa razy szybszą pamięć. Warunki: test obciążeniowy przy zakupie; połowa kości pamięci jest na tylnej stronie karty i przy modelach językowych mocno się grzeje — ograniczenie mocy do ok. 280–300 W (generowanie prawie nie zwalnia, bo ogranicza je pamięć), przepływ powietrza także nad tylną płytą, kontrola termopadów. Później można dodać drugą 3090 (razem 48 GB): płyta ma drugie gniazdo x16, a 700 W wystarczy na dwie karty z ograniczeniem mocy.
2. **RTX 5060 Ti 16 GB** — jeśli wolisz kartę nową, z gwarancją i tańszą: Bielik 11B w całości na GPU, główny model MoE częściowo (eksperci na CPU). Później druga taka karta da razem 32 GB.

**Odpadają:** RTX 5070 Ti (ta sama pamięć co 5060 Ti, dużo droższa), RTX 4000 Ada (mały pobór i jeden slot nie są już potrzebne, a 20 GB kosztuje więcej niż 24 GB w 3090), RTX 2000 Ada (wolna pamięć za podobną cenę), RTX A1000 (8 GB to za mało).

**Na Newtonie (X10DRi-T4+):** dwa gniazda PCIe 3.0 x16 — kartę najlepiej włożyć do gniazda przy procesorze, na którym działa proces modelu, czyli przy CPU2 (wg dokumentacji jedno x16 jest przy CPU1, drugie przy CPU2 — widać to na nadruku „CPUx SLOTy” na płycie). Drugie x16 zostaje na ewentualną drugą kartę. PCIe 3.0 wystarcza: przy modelu mieszczącym się w pamięci karty różnica jest pomijalna (dłużej trwa tylko wczytanie modelu). Płyta ma własną grafikę (BMC), więc karta nie musi obsługiwać obrazu przy starcie serwera. Lista kontrolna przed zakupem — rozdz. 4.

## 0c. Karty serwerowe: Tesla V100 i podobne (19.12)

**W skrócie:** V100 kusi szybką pamięcią HBM2 i niską ceną, ale na dłuższą metę to ślepa uliczka. CUDA 13 nie obsługuje już architektur Volta i Pascal, a gałąź sterowników R580 jest dla nich ostatnia. Kupując kartę za rok–dwa, kupiłbyś sprzęt u końca wsparcia. Rekomendacja z rozdz. 0b (używana RTX 3090 24 GB) zostaje.

**Wspólne dla kart serwerowych (Tesla):**
- chłodzenie pasywne — karta potrzebuje silnego przepływu powietrza z obudowy serwerowej. W Newtonie trzeba dołożyć kanał z wentylatorem (np. drukowany w 3D, z turbiną); hałas w serwerowni nie przeszkadza;
- zasilanie przez złącze 8-pin CPU (EPS), nie PCIe — potrzebna jest właściwa przejściówka z dwóch wtyków 8-pin PCIe, bo złącza EPS zasilacza zajmują oba procesory;
- duże okno pamięci karty (BAR) — w BIOS-ie trzeba włączyć *Above 4G Decoding* (X10DRi-T4+ to obsługuje), a w maszynie wirtualnej może być potrzebne większe okno MMIO (opcja OVMF) — do sprawdzenia;
- używane, z centrów danych, bez gwarancji. Podział karty między maszyny wirtualne (vGPU) wymaga płatnej licencji NVIDIA — w domu się nie opłaca.

| Karta | Pamięć | Przepustowość | Architektura i wsparcie | Cena (orientacyjnie, 12.2026) | Ocena |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Tesla V100 16 GB PCIe | 16 GB HBM2 | 900 GB/s | Volta: bez CUDA 13, ostatni sterownik R580; 250 W | ok. 1,8–2,6 tys. zł (Allegro) | tania i szybka, ale 16 GB i koniec wsparcia — najwyżej tani pomost na teraz |
| Tesla V100 32 GB PCIe | 32 GB HBM2 | 900 GB/s | jak wyżej | ok. 750–1050 USD | jedyna V100 z sensem: więcej pamięci niż 3090 przy podobnej szybkości generowania, ale oprogramowanie zamrożone na CUDA 12 — tylko wyraźnie taniej niż 3090 (rozdz. 0d) |
| V100 SXM2 32 GB z przejściówką na PCIe | 32 GB HBM2 | 900 GB/s | jak wyżej | moduł ok. 450–750 USD + przejściówka z chłodzeniem ok. 150–350 USD | projekt hobbystyczny, nie do pracy 24/7 bez nadzoru |
| Tesla P40 24 GB | 24 GB GDDR5 | 347 GB/s | Pascal: bez CUDA 13, bardzo wolne obliczenia FP16; 250 W | ok. 1,5–2 tys. zł | odpada: wolno wczytuje długie wejście, a takie są zadania Alfreda w tle |
| Tesla P100 16 GB | 16 GB HBM2 | 732 GB/s | Pascal: bez CUDA 13 | — | odpada |
| Tesla T4 16 GB | 16 GB GDDR6 | 320 GB/s | Turing (wspierana); 70 W, niski profil | ok. 420–600 USD | oszczędna, ale wolna pamięć — najwyżej do rozpoznawania mowy i małych modeli |
| A10 24 GB | 24 GB GDDR6 | 600 GB/s | Ampere (wspierana); 150 W, jeden slot | wyraźnie drożej niż używana 3090 | odpada: ta sama pamięć co 3090, wolniejsza i droższa |
| A100 40 GB PCIe | 40 GB HBM2 | 1555 GB/s | Ampere (wspierana); 250 W | ok. 2–3,5 tys. USD (do sprawdzenia) | najlepsza z serwerowych (pamięć, szybkość, długie wsparcie), ale ok. dwa razy droższa od 3090 i wymaga kanału chłodzącego — przy większym budżecie |
| Quadro RTX 8000 48 GB (stacja robocza) | 48 GB GDDR6 | 672 GB/s | Turing (wspierana); ok. 260–295 W, turbina | ok. 1,7–2,4 tys. USD | 48 GB w jednej karcie bez kanału chłodzącego (turbina wydmuchuje powietrze na zewnątrz); pamięć wolniejsza niż w 3090 |
| AMD Instinct MI50 32 GB | 32 GB HBM2 | 1024 GB/s | gfx906: ROCm porzucony; 300 W | ok. 300–830 USD | odpada: tylko llama.cpp przez Vulkan, rozpoznawanie mowy i osadzenia bez CUDA |

Ceny w USD pochodzą z ofert zagranicznych — do tego przesyłka i VAT.

**Wniosek:**
- docelowo nadal **używana RTX 3090 24 GB**: długie wsparcie (Ampere), najlepsza cena za GB, zwykłe chłodzenie i zasilanie;
- więcej pamięci później: druga 3090 (razem 48 GB), a przy większym budżecie A100 40 GB albo Quadro RTX 8000 48 GB;
- **V100 32 GB** tylko wtedy, gdy trafi się wyraźnie taniej niż 3090, a zamrożone oprogramowanie (CUDA 12, sterownik R580) jest do przyjęcia — szczegóły w rozdz. 0d;
- **V100 16 GB** (ok. 2 tys. zł) ma sens jako tani pomost, jeśli GPU ma się pojawić od razu, a nie po spadku cen. Po zakupie docelowej karty można ją sprzedać albo przekazać maszynie HPS-u.

## 0d. Tesla V100 32 GB a RTX 3090 (19.12)

**W skrócie:** V100 32 GB daje najwięcej pamięci za złotówkę wśród kart z CUDA, a jej szybkość przy obciążeniu Alfreda wystarcza. Z RTX 3090 przegrywa wsparciem oprogramowania (koniec w 2028 r.) i montażem (chłodzenie i zasilanie do dorobienia). Ma sens, jeśli kupujesz w ciągu ok. roku i wyraźnie taniej niż 3090.

| | Tesla V100 32 GB PCIe | RTX 3090 24 GB (używana) |
| :--- | :--- | :--- |
| Pamięć | 32 GB HBM2 z ECC | 24 GB GDDR6X |
| Generowanie (llama.cpp, model 7–8B, Q4) | ok. 130–145 tokenów/s | ok. 160–177 tokenów/s |
| Wczytywanie promptu (pp512, ten sam model) | ok. 2,8–3,1 tys. tokenów/s | ok. 5,5–6 tys. tokenów/s |
| Wsparcie | CUDA najwyżej 12.x; sterownik R580 to ostatnia gałąź, wsparcie do ok. połowy 2028 r. | bieżące (Ampere jest w CUDA 13) |
| Chłodzenie | pasywne — kanał z wentylatorem do dorobienia | własne wentylatory |
| Zasilanie | 250 W, złącze 8-pin CPU (EPS) — przejściówka z 2× PCIe 8-pin | ok. 350 W, 2–3× PCIe 8-pin |
| Wymiary | 2 sloty, 26,7 cm (z kanałem szac. ok. 35 cm) | 3 sloty, ok. 30 cm |
| Konfiguracja | *Above 4G Decoding*, duże okno MMIO w maszynie wirtualnej, zamknięty moduł jądra sterownika (otwarte moduły NVIDIA obsługują karty dopiero od Turinga) | standardowa |
| Praca 24/7 | karta serwerowa, pamięć z ECC | konsumencka, gorąca pamięć na tylnej stronie |
| Cena (12.2026, orientacyjnie) | ok. 750–1050 USD + przesyłka i VAT (szac. 3,5–5 tys. zł) | ok. 4,8–6,3 tys. zł |

Wyniki llama.cpp pochodzą z testów społeczności (Llama 7–8B, Q4) — do potwierdzenia na modelach Alfreda.

**Co daje 8 GB więcej:** na jednej karcie mieszczą się naraz Qwen3.5-35B-A3B w Q4, rozpoznawanie mowy, osadzenia i duży kontekst. Można też trzymać Qwen3.5-35B-A3B w Q5 (bez rozpoznawania mowy na GPU) albo dwa modele naraz (np. Qwen3.5-35B-A3B Q4 i Bielik 11B Q4). Na 3090 trzeba wybierać: Q4 z rozpoznawaniem mowy na CPU albo IQ4_XS z rozpoznawaniem mowy na GPU.

**Czy wolniejsze wczytywanie promptu przeszkadza:** raczej nie. Zadania Alfreda w tle to szac. ok. 1 mln tokenów wejścia dziennie; V100 przerobi je w kilkanaście–kilkadziesiąt minut, więc karta i tak przez większość doby czeka. Różnicę widać w trybie awaryjnym bez Gemini: odpowiedź z kontekstem kilku tysięcy tokenów to szac. 4–5 s na V100 i 2–3 s na 3090 (mniej, gdy stała część promptu jest w pamięci podręcznej).

**Ryzyka V100:**
- koniec wsparcia: po połowie 2028 r. sterownik nie dostanie już poprawek. Karta będzie działać dalej, ale oprogramowanie w maszynie Alfreda trzeba zamrozić (np. Ubuntu 24.04 LTS, sterownik R580, CUDA 12). Nowe wersje bibliotek stopniowo porzucają Voltę — rozpoznawanie mowy na CUDA może wymagać własnej kompilacji ONNX Runtime (do sprawdzenia);
- chłodzenie własnej roboty: awaria wentylatora oznacza dławienie karty. Potrzebny wentylator klasy serwerowej, a temperatura karty w samokontroli (F17) z alertem;
- wiek: karty z lat 2018–2019 po pracy w centrach danych, bez gwarancji.

**Wniosek:**
- **V100 32 GB** — jeśli kupujesz w ciągu ok. roku i razem z kanałem chłodzącym i przejściówką wychodzi co najmniej ok. 1,5 tys. zł taniej niż 3090. Dostajesz wtedy więcej pamięci za mniej, a szybkość wystarcza. Przy cenach z 19.12 ten warunek nie jest spełniony (rozdz. 0f);
- **RTX 3090** — jeśli kupujesz później (bliżej końca wsparcia Volty), różnica w cenie jest mała albo nie chcesz dorabiać chłodzenia. Pozostaje propozycją w DESIGN.md (pkt 3.3.A);
- rzadziej spotykana **V100S 32 GB** ma szybszą pamięć (1134 GB/s); w podobnej cenie jest lepsza od zwykłej V100.

## 0e. Radeon AI PRO R9700 32 GB (19.12)

**W skrócie:** najlepsza nowa karta z 32 GB w jednej obudowie — z gwarancją, turbiną i długim wsparciem — ale dziś kosztuje mniej więcej dwa razy tyle co używana RTX 3090 i nie ma CUDA. Ma sens, gdy stanieje do ok. 7 tys. zł.

| | Radeon AI PRO R9700 32 GB (nowa) | RTX 3090 24 GB (używana) | Tesla V100 32 GB (używana) |
| :--- | :--- | :--- | :--- |
| Architektura | RDNA 4 (Navi 48), 64 CU | Ampere | Volta |
| Pamięć | 32 GB GDDR6, 640 GB/s | 24 GB GDDR6X, 936 GB/s | 32 GB HBM2 z ECC, 900 GB/s |
| Qwen3.5-35B-A3B (Q4) w llama.cpp | ok. 130–145 tokenów/s generowania i ok. 2,7–3 tys. tokenów/s wczytywania promptu (testy społeczności, Vulkan i ROCm) | mieści się tylko bez rozpoznawania mowy na GPU | mieści się z zapasem; prompt wczytuje wyraźnie wolniej (rozdz. 0d) |
| Oprogramowanie | ROCm 7 albo Vulkan, bez CUDA; architektura obecnej generacji | CUDA, bieżące wsparcie | CUDA najwyżej 12.x, sterownik do ok. połowy 2028 r. |
| Chłodzenie i zasilanie | turbina wydmuchująca powietrze na zewnątrz, 2 sloty, 300 W, złącze 12V-2x6 (16-pin) | 3 sloty, ok. 350 W, 2–3× 8-pin | pasywne (kanał do dorobienia), 250 W, EPS |
| Gwarancja | tak | nie | nie |
| Cena (12.2026, orientacyjnie) | ok. 9,9–11,2 tys. zł | ok. 4,8–6,3 tys. zł | szac. 3,5–5 tys. zł |

**Co działa z Alfredem na karcie AMD:**
- model językowy, osadzenia, reranker i odczyt zdjęć paragonów — llama.cpp działa na Vulkanie (wystarczy sterownik Mesa, bez ROCm) albo na ROCm;
- rozpoznawanie mowy zostaje na CPU, tak jak dziś w projekcie. Gotowe przyspieszenie GPU w sherpa-onnx jest dla CUDA; na AMD wymagałoby samodzielnej budowy ONNX Runtime (MIGraphX) — do sprawdzenia;
- przekazanie karty do maszyny wirtualnej: karty RDNA 4 miewają w Proxmoksie kłopoty z resetem (kolejne uruchomienie maszyny wirtualnej potrafi się nie udać bez restartu serwera). Bezpieczniej uruchomić serwer modelu (`llama-server`) w kontenerze LXC na hoście — sterownik `amdgpu` jest w jądrze Proxmoksa — a Alfred łączy się z nim po sieci wewnętrznej. To zmienia założenie z pkt 3.3.A (karta w maszynie Alfreda) — do decyzji przy zakupie;
- PCIe 3.0 wystarcza; Broadwell nie obsługuje Resizable BAR, ale karta działa bez tego;
- złącze 12V-2x6: przewód z zasilacza (jeśli go ma) albo przejściówka z 2–3× 8-pin.

**Wniosek:**
- propozycja się nie zmienia: **używana RTX 3090** daje najwięcej za złotówkę;
- **R9700** — jeśli zależy Ci na nowej karcie z gwarancją, 32 GB i turbiną, a cena spadnie do ok. 7 tys. zł (sugerowana cena 1299 USD to ok. 6 tys. zł z VAT). Wtedy byłaby najlepszym wyborem mimo braku CUDA;
- przy obecnej cenie (ok. 10–11 tys. zł) lepiej wypadają dwie używane RTX 3090 (razem 48 GB), a jeśli karta ma być nowa i z CUDA — dwie RTX 5060 Ti 16 GB (razem 32 GB, ok. 7,6–9,8 tys. zł; wolniejsze, ale z CUDA).

## 0f. Ceny sprawdzone przez Przemka (19.12) i wniosek

| Karta | Cena | Akcesoria | Razem (szac.) |
| :--- | :--- | :--- | :--- |
| RTX 3090 24 GB (używana) | ok. 6000 zł | — | ok. 6000 zł |
| Tesla V100 32 GB | ok. 5500 zł | kanał z wentylatorem i przejściówka EPS, ok. 150–300 zł | ok. 5650–5800 zł |
| Tesla V100 16 GB | ok. 1800 zł | jak wyżej | ok. 1950–2100 zł |

- **V100 32 GB odpada:** z akcesoriami jest tańsza od 3090 tylko o ok. 200–350 zł, a warunek z rozdz. 0d to co najmniej ok. 1,5 tys. zł. Za taką różnicę nie warto brać końca wsparcia w 2028 r., chłodzenia do dorobienia i dwa razy wolniejszego wczytywania promptu.
- **Karta docelowa: RTX 3090**, kiedy zdecydujesz się na zakup (zaktualizowane w rozdz. 0h).
- **V100 16 GB jako tani pomost (opcjonalnie; zastąpione rozdz. 0h — lepszą pierwszą kartą jest RTX 3060 12 GB):** za ok. 2 tys. zł GPU może pracować od razu, zamiast czekać na spadek cen:
  - Bielik 11B (Q6) w całości na GPU razem z osadzeniami — szybki tryb awaryjny bez Gemini;
  - albo Qwen3.5-35B-A3B częściowo na GPU (część ekspertów na CPU) — zadania w tle szybciej niż na samym CPU;
  - osadzenia i reranker, a jeśli ONNX Runtime zadziała z Voltą — także rozpoznawanie mowy;
  - RX 5500 XT można wtedy wyjąć. Po zakupie 3090 (gniazdo x16 przy CPU2) karta V100 może przejść do gniazda x16 przy CPU1 i obsługiwać HPS (jego maszyna działa na gnieździe 1; modele obrazu na CUDA) albo zostać sprzedana.
- **Dwie V100 16 GB** (razem 32 GB, ok. 4 tys. zł z akcesoriami) są możliwe, ale ich nie polecam: dwa kanały chłodzące, oba gniazda x16 zajęte (nie zostaje miejsca na 3090), podwójny pobór w spoczynku i ten sam koniec wsparcia.

## 0g. Intel Arc B580 12 GB (nowa, ok. 1800 zł; 19.12)

**W skrócie:** w Newtonie się nie sprawdzi. Karty Arc wymagają Resizable BAR, którego platforma Broadwell nie ma, a przy tej samej cenie co V100 16 GB B580 ma mniej pamięci i mniej więcej połowę jej szybkości.

| | Intel Arc B580 12 GB (nowa) | Tesla V100 16 GB (używana) |
| :--- | :--- | :--- |
| Pamięć | 12 GB GDDR6, 456 GB/s | 16 GB HBM2, 900 GB/s |
| llama.cpp, model 7–8B Q4 (testy społeczności) | ok. 65–75 tokenów/s generowania, ok. 1,3–2 tys. tokenów/s wczytywania promptu | ok. 130–145 i ok. 2,8–3,1 tys. tokenów/s (ten sam układ co V100 32 GB) |
| Oprogramowanie | SYCL, Vulkan, OpenVINO — bez CUDA; architektura obecnej generacji | CUDA 12, sterownik do ok. połowy 2028 r. |
| Wymagania platformy | Resizable BAR (Newton go nie ma); PCIe 4.0 x8, więc w PCIe 3.0 złącze ma połowę przepustowości | *Above 4G Decoding* (jest) |
| Montaż | zwykła karta z wentylatorami, ok. 190 W, 1–2× 8-pin | kanał z wentylatorem i przejściówka EPS |
| Gwarancja | tak | nie |
| Cena | ok. 1800 zł | ok. 1800 zł + akcesoria ok. 150–300 zł |

**Ryzyka B580 w Newtonie:**
- bez Resizable BAR karty Arc działają wyraźnie gorzej także przy obliczeniach (wczytywanie modelu, prompt, pamięć kontekstu), a stos SYCL może się w ogóle nie uruchomić; Vulkan jest bardziej odporny;
- przekazanie do maszyny wirtualnej wymaga nowego QEMU (co najmniej 9.2), a po awarii sterownika w maszynie wirtualnej karta potrafi wymagać pełnego wyłączenia zasilania serwera — kłopotliwe w serwerowni;
- rozpoznawanie mowy na GPU: gotowe przyspieszenie w sherpa-onnx jest dla CUDA; droga przez OpenVINO wymagałaby własnej pracy.

**Plusy:** nowa, z gwarancją, zwykłe chłodzenie, długie wsparcie, dobry silnik wideo i OpenVINO. W nowoczesnym komputerze z Resizable BAR byłaby dobrym akceleratorem obrazu (np. dla HPS-u), ale nie w Newtonie.

**Wniosek:** jako tania pierwsza karta lepsza jest RTX 3060 12 GB (rozdz. 0h).

**Arc Pro B65 32 GB (ASRock, ok. 6700 zł; 19.12):** większy układ Battlemage (BMG-G31), 32 GB GDDR6, 608 GB/s, ok. 200 W, PCIe 5.0 x16, nowa z gwarancją. Ma ten sam problem z Resizable BAR w Newtonie, a w llama.cpp (SYCL) z modelem Qwen ok. 35B-A3B osiąga według testów społeczności tylko ok. 45–55 tokenów/s generowania i ok. 500–650 tokenów/s wczytywania promptu. Typowe zadanie zajmuje ok. 9 s — dłużej niż na dwóch RTX 3060, które kosztują ok. 40% jej ceny. Nawet przy optymistycznym założeniu (szybszy Vulkan) wypada najsłabiej z kart mieszczących cały model (rozdz. 0h). Odpada.

## 0h. Najlepszy stosunek szybkości do ceny (19.12)

> **Kryterium Przemka:** szybkość tokenów dla Alfreda na złotówkę. Pobór prądu i sprawność energetyczna nie mają znaczenia — prądu w serwerowni Przemek nie opłaca, a zasilacz to be quiet! Straight Power 11 1200 W.

**Zasada:** główny model Alfreda (Qwen3.5-35B-A3B w Q4, ok. 20 GB) albo mieści się w pamięci kart, albo część ekspertów liczy CPU. W tym drugim przypadku o szybkości generowania decyduje głównie CPU, więc szybsza karta niewiele pomaga — liczy się tania pamięć. Gdy model mieści się w całości, decydują przepustowość pamięci karty (generowanie) i jej moc obliczeniowa (wczytywanie promptu).

> **Aktualizacja (20.12):** w propozycji v5 model ciągły to Bocian S 1.0 — ta sama architektura MoE 35B-A3B co Qwen (Q4_K_M ok. 22 GB, IQ4_XS ok. 19 GB — szac.), więc wnioski poniżej się nie zmieniają; przy 24 GB lepiej IQ4_XS. Model nocny Qwen3.8-27B (gęsty, Q4_K_M ok. 16,5 GB) zmieści się na GPU tylko przy nocnej zamianie modeli ([propozycja-v5.md](propozycja-v5.md)).

**Miara:** czas typowego zadania — 3000 tokenów wejścia i 200 tokenów odpowiedzi (przyrost L2, streszczenie wiadomości albo odpowiedź w trybie awaryjnym) — oraz liczba takich zadań na godzinę w przeliczeniu na 1000 zł ceny.

| Wariant | Cena (zł, szac.) | Cały model na GPU | Wczytywanie promptu (tokenów/s) | Generowanie (tokenów/s) | Czas zadania | Zadań/h na 1000 zł |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| dziś: tylko CPU (gniazdo 2) | 0 | — | ok. 80 | ok. 15 | ok. 50 s | — |
| RTX 3060 12 GB (używana) | ok. 1300 | nie (ok. połowa ekspertów na CPU) | ok. 900 | ok. 40–45 | ok. 8 s | **ok. 345** |
| RTX 2080 Ti 22 GB (przeróbka pamięci) | ok. 2400 | tak (IQ4_XS) | ok. 1500 | ok. 85 | ok. 4,4 s | **ok. 345** |
| Tesla V100 16 GB z akcesoriami | ok. 2000 | nie (ok. 30% ekspertów na CPU) | ok. 1000 | ok. 60 | ok. 6,3 s | ok. 285 |
| 2× RTX 3060 12 GB (razem 24 GB) | ok. 2600 | tak (IQ4_XS z zapasem) | ok. 1200 | ok. 70 | ok. 5,4 s | **ok. 260** |
| RTX 3090 24 GB (używana) | ok. 6000 | tak | ok. 2000–2400 | ok. 110–130 | ok. 3 s | ok. 200 |
| 2× Tesla V100 16 GB z akcesoriami | ok. 4000 | tak | ok. 1000 | ok. 90 | ok. 5,2 s | ok. 170 |
| RTX 5060 Ti 16 GB (nowa) | ok. 4300 | nie | ok. 1100 | ok. 60 | ok. 6 s | ok. 140 |
| Radeon AI PRO R9700 32 GB (nowa) | ok. 10 500 | tak | ok. 2700–3000 | ok. 130–145 | ok. 2,5 s | ok. 135 |
| Tesla P40 24 GB z akcesoriami | ok. 1900 | tak | ok. 250–350 | ok. 45–55 | ok. 14 s | ok. 135 |
| Tesla V100 32 GB z akcesoriami | ok. 5700 | tak | ok. 1050 | ok. 100 | ok. 4,9 s | ok. 130 |
| Intel Arc Pro B65 32 GB (nowa) | ok. 6700 | tak | ok. 500–650 (SYCL) | ok. 45–55 | ok. 9 s | ok. 60 |

Wyniki dla RTX 3090, R9700, P40 i Arc Pro B65 pochodzą z testów społeczności z modelami Qwen3/Qwen3.5 ok. 30–35B-A3B; pozostałe to szacunek na podstawie przepustowości pamięci, mocy obliczeniowej i podziału modelu między kartę a CPU. Niepewność to ok. ±30–50%, więc ranking jest pewny tylko tam, gdzie różnice są duże. Do potwierdzenia pomiarem (`llama-bench`) na docelowym modelu. Ceny: RTX 3060 — oferty używanych (ok. 1200–1350 zł), RTX 3090 i Tesle — sprawdzone przez Przemka, RTX 2080 Ti 22 GB — ok. 500 USD z przesyłką i VAT.

**Wnioski:**
- **Najlepszy stosunek bez ryzyka: RTX 3060 12 GB** — zadania ok. 6 razy szybciej niż na samym CPU za ok. 1300 zł. Zwykła karta, Ampere z długim wsparciem CUDA. Część modelu liczy jednak CPU (gniazdo 2); mniejszy model (np. Bielik 11B w Q6, ok. 9 GB) mieści się w całości.
- **Dwie RTX 3060** (razem 24 GB, ok. 2600 zł) mieszczą cały główny model: zadanie ok. 5 s, ok. 9 razy szybciej niż dziś, przy wciąż bardzo dobrym stosunku. Można kupować po jednej.
- **RTX 3090** jest najszybsza w rozsądnej cenie (ok. 3 s na zadanie), ale za złotówkę daje mniej. Przy małym obciążeniu Alfreda różnicę względem dwóch 3060 widać głównie w trybie awaryjnym (ok. 3 s zamiast 5 s).
- **RTX 2080 Ti 22 GB** (fabrycznie 11 GB, pamięć dolutowana w Chinach) ma stosunek podobny do 3060 i mieści cały model, ale to przeróbka bez gwarancji — ryzyko awarii pamięci.
- **Odpadają przy tym kryterium:** V100 32 GB, RTX 5060 Ti, R9700, P40 (wolne wczytywanie promptu) i Arc Pro B65 (wolna w llama.cpp, brak Resizable BAR w Newtonie). V100 16 GB jako pomost przegrywa z RTX 3060: jest droższa, wymaga dorobienia chłodzenia i traci wsparcie w 2028 r., a zysk (ok. 6 s zamiast 8 s na zadanie) nie równoważy ceny.

**Proponowana ścieżka:** jedna używana RTX 3060 12 GB (gniazdo x16 przy CPU2), druga taka sama później (drugie gniazdo x16 — wcześniej dysk NVMe z przejściówki trzeba przenieść do gniazda x8, rozdz. 4) — razem ok. 2600 zł za cały główny model na GPU. RX 5500 XT można wtedy wyjąć. Jeśli kiedyś zabraknie szybkości, obie 3060 można sprzedać i przejść na RTX 3090.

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

- ~~miejsce w obudowie~~ — obudowa 4U jest duża, a karta może leżeć poziomo nad płytą główną na przedłużce PCIe (riser). Przedłużka powinna być ekranowana i przeznaczona co najmniej do PCIe 3.0 x16. RTX 3090 jest ciężka (ok. 2 kg), więc potrzebny jest wspornik, a wentylatory i tylna płyta karty muszą mieć dopływ chłodnego powietrza;
- ~~model płyty głównej~~ — **Supermicro X10DRi-T4+**: 2× PCIe 3.0 x16, 3× x8 i 1× PCIe 2.0 x4. Karta do gniazda x16 przy CPU2 (nadruk „CPUx SLOTy” na płycie), drugie x16 zostaje na ewentualną drugą kartę;
- dysk NVMe w przejściówce zajmuje dziś jedno gniazdo x16. Przed drugą kartą przenieść go do gniazda PCIe 3.0 x8: dyskowi NVMe wystarczą 4 linie, więc nie straci szybkości, a prosta przejściówka M.2 → PCIe x4 (najlepiej z radiatorem) pasuje do gniazda x8. Nie do gniazda PCIe 2.0 x4 — tam dysk dostałby ok. połowę przepustowości. Jeśli w przejściówce są dwa dyski, gniazdo x8 obsłuży je po podziale linii na 2× x4 (ustawienie w BIOS-ie — do sprawdzenia). Gniazdo dla dysku nie może być zasłonięte chłodzeniem karty, a jeśli to dysk systemowy, po przeniesieniu trzeba sprawdzić kolejność rozruchu;
- ~~zasilanie~~ — karty mogą pobierać łącznie do ok. 700 W (zasilacz be quiet! Straight Power 11 1200 W), czyli wystarczy nawet na dwie RTX 3090 z ograniczeniem mocy. Przewody: RTX 3090 — 2–3× 8-pin (osobne przewody, bez rozgałęźników), RTX 5060 Ti — 1× 8-pin;
- RTX 3060 12 GB: 2 sloty, zwykle 1× 8-pin, złącze PCIe 4.0 x16 — w PCIe 3.0 ma pełne 16 linii, co pomaga, gdy część modelu liczy CPU. Przy dwóch kartach zajęte są oba gniazda x16; przed zakupem drugiej sprawdzić odstęp między gniazdami (w razie potrzeby druga karta na riserze);
- tylko RTX 5060 Ti: karty RTX 50 bywają niezgodne ze starszymi płytami z PCIe 3.0 (czarny ekran przy starcie). X10DRi-T4+ ma własną grafikę (BMC), więc ryzyko jest małe, ale przed montażem warto zaktualizować firmware karty narzędziem NVIDIA (*GPU UEFI Firmware Update Tool*);
- przekazanie karty do maszyny wirtualnej w Proxmoksie (IOMMU / VT-d). Karty NVIDIA działają w maszynach wirtualnych bez obejść od sterowników 465;
- co z RX 5500 XT: przekazać maszynie HPS-u (dekodowanie obrazu, modele obrazu przez Vulkan — do sprawdzenia) albo wyjąć;
- używana RTX 3090: test obciążeniowy przy odbiorze (także pamięci), temperatura pamięci GDDR6X (połowa kości jest na tylnej stronie karty), stan wentylatorów i termopadów; w pracy ograniczenie mocy do ok. 280–300 W (`nvidia-smi -pl`).

## 5. Wpływ na DESIGN.md

- pkt 2.1 (v2.32, v2.38): płyta X10DRi-T4+, zasilacz be quiet! Straight Power 11 1200 W (karty do ok. 700 W, prąd bez znaczenia), duża obudowa i montaż karty poziomo na riserze;
- pkt 3.3.A (v2.31–2.38): propozycja — używana RTX 3060 12 GB, później druga taka sama (razem 24 GB), alternatywa: używana RTX 3090 24 GB; karty dla maszyny Alfreda (model językowy, osadzenia, ewentualnie rozpoznawanie mowy), RX 5500 XT ewentualnie dla HPS-u;
- sekcja 6 pkt 3 (v2.32–2.38): kryterium, kandydaci i odrzucone karty;
- [DESIGN-hps.md](../DESIGN-hps.md) v0.4, rozdz. 8: nowa karta nie trafia do HPS-u.
