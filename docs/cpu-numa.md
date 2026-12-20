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

| Węzeł | Rdzenie | Co działa | Pamięć |
| :--- | :--- | :--- | :--- |
| **Węzeł 0** (gniazdo 1) | 6–8 dla maszyny HPS-u; kilka zarezerwowanych dla rozpoznawania poleceń; pozostałe dla Alfreda | HPS; rozpoznawanie mowy (polecenia i rozmowy), bramka audio, orkiestrator, router Gemini, `egress_guard`, Redis, PostgreSQL, Piper | z węzła 0 |
| **Węzeł 1** (gniazdo 2) | ok. 16–18 dla modelu ciągłego, reszta dla osadzeń, rerankera i — w szczycie — drugiego przejścia Canary | model ciągły (`llama.cpp`) | wagi i pamięć podręczna KV z węzła 1; tu trafi też ewentualna karta graficzna (gniazdo x16 przy CPU2) |
| **Noc** | węzeł 1 i wolne rdzenie węzła 0 (bez rdzeni HPS-u i poleceń) | model nocny; model ciągły zostaje wczytany, ale zwykle stoi | rozłożona na oba węzły (`--numa distribute`) albo tylko węzeł 1 — co okaże się szybsze w pomiarze, bo przy dwóch gniazdach dochodzi ruch między procesorami |
| **TrueNAS** (kopia nagrań z QNAP-a) | węzeł 0 — ma przekazany kontroler SATA z chipsetu (urządzenie `00:1f`), a chipset jest podłączony do CPU1. Dziś 16 vCPU bez przypięcia: zmniejszyć do ok. 4–8 albo dać im niższą wagę (`cpuunits`), żeby scrub i kopie nie zabierały mocy HPS-owi i rozpoznawaniu mowy | ZFS, udostępnianie kopii | 80 GB (głównie pamięć podręczna ZFS) — przypiąć do węzła 0 (`numa: 1`, `numa0: hostnodes=0,policy=bind`) |

**Budżet pamięci (szac.):** węzeł 0 — TrueNAS 80 GB, HPS ok. 16–32 GB, usługi Alfreda i bazy ok. 30–50 GB; węzeł 1 — model ciągły ok. 20–25 GB, model nocny ok. 17–29 GB i pamięć KV. Oba węzły (po 256 GB) mają duży zapas.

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
  - Pierwszy pomiar (20.12, `sysbench`, 1 wątek, zapis, blok 256 MB): ok. 6,9 GB/s. To typowy wynik jednego rdzenia Broadwella, który sam nie nasyci kontrolera pamięci; o szybkości modeli mówi dopiero test na wszystkich rdzeniach węzła.
  - Polecenie (po `apt install numactl`; blok musi być większy niż pamięć podręczna L3 procesora, czyli 50 MB):
    `numactl --cpunodebind=1 --membind=1 sysbench memory --threads=20 --memory-scope=local --memory-block-size=256M --memory-total-size=0 --memory-oper=read --time=30 run`
    — to samo z `--memory-oper=write`, dla węzła 0 (`--cpunodebind=0 --membind=0`) oraz krzyżowo (`--cpunodebind=1 --membind=0`), żeby zobaczyć koszt pamięci z drugiego gniazda.
  - Oczekiwane (szac.): odczyt ok. 50–65 GB/s na węzeł, zapis ok. 30–45 GB/s, odczyt z pamięci drugiego gniazda ok. 20–35 GB/s. Na węźle 0 wynik może być nieco niższy, bo działają tam maszyny wirtualne.
- **Obciążenie gniazda 1** przy 6 węzłach audio i ciągłej transkrypcji: czy zostaje zapas dla poleceń.
- **Czasy:** przyrost L2 i pierwsze słowo trybu awaryjnego z pamięcią podręczną KV.
- **Przebieg nocny** na próbce danych i szacunek czasu głębokiej przebudowy.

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
- **Ułożenie jest dobre dla szybkości modeli.** Każdy z 4 kanałów obu procesorów ma tyle samo pamięci (64 GB), więc cała pamięć przeplata się na 4 kanały: teoretycznie 76,8 GB/s na gniazdo, w praktyce szac. 55–65 GB/s. Z tego wynika (szac.):
  - model ciągły (ok. 3 mld aktywnych parametrów, Q4): ok. 10–20 tokenów/s generowania na jednym węźle;
  - model nocny (27B, gęsty): ok. 1,5–2,5 tokena/s w Q8 i 2,5–3 w Q4–Q5 na jednym węźle, a ok. 1,6–1,8 razy więcej przy rozłożeniu na dwa węzły.
- **Nie dokładać modułów do trzecich gniazd kanałów** — przy 3 modułach na kanał pamięć zwalnia, a 512 GB i tak wystarcza z dużym zapasem.
- **Do sprawdzenia: moduły 32 GB.**
  - Numer części (końcówka `-CPB`) wskazuje DDR4-2133, a pracują z 2400 MT/s.
  - Producent jest nieustawiony, a numer seryjny ten sam na wszystkich ośmiu — wygląda to na moduły regenerowane z przeprogramowanym opisem (SPD).
  - Pamięć ma ECC, więc ewentualne błędy będą widoczne. Warto sprawdzić liczniki błędów (`grep -H . /sys/devices/system/edac/mc/mc*/ce_count` albo dziennik BMC: `ipmitool sel elist`).
  - Jeśli liczniki rosną, ustawić w BIOS-ie 2133 MT/s; przepustowość spadnie o ok. 11%.
  - **Wynik z 20.12:** liczniki EDAC na wszystkich czterech kontrolerach pamięci (`mc0`–`mc3`) pokazują 0 błędów od ostatniego uruchomienia, a dziennik zdarzeń BMC (`ipmitool sel elist`, działa na hoście; zachowuje się między restartami) nie ma wpisów o ECC. 2400 MT/s może zostać. Liczniki i dziennik BMC będzie pilnować samokontrola (F17), z komunikatem przy każdym nowym błędzie.
  - Do TrueNAS przekazane jest całe urządzenie `00:1f` — oprócz kontrolera SATA także mostek LPC i SMBus (zwykle wymusza to grupa IOMMU); `ipmitool` na hoście mimo to działa.
