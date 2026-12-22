# Optymalizacja obliczeń na Newtonie: tanie mechanizmy przed dużymi modelami

> Analiza do DESIGN.md v2.26 (17.12). Propozycja — nic z tego nie jest jeszcze wpisane do DESIGN.md. Rozwija [modele.md](modele.md) (modele decyzyjne, predykcyjne i klasyfikatory) oraz punkty W1, W2, W9 i W14 z [przeglądu](przeglad-usprawnienia.md). Liczby oznaczone „szac.” to szacunki do sprawdzenia w pomiarach z etapu 0a (rozdz. 10). Rozdział 7.4 (wybór modelu lokalnego) dopisany razem z DESIGN.md v2.27. **W DESIGN.md v2.28 wpisane:** wariant B dla GPU (rozdz. 7.2), rozpoznawanie polecenia bez modelu językowego i rozpoznawanie mowy na CPU ([transkrypcja.md](transkrypcja.md)); analiza obrazu należy teraz do HPS-u ([DESIGN-hps.md](../DESIGN-hps.md)). Reszta kaskady czeka na decyzję (rozdz. 12, pytanie 1).

## 0. W skrócie

**Najdroższe na Newtonie jest wczytywanie promptu przez model w tle.** Procesory Xeon E5-2698 v4 (Broadwell) mają AVX2, ale nie mają AVX-512 ani AMX. Model MoE ok. 30B/A3B na jednym gnieździe wczytuje prompt z szybkością szac. 30–100 tokenów/s i generuje 6–12 tokenów/s (pkt 3.3.A). Każde 1000 tokenów wejścia to więc 10–33 s pracy gniazda 2, a każde 100 tokenów odpowiedzi — kolejne 8–17 s. Gemini kosztuje tokeny i ok. 2–3,5 s do pierwszego słowa (pkt 1.9, W2).

**Zasada: lejek.** Każda wypowiedź, wiadomość, dokument i klatka przechodzi przez coraz droższe stopnie. Każdy stopień albo rozstrzyga sprawę, albo przekazuje wyżej mniej danych i gotowe wskazówki: encje, kandydatów, dowody. Dzięki temu duży model czyta mało i odpowiada krótko.

```mermaid
flowchart LR
    A["Dane wejściowe"] --> B["Reguły i parsery"]
    B --> C["Wyszukiwanie"]
    C --> D["Osadzenia i klasyfikatory"]
    D --> E["Mały model na GPU"]
    E --> F["Qwen na CPU"]
    F --> G["Gemini"]
    B -.->|rozstrzygnięte| Z["Wynik"]
    C -.->|rozstrzygnięte| Z
    D -.->|rozstrzygnięte| Z
    E -.->|rozstrzygnięte| Z
    F -.->|rozstrzygnięte| Z
    G --> Z
```

Największe zyski (szac.):

| Zmiana | Efekt |
| :--- | :--- |
| L2 jako stan (JSON) aktualizowany krótkimi przyrostami przy zmianie tematu, zamiast przepisywania co 15–30 s; rozmowa jako ciągły kontekst w jednym slocie modelu | dziś jedna strefa wymaga 1,5–8× więcej mocy, niż ma gniazdo 2; po zmianie 5–30% gniazda na aktywną strefę |
| Polecenia i proste pytania bez modeli językowych: gramatyki zdań z lematyzacją, dopasowanie nazw, router na osadzeniach, odpowiedzi z szablonów | 60–80% wywołań głosowych bez Gemini; rozpoznanie polecenia w 1–20 ms zamiast ok. 100 ms na GPU |
| Adnotacje każdej wypowiedzi (encje, rodzaj wypowiedzi, osadzenie) liczone raz i używane przez L2, Wingmana, fakty i prezenty | modele językowe dostają kilka–kilkanaście procent wypowiedzi |
| Jedna usługa wyszukiwania (BM25 i wektory, filtry zakresu przed rankingiem) | Gemini dostaje kilka faktów zamiast całych plików: 40–50% mniej tokenów wejściowych |
| Paragony: OCR, parser paragonu fiskalnego i kontrola sum; model z obrazem tylko awaryjnie | model z obrazem dla 10–20% zdjęć zamiast wszystkich |
| Percepcja: dekodowanie tylko klatek kluczowych, bramka ruchu i bramka jakości twarzy | 2–4 rdzenie średnio zamiast 8–13 (W9) |

Do decyzji (rozdz. 12): wpis do DESIGN.md, wariant użycia GPU (rozdz. 7.2), zakres odpowiedzi lokalnych, lokalna Wikipedia, uczenie klasyfikatorów.

## 1. Gdzie Newton dziś traci moc

**Co już jest tanie** (zostaje bez zmian): silnik trybów i twarde blokady (reguły), filtr na wyjściu (porównanie ciągów słów), arbitraż węzłów i odrzucanie głosu Alfreda, TV i drugiej strony rozmowy zdalnej (krok 2 pkt 3 i 5), wykrywanie rozmowy zdalnej (reguły), etapy Wingmana (U18), formy imion z Morfeusza 2, statystyka zapasów, koszty mediów i raporty (SQL, pkt 3.3.J).

**Gdzie moc ucieka:**

| Zadanie (DESIGN.md) | Jak jest | Koszt (szac.) |
| :--- | :--- | :--- |
| L2 (krok 2 pkt 9) | model w tle co 15–30 s przepisuje ok. 400 tokenów na podstawie okna L1 | 1000–1500 tokenów do wczytania i 400 do wygenerowania: 45–115 s na aktualizację przy odstępie 15–30 s |
| `context:snapshot` (pkt 3.3.A) | model w tle | zbędne wywołania co 30–60 s; da się to złożyć kodem (W1) |
| Zakres, flagi, `known_to`, `hidden_from` (pkt 1.2 pkt 6) | model w tle dla każdej nowej informacji | stały strumień wywołań, choć `known_to` wynika wprost z HPS-u |
| Streszczenia wiadomości (pkt 3.3.B) | model w tle dla wszystkich wątków | większość wiadomości to „ok”, reakcje i krótkie odpowiedzi |
| Paragony ze zdjęć (pkt 3.3.J) | najpierw model z obrazem (np. Qwen3-VL-30B-A3B), OCR zapasowo | 1–2,5 tys. tokenów obrazu i kilkaset tokenów JSON: 1–3 min na paragon |
| Rozpoznanie polecenia (krok 4 pkt 1) | mały model językowy na GPU, ok. 100 ms | zajmuje GPU i wydłuża ścieżkę krytyczną, choć większość poleceń pasuje do gotowych zdań |
| Pytania o czas, pogodę, obecność, listę zakupów, kalendarz, wydatki | Gemini | tokeny i 2–3,5 s na pytanie, na które odpowiada jedno zapytanie do HA albo bazy |
| Kontekst dla Gemini (krok 4 pkt 3, krok 5) | pliki `brain/` dla kanału i definicje wszystkich narzędzi | 5–8 tys. tokenów wejścia; każda runda wywołania narzędzia wysyła cały kontekst jeszcze raz |
| Percepcja (krok 1, W9) | dekodowanie strumienia Reolinka i detekcja na CPU | 8–13 rdzeni gniazda 1 |

## 2. Zasady

1. **Najtańszy mechanizm, który wystarczy.** Każdy stopień ma jawny próg pewności, po którym kończy pracę. Każda eskalacja trafia do dziennika, a samokontrola (F17) pokazuje, jaki odsetek przechodzi wyżej.
2. **Zdarzenia zamiast zegara.** Modele uruchamia zmiana: nowy temat, nowe encje, koniec rozmowy, słowo „Alfred” — a nie stały interwał. Bezczynne rdzenie przechodzą w stany uśpienia, co obniża też pobór prądu (W18).
3. **Liczyć raz, używać wiele razy.** Każda wypowiedź dostaje adnotacje (encje, lematy, rodzaj wypowiedzi, osadzenie) raz, przy zapisie do L1. Korzystają z nich L2, Wingman, fakty, prezenty i wyszukiwanie. Wyniki trafiają do pamięci podręcznych: nagrania powtarzalnych zdań, osadzenia, aliasy produktów.
4. **Modele piszą mało.** Zamiast prozy — etykiety, identyfikatory i krótkie zmiany w JSON-ie, w formacie wymuszonym gramatyką (GBNF w llama.cpp). Zdania dla domowników, gdzie się da, powstają z szablonów z poprawną odmianą (Morfeusz 2, `name_forms` z rejestru osób).
5. **Modele czytają mało.** Do modelu trafia wybór: istotne wypowiedzi, encje, kandydaci i dowody z wyszukiwania. Stała część promptu jest zawsze na początku i zawsze taka sama, żeby działała pamięć promptu w llama.cpp i pamięć podręczna Gemini.
6. **Eskalacja w bezpiecznym kierunku.** Przy niepewności co do jakości — do mocniejszego modelu. Przy niepewności co do prywatności — bardziej restrykcyjnie (*Fail-Safe Private*), nigdy odwrotnie. Twarde blokady, zgody i tryby zostają regułami ([modele.md](modele.md), rozdz. 1). Szablon nie zastępuje oceny: gdy pytanie wymaga porównania, wyjaśnienia albo taktu, odpowiada Gemini.
7. **Duży model uczy małe.** Gemini tworzy syntetyczne przykłady po polsku, bez danych domowników, a Qwen oznacza lokalnie prawdziwe dane. Na tym uczą się małe klasyfikatory (rozdz. 8).
8. **Najpierw pomiar.** Modele i progi wybieramy po pomiarach z etapu 0a (rozdz. 10). Każdy stopień ma kryteria odbioru.

## 3. Rodzaje mechanizmów i ich koszt

| Stopień | Mechanizmy | Czas na element (szac.) | Gdzie | Przykłady w Alfredzie |
| :--- | :--- | :--- | :--- | :--- |
| **0. Reguły i parsery** | wyrażenia regularne, gramatyki zdań (`hassil` ze zdaniami HA), parsery dat, godzin, kwot i liczb, słowniki, maszyny stanów, SQL, szablony, Morfeusz 2 | mikrosekundy | CPU | polecenia domowe, terminy w rozmowie, paragony JSON, faktury znanych dostawców, opisy zdarzeń |
| **1. Wyszukiwanie i dopasowanie** | BM25 w PostgreSQL, trygramy (`pg_trgm`), dopasowanie przybliżone (`rapidfuzz`), tabele aliasów, odciski MinHash | mikrosekundy–milisekundy | CPU | nazwy urządzeń i pomieszczeń, produkty z paragonów, fakty L3, duplikaty |
| **2. Osadzenia i klasyczne modele** | osadzenia statyczne Model2Vec (np. `potion-multilingual-128M`: 256 wymiarów, tysiące zdań na sekundę na CPU); osadzenia do wyszukiwania: EmbeddingGemma-300M (ponad 100 języków, wektory przycinane do 256 wymiarów) albo polski `mmlw-roberta-base`; gotowy polski klasyfikator treści Bielik Guard (Sójka) 0.1B; regresja logistyczna, drzewa wzmacniane (LightGBM), kNN, filtry Kalmana, ukryte modele Markowa (HMM), wnioskowanie bayesowskie; model porządkujący wyniki (reranker, np. `polish-reranker-roberta-v3`) | 0,01–20 ms; reranker 50–300 ms dla 20 kandydatów | CPU; osadzenia i reranker także na GPU przez llama.cpp | router poleceń, zmiana tematu, rodzaj wypowiedzi, tematy wrażliwe, tożsamość, kategorie wydatków, treści nieodpowiednie dla dzieci |
| **3. Modele dźwięku i obrazu** | Silero VAD (ok. 0,2 ms na ramkę), Smart Turn v3 (koniec wypowiedzi, obsługuje polski, ok. 8 MB), openWakeWord, CAM++ albo ECAPA-TDNN (CAM++ ma o połowę mniej parametrów i jest ok. 3× szybszy przy podobnej skuteczności), Parakeet TDT 0.6B v3, whisper, mały detektor osób i pozy, SCRFD i ArcFace (twarze), OSNet (wygląd), PaddleOCR PP-OCRv5 (model dla alfabetu łacińskiego z polskimi znakami) | milisekundy–setki ms | CPU, GPU | percepcja i dźwięk |
| **4. Mały model językowy** | Bielik-1.5B albo 4.5B v3 (polskie modele SpeakLeash), Qwen3 1.7B albo 4B; Q4 w llama.cpp (Vulkan); Bielik-One (modele decyzyjne z rozkładem prawdopodobieństw, vLLM — rozdz. 7.4) | 0,1–3 s | GPU (RX 5500 XT) | krótkie decyzje i ekstrakcja przy długim wejściu (rozdz. 7.2) |
| **5. Duży model lokalny** | MoE z ok. 3 mld aktywnych parametrów (propozycja: Qwen3.5-35B-A3B — tekst i obraz w jednym modelu, rozdz. 7.4) | 10–90 s | CPU, gniazdo 2 | synteza L2, fakty z rozmowy, długie wątki, nietypowe dokumenty, tryb awaryjny |
| **6. Gemini** | Neon, Carbon, Hydrogen na poziomach rozumowania (pkt 1.7) | 0,5–5 s i tokeny | chmura | rozumowanie, narzędzia, mediator, otwarta rozmowa — tylko dane zsyntetyzowane |

## 4. Zadania Alfreda: co najpierw, kiedy wyżej

Kolumna „Do Qwena lub Gemini” to szacunek, jaka część przypadków dojdzie do dużego modelu.

> **Bielik Guard (Sójka)** (21.12, według wyszukiwania): polskie klasyfikatory bezpieczeństwa SpeakLeash — 0.1B (124 mln parametrów, na bazie `sdadas/mmlw-roberta-base`, wejście do 512 tokenów) i 0.5B (443 mln, na bazie `PKOBP/polish-roberta-8k`, do 8 tys. tokenów, wymaga `trust_remote_code`, czyli własnego kodu do przejrzenia). Zwracają niezależne prawdopodobieństwa pięciu kategorii: nienawiść i agresja, wulgaryzmy, treści seksualne, przestępstwa, samookaleczenia (próg domyślnie 0,5 — dostroić na własnych przykładach). To nie model językowy: tekst ocenia jednym przebiegiem, szac. kilkaset–1500 tokenów wejścia na sekundę na rdzeniach usług (0.1B), czyli kilkadziesiąt razy szybciej, niż czyta Bocian. Stopień 2 kaskady: na wyjściu Alfreda i na treściach z zewnątrz (wiadomości czytane na głos, podpowiedzi Wingmana), nie do analizy rozmów domowników. Nie wykrywa wstrzykiwania poleceń ani wycieku danych (to zadanie `egress_guard`) i nie zastępuje klasyfikatora tematów wrażliwych Alfreda (zdrowie, finanse, konflikty). Najpierw 0.1B (zwykła architektura RoBERTa, bez obcego kodu), np. w ONNX Runtime z własnego eksportu oficjalnych wag.

**Dźwięk i polecenia**

| Zadanie | Najpierw (stopnie 0–3) | Wyżej, gdy… | Do Qwena lub Gemini |
| :--- | :--- | :--- | :--- |
| Koniec wypowiedzi | VAD i Smart Turn v3 po każdej pauzie | — | 0 |
| Kto mówi | CAM++ albo ECAPA-TDNN i HPS (porównać na głosach domowników) | — | 0 |
| Rozmowy do L1 | bramki przed rozpoznawaniem mowy (rozdz. 5.1) | — | 0; mniej pracy dla Parakeeta |
| Rozpoznanie polecenia | gramatyki zdań HA i własne, lematyzacja (Morfeusz 2), dopasowanie nazw urządzeń i pomieszczeń, router na osadzeniach | router niepewny → Gemini szybki | 10–20% poleceń domowych |
| Proste pytania | szablony z danymi z HA i z bazy, z filtrami kanału i trybu jak w narzędziach (pkt 4.3) | pytanie złożone, porównanie, „dlaczego” | 20–40% pytań informacyjnych |
| Model i poziom Gemini | klasyfikator złożoności ([modele.md](modele.md)) | — | — |
| Kontekst dla Gemini | stała część z pamięcią podręczną, fakty wybrane wyszukiwaniem, pakiet narzędzi z routera, dane pobrane z góry (rozdz. 5.3) | — | 40–50% mniej tokenów |
| Treści nieodpowiednie dla dzieci na głos (`CHILDREN_PRESENT`; propozycja z 21.12) | klasyfikator Bielik Guard (Sójka) 0.1B na każdym fragmencie odpowiedzi przed syntezą mowy (szac. 20–60 ms na kilku rdzeniach usług) | fragment oznaczony → reszta kanałem prywatnym | 0 |

**Pamięć i rozmowy**

| Zadanie | Najpierw (stopnie 0–3) | Wyżej, gdy… | Do Qwena lub Gemini |
| :--- | :--- | :--- | :--- |
| `context:snapshot` | kod i szablony | — | 0 |
| L2 | podział na rozmowy i tematy, szkielet z encji i rodzajów wypowiedzi, wybór istotnych wypowiedzi (rozdz. 5.2) | zmiana tematu, 8–12 istotnych wypowiedzi, 60–90 s mowy, koniec rozmowy, słowo „Alfred” | 5–10× mniej wywołań, 2–4× krótsze prompty |
| Wingman | etapy jak dziś (U18), a do tego model użyteczności przerwania ([modele.md](modele.md)), podpowiedzi z szablonów i pomijanie powtórzonych podpowiedzi | fact-check wymagający porównania twierdzeń | 10–20% kandydatów |
| Fakty do L3 | `known_to` — osoby obecne w strefie rozmowy według HPS-u (tylko pewne tożsamości); `hidden_from` i zakres — słowniki („nie mów Marcie”, „niespodzianka”) i klasyfikator, przy niepewności sejf | wyciągnięcie faktów: jedno wywołanie na temat albo rozmowę | jedno wywołanie zamiast ciągłej klasyfikacji |
| Duplikaty faktów | osadzenia i te same encje | sprzeczne fakty | rzadko |
| Pomysły na prezenty (F22) | słownik wyzwalaczy („marzy mi się”, „przydałby się”) i klasyfikator | jest kandydat → zwięzła treść pomysłu | tylko kandydaci |
| Tematy wrażliwe i emocje (U7) | słownik i klasyfikator; ożywioną wymianę zdań zdradzają cechy dźwięku: głośność, nakładanie się mowy, tempo | — | 0 |
| Dygresje (U7) | warunki sprawdza kod: wspólne audytorium (`known_to`), podobieństwo tematu (osadzenia), brak emocji, limit; zapasowo treść z szablonu | kandydat przeszedł warunki → zdanie napisane w tle przez model ciągły ([by-the-way](../prompts/skills/by-the-way/SKILL.md)), zanim ktoś wywoła Alfreda | 0 |

**Wiadomości i dokumenty**

| Zadanie | Najpierw (stopnie 0–3) | Wyżej, gdy… | Do Qwena lub Gemini |
| :--- | :--- | :--- | :--- |
| Streszczenia wiadomości | odrzucenie „ok”, reakcji i naklejek; priorytet nadawców (przedszkole, kurier, rodzina) i słów („dziś”, „pilne”, „zebranie”, „opłata”); zadania F7 z terminów i kwot według szablonu | długi albo ważny wątek — nocą, kilka zadań równolegle | 10–30% wiadomości |
| Pilna wiadomość na zegarek | reguły nadawców i klasyfikator pilności | jedno zdanie streszczenia | tylko pilne |
| Paragony ze zdjęć | kadrowanie i prostowanie (OpenCV), PaddleOCR, parser paragonu fiskalnego, kontrola sum, NIP-u i stawek VAT (rozdz. 5.4) | kontrola się nie zgadza | 10–20% zdjęć |
| Nazwy produktów i kategorie | alias, dopasowanie przybliżone, kNN na osadzeniach; kategoria sklepu i produktu, poprawki domowników | nowa nazwa | każda nazwa najwyżej raz |
| Faktury i e-maile | szablony dostawców (Tauron, myORLEN, wspólnota, Allegro, Amazon) na tekście z PDF | nieznany układ | rzadko |
| Briefing (F6) | szablon z danych | opcjonalnie wygładzenie przez Gemini na danych zsyntetyzowanych | 0–1 dziennie |

**Percepcja i zdarzenia**

| Zadanie | Najpierw (stopnie 0–3) | Wyżej, gdy… | Do Qwena lub Gemini |
| :--- | :--- | :--- | :--- |
| Obraz z kamer | tylko klatki kluczowe, bramka ruchu, bramka jakości twarzy (rozdz. 5.5) | zdarzenie: minięcie się, wejście, niepewna tożsamość → pełna analiza przez kilka sekund | 0 |
| Czynności i zdarzenia (etapy 5–6) | reguły i HMM na danych HPS-u i HA, klasyfikator pozy, opisy z szablonów z odmianą | — | 0 |

**W efekcie Qwen (CPU) robi tylko:**
- przyrosty i porządkowanie stanu L2 (w wariancie B z rozdz. 7.2 przyrosty liczy GPU);
- wyciąganie faktów na koniec tematu albo rozmowy;
- streszczenia długich i ważnych wątków (nocą) oraz jedno zdanie o pilnej wiadomości;
- fact-check Wingmana, gdy trzeba porównać twierdzenia;
- dokumenty i paragony, których nie odczytał OCR z parserem, oraz nowe nazwy produktów;
- odpowiedzi w trybie awaryjnym bez Gemini.

**Gemini robi tylko:**
- pytania wymagające rozumowania, wiedzy ogólnej albo kilku narzędzi;
- mediatora i fact-check na prośbę;
- polecenia, których nie rozpoznał router;
- opcjonalnie: wygładzenie briefingu i raportów, rozstrzyganie sprzecznych faktów;
- poza ruchem domowym: syntetyczne dane do uczenia klasyfikatorów i warianty szablonów (rozdz. 8).

## 5. Najważniejsze przepływy

### 5.1. Dźwięk → L1

Większość bramek już jest w kroku 2. Zmiany: bramki działają **przed** rozpoznawaniem mowy, dochodzą krótkie dźwięki, Smart Turn i adnotacje.

1. **Wykrywanie mowy** (Silero VAD) — poza mową nic więcej nie działa. Słowo „Alfred” wykrywane jak dziś.
2. **Jedna wypowiedź, jedno rozpoznanie** (moduł 10, W9): w salonie tę samą rozmowę słyszą nawet 4 węzły, a rozpoznawany jest tylko dźwięk z najlepszego.
3. **Bramki przed rozpoznawaniem mowy** (milisekundy): głos Alfreda (znaczniki czasu odtwarzania), TV i Denon (sygnał wzorcowy, brak osoby w zasięgu), rozmowa zdalna, tryb prywatny, wyciszenie, głos osoby, której nie ma przy węźle (głos i tracker), bardzo krótkie dźwięki (poniżej ok. 0,25 s).
4. **Koniec wypowiedzi** — Smart Turn v3 po każdej pauzie. Wypowiedzi są lepiej pocięte, a polecenia nie czekają na długą ciszę.
5. **Rozpoznawanie mowy** — Parakeet, jak dziś. To nie jest główny koszt: godzina mowy to szac. kilka minut pracy kilku rdzeni. Bramki zmniejszają liczbę duplikatów i to, co przetwarzamy z telewizora, więc pomagają też prywatności.
6. **Adnotacje** (raz, przy zapisie do L1, 1–5 ms):
   - normalizacja liczb i dat, lematy (Morfeusz 2);
   - osoby z rejestru — odwrotny indeks form imion („Marcie” → `marta`);
   - terminy, kwoty, miejsca i produkty ze słowników;
   - rodzaj wypowiedzi: pytanie, propozycja, decyzja, zobowiązanie, potakiwanie;
   - tematy wrażliwe;
   - osadzenie Model2Vec.
7. **Prywatność:** adnotacje i osadzenia mają status L1 — tylko RAM, 5 min. Do L2 przechodzą tylko jako synteza.

### 5.2. L1 → L2

1. **L2 jako stan, nie proza.** `l2:state:<strefa>` (JSON) zawiera: uczestników, temat, stanowiska (do ok. 30 tokenów na osobę), ustalenia, otwarte pytania, terminy i kwoty. Przyrosty łączy kod, który pilnuje limitów. Tekst dla Gemini składa szablon z tego JSON-a. Model przepisuje całość tylko wtedy, gdy pola przekroczą limit.
2. **Szkielet bez modelu.** Encje, terminy, pytania bez odpowiedzi i kolizje z kalendarzem kod aktualizuje przy każdej wypowiedzi. To wystarcza Wingmanowi i często ścieżce krytycznej.
3. **Wybór wypowiedzi.** Do modelu trafiają tylko wypowiedzi istotne, czyli takie, które zawierają encje, są propozycją, decyzją, pytaniem lub sprzeciwem albo wnoszą coś nowego względem L2 (według osadzeń). Potakiwania, powtórzenia i rozmowy o niczym odpadają, a wypełniacze („yyy”, „no wiesz”) są usuwane. Zostaje szac. 20–40% wypowiedzi.
4. **Wyzwalacze:**
   - zmiana tematu — spadek podobieństwa osadzeń w oknie 4–6 wypowiedzi albo nowe encje;
   - 8–12 istotnych wypowiedzi albo 60–90 s mowy (W1);
   - koniec rozmowy;
   - słowo „Alfred” w tej strefie (najwyższy priorytet).
5. **Ciągły kontekst w slocie.** Rozmowa w strefie ma własny slot w `llama-server` (osobny kontekst modelu). Prompt rośnie tylko przez dopisywanie: instrukcje, stan L2, kolejne porcje wypowiedzi i przyrosty. Model wczytuje więc tylko nowe tokeny, bo początek ma w pamięci promptu (`cache_prompt`). Najpóźniej co 5 min slot jest budowany od nowa: instrukcje, aktualny stan i ostatnia minuta rozmowy.
6. **Wyjście:** przyrost JSON do 60–80 tokenów, w formacie wymuszonym gramatyką.
7. **Prywatność pamięci promptu.** Slot zawiera treść L1 (także tekst w postaci tokenów), więc podlega tym samym zasadom:
   - najwyżej 5 min;
   - czyszczony przy „zapomnij ostatnie 5 minut”, „tego nie zapisuj”, trybie prywatnym i wykryciu rozmowy zdalnej (usunięcie ok. 60 s wstecz oznacza przebudowę slotu);
   - nigdy nie jest zapisywany na dysk — zapis slotów (`--slot-save-path`) tylko dla stałych instrukcji.
8. **Koszt:** przyrost to 150–700 nowych tokenów (2–23 s) i do 80 tokenów odpowiedzi (7–13 s). Przy 20–30 przyrostach na godzinę rozmowy daje to 5–30% gniazda 2 na jedną aktywną strefę. Dziś jedna strefa potrzebuje 1,5–8× więcej mocy, niż ma gniazdo.
9. **Gdy ktoś woła Alfreda**, a przyrost nie jest gotowy w ok. 1 s, ścieżka krytyczna nie czeka: bierze aktualny stan L2 i szkielet.

### 5.3. Ścieżka krytyczna

1. **Słowo „Alfred”, weryfikacja mówcy i rozpoznanie mowy** — jak dziś (wariant GPU — rozdz. 7.2). Koniec wypowiedzi wykrywa Smart Turn.
2. **Rozpoznanie polecenia bez modelu językowego** (CPU, 1–20 ms):
   - lematyzacja i normalizacja (Morfeusz 2, liczby, czasy) oraz autopoprawki mówiącego i słownik domu (w DESIGN.md od v2.27, F26);
   - gramatyki zdań: polskie zdania z repozytorium intencji Home Assistant (`hassil` w orkiestratorze, jak proponuje P3 z przeglądu) i własne (tryb prywatny, „mam rozmowę”, „zapomnij”, minutniki, lista zakupów). Odmiana bywa problemem dla samych zdań HA — rozwiązują to lematyzacja i dopasowanie przybliżone nazw (aliasy encji i pomieszczeń, „tutaj” z pozycji mówiącego);
   - router na osadzeniach (Model2Vec z regresją logistyczną, a jeśli nie wystarczy — SetFit), uczony na przykładach syntetycznych i poprawkach. Trasy: `polecenie_domowe`, `pytanie_lokalne`, `gemini_szybki`, `gemini_narzędzia`, `gemini_rozumowanie`, `mediator` — z pewnością;
   - niepewność → Gemini szybki: lepiej zapłacić tokenami niż źle wykonać polecenie. Mały model językowy znika ze ścieżki krytycznej.
3. **Odpowiedzi lokalne** (`pytanie_lokalne`):
   - zapytanie do HA albo bazy, szablon z odmianą (Morfeusz 2, `name_forms`, liczebniki: „2 minuty”, „5 minut”) i mowa;
   - te same filtry kanału, trybu i dostępu głosowego co w narzędziach (pkt 4.3, U2) — np. „kto jest w domu” nie zostanie powiedziane na głos w `STRANGERS`;
   - kilka wariantów każdego szablonu, żeby Alfred nie brzmiał jak automat. Warianty może raz przygotować Gemini, bez danych domowników.
4. **Lżejsze zapytania do Gemini:**
   - kolejność promptu: na początku persona, zasady i pakiet narzędzi (zawsze identyczne, więc działa pamięć podręczna), na końcu zmienne: L2, `context:snapshot`, fakty;
   - **pakiety narzędzi:** 4–5 stałych zestawów (dom; kalendarz i pamięć; wydatki i rachunki; wiadomości; pełny) wybieranych przez router, zamiast ok. 20 definicji naraz;
   - **dane pobrane z góry:** dla przewidywalnych intencji orkiestrator od razu dołącza wyniki, np. wpisy kalendarza dla dnia rozpoznanego przez parser dat, obecność, listę zakupów. Odpada runda wywołania narzędzia, która wysyła cały kontekst jeszcze raz;
   - fakty L3 i fragmenty profilu domu wybrane wyszukiwaniem (rozdz. 6), po filtrach kanału;
   - limity długości odpowiedzi i rozumowania dla każdej trasy.
5. **Pamięć podręczna mowy:** zdania powtarzalne (potwierdzenia, *„Wysłałem Ci na zegarek”*, częste odpowiedzi z szablonów) są nagrane raz głosem ElevenLabs i odtwarzane lokalnie.
6. **Przygotowanie z wyprzedzeniem:** najczęstsze pytania o danej porze (zliczenia z dziennika tras, bez treści), np. rano pogoda i kalendarz — dane i tekst są gotowe, zanim padnie pytanie.

### 5.4. Paragony i dokumenty

1. **JSON** (Moja Biedronka, Lidl Plus) → parser, jak dziś.
2. **E-mail i PDF z tekstem** → szablony dostawców (wyrażenia regularne). Model tekstowy tylko dla nieznanych układów; nowy układ po potwierdzeniu staje się szablonem.
3. **Zdjęcie:**
   - kadrowanie, prostowanie i kontrast (OpenCV);
   - PaddleOCR PP-OCRv5 — model łaciński odczytuje polskie znaki; szac. 1–3 s na CPU (sprawdzić na Waszych paragonach);
   - parser paragonu fiskalnego: NIP, „PARAGON FISKALNY”, pozycje z literą stawki VAT, rabaty, „SUMA PLN”, PTU;
   - kontrola: suma pozycji równa sumie paragonu, sumy VAT, suma kontrolna NIP-u, data.
4. **Kontrola się zgadza** → koniec. **Nie zgadza się** → model z obrazem, najlepiej tylko dla wycinków z błędnymi wierszami.
5. **Nazwy produktów:** alias → `pg_trgm` i `rapidfuzz` → kNN na osadzeniach. Nowa nazwa trafia do modelu raz, potem zostaje aliasem na stałe (`product_aliases`).
6. **Kategorie:** sklep, produkt i poprawki domowników; model tylko dla nowych produktów.

Efekt (szac.): model z obrazem dla 10–20% zdjęć, a po kilku miesiącach prawie wszystkie nazwy produktów rozpoznane bez modelu.

### 5.5. Percepcja

> Od DESIGN.md v2.28 analizę obrazu wykonuje HPS — osobny system niezależny od Alfreda ([DESIGN-hps.md](../DESIGN-hps.md)); zasady poniżej dotyczą HPS-u.

1. **Czujniki mmWave i śledzenie w HPS-ie** (filtr Kalmana, przypisanie śladów) działają bez przerwy — to jest tanie.
2. **Dekodowanie tylko klatek kluczowych** strumienia pomocniczego (np. `ffmpeg -skip_frame nokey`, w kamerze klatka kluczowa co 1 s). Pełne dekodowanie tylko przez kilka sekund po zdarzeniu. Opcjonalnie dekodowanie sprzętowe na RX 5500 XT (W9).
3. **Bramka ruchu:** porównanie kolejnych klatek kluczowych; bez ruchu i bez zdarzenia nie ma detekcji. Ponowna identyfikacja co ok. 30 s na ślad zostaje (pkt 1.6).
4. **Mały detektor osób** w niskiej rozdzielczości. Poza tylko wtedy, gdy potrzebna jest czynność albo sylwetka.
5. **Bramka jakości twarzy:** wektor twarzy liczony tylko dla twarzy co najmniej 60–80 px, ostrej i zwróconej do kamery (odchylenie poniżej 30–40°). Wtedy jedna klatka z głównego strumienia.
6. **Wektor wyglądu** tylko po zdarzeniu grożącym zamianą śladów.
7. **Wnioskowanie wsadowe** dla wszystkich kamer (ONNX Runtime albo OpenVINO — porównać).

Efekt (szac.): 2–4 rdzenie średnio zamiast 8–13, więcej przy imprezie (wtedy percepcja zwalnia, pkt 1.9).

## 6. Wyszukiwanie

Jedna usługa `search_service` obsługuje: narzędzia Gemini (`search_memory_l3`, `search_message_digests`), Wingmana, wykrywanie duplikatów faktów, wybór kontekstu dla Gemini, aliasy produktów i archiwum dokumentów (F10).

1. **Zrozumienie zapytania bez modelu:** lematy (Morfeusz 2), osoby z rejestru po formach imion, zakresy dat z parsera („w zeszłym tygodniu”, „przed świętami”), kategorie ze słowników → filtry strukturalne.
2. **Najpierw filtry bezpieczeństwa:** zakres, `known_to`, `hidden_from`, tryb i nakładki są w zapytaniu SQL, zanim cokolwiek zostanie uszeregowane. Ten sam kod dla każdego wywołującego (pkt 4.3).
3. **Kandydaci z dwóch źródeł:**
   - BM25 na tekście z lematami. PostgreSQL 19 ma już wbudowaną konfigurację `polish` ze stemmerem Snowball (sprawdzić w wersji na Newtonie). Dokładniejsze lematy daje słownik ispell albo lematyzacja Morfeuszem w aplikacji;
   - wektory w `pgvector`: EmbeddingGemma-300M (przycięte do 256 wymiarów) albo `mmlw-roberta-base` — wybór po teście na 50 własnych pytaniach;
   - połączenie obu rankingów (*Reciprocal Rank Fusion*).
4. **Reranker** (np. `polish-reranker-roberta-v3`) tylko dla 20 najlepszych wyników i tylko w tle albo przy niejednoznacznych wynikach.
5. **Próg pewności:** poniżej progu Alfred mówi „nie wiem”, zamiast zostawiać zgadywanie modelowi.
6. **Indeksowanie w tle:** osadzenie liczone raz przy zapisie (milisekundy), razem z `model_id` (W17). Ponowne liczenie tylko po zmianie modelu. Zbiory są małe (do ok. 100 tys. elementów), więc wystarczy wyszukiwanie dokładne albo indeks HNSW.
7. **Opcja: lokalna polska Wikipedia** do fact-checku (Wingman, mediator). Indeks BM25 dla ok. 1,6 mln haseł powstaje w kilkadziesiąt minut. Wektory dla 10–15 mln fragmentów to jednorazowo kilka godzin pracy obu gniazd w nocy i kilka–kilkanaście GB na dysku (szac.). Zapytania nie opuszczają Newtona, a Gemini dostaje gotowe dowody zamiast korzystać z wyszukiwarki.

## 7. Modele językowe na Newtonie

### 7.1. Model w tle (llama.cpp, gniazdo 2)

- **Kolejka priorytetów** przed `llama-server` (W1, W14): odświeżenie po słowie „Alfred” > Wingman > L2 > streszczenia > paragony. Nowsze zadanie L2 dla tej samej strefy zastępuje starsze; zadania o niższym priorytecie są dzielone na krótkie kroki.
- **Drabina oszczędzania przy przeciążeniu:** najpierw rzadsze przyrosty L2 (tylko po słowie „Alfred” i na końcu rozmowy), potem Wingman tylko z szablonów, streszczenia i paragony przesunięte na noc.
- **2–4 sloty z ciągłym wsadem:** generowanie ogranicza przepustowość pamięci, a nie moc obliczeniowa, więc kilka zadań naraz daje szac. 1,5–2,5× większą łączną przepustowość — do zmierzenia.
- **Pamięć promptu** (`cache_prompt`): stałe instrukcje każdego zadania na początku. Zapis slotów na dysk tylko dla instrukcji, nigdy dla treści L1 (rozdz. 5.2).
- **Odpowiedzi** w JSON-ie z gramatyką i limitem tokenów.
- **Wątki** = fizyczne rdzenie gniazda 2, przypięcie NUMA (W10).
- **Kwantyzacja:** Q4_K_M; porównać z IQ4_XS na polskim zestawie testowym (W16). Dekodowanie spekulatywne przy MoE na CPU daje niewiele — tylko po pomiarze.

### 7.2. GPU (RX 5500 XT, 4 GB)

> **Stan (20.12, DESIGN.md v2.52):** w Newtonie nie ma dziś żadnej karty graficznej — ten rozdział jest nieaktualny. Osadzenia i reranker działają na CPU w części usług, a mały model do zadań w tle — tylko jeśli pomiary pokażą potrzebę, też na CPU.

> **Decyzja (17.12): wariant B** — wpisany do DESIGN.md v2.28. Wybór małego modelu na GPU po porównaniu jakości.

| | Wariant A (dziś w DESIGN.md) | Wariant B (propozycja) |
| :--- | :--- | :--- |
| Polecenia na tekst | whisper na GPU | Parakeet na CPU — ten sam model co dla L1, na rdzeniach zarezerwowanych dla ścieżki krytycznej (szac. 0,1–0,3 s na polecenie, W2) |
| Rozpoznanie polecenia | mały model językowy na GPU | bez modelu, na CPU (rozdz. 5.3) |
| Co robi GPU | przez ponad 99% czasu czeka (W1) | mały model językowy do zadań w tle z długim wejściem i krótkim wyjściem: przyrosty L2, wstępne wyciąganie faktów, ocena wiadomości (Bielik-4.5B v3 albo Qwen3-4B, Q4, ok. 3 GB); osadzenia i reranker przez llama.cpp |
| Zysk | — | GPU wczytuje prompt szac. 5–10× szybciej niż gniazdo CPU; ścieżka krytyczna nie konkuruje o GPU z zadaniami w tle; jeden model rozpoznawania mowy zamiast dwóch |
| Ryzyko | — | jakość Parakeeta dla poleceń i jakość modelu 4B przy L2 — do sprawdzenia |

Decyzja po pomiarach (rozdz. 10): WER poleceń whispera i Parakeeta oraz jakość przyrostów L2 z modelu 4B w porównaniu z 30B/A3B na tych samych nagraniach.

### 7.3. Gemini

- **Stała część promptu na początku** (persona, zasady, pakiet narzędzi) → bezpłatna pamięć podręczna po stronie Google. W tej części nie ma danych osobowych.
- **Pakiety narzędzi, dane pobrane z góry, fakty z wyszukiwania** (rozdz. 5.3).
- **Limity tokenów rozumowania** dla każdego poziomu.
- **Tryb wsadowy** dla zadań w tle (już w pkt 1.7).
- **Porządkowanie pamięci i raporty** (dziś Carbon/high wsadowo, pkt 1.7) w większości robi kod: duplikaty przez osadzenia, wygasanie przez reguły (N12), raporty z SQL i szablonów. Gemini tylko do sprzecznych faktów i opcjonalnej narracji.
- **Decisions API** (opcja z [modele.md](modele.md)) — gdy zapadnie decyzja o rozliczeniu Gemini API.

### 7.4. Który model lokalny

Ciężkie rozumowanie robi Gemini, więc model lokalny ma być przede wszystkim szybki na CPU Newtona i dobry w polszczyźnie. Jego zadania to przyrosty L2, streszczenia wiadomości, wyciąganie faktów, porządkowanie notatek głosowych i odpowiedzi w trybie awaryjnym. Dane z L1 i surowe wiadomości widzi tylko on, więc tu jakość polszczyzny ma znaczenie. Na Broadwellu o szybkości decyduje liczba aktywnych parametrów, a nie wielkość modelu, bo pamięci jest 512 GB.

> **Aktualizacja (20.12):** nowy kandydat na główny model — **Bocian S 1.0** (polska adaptacja Qwen4-35B-A3B, Apache 2.0; ta sama klasa szybkości co Qwen3.5-35B-A3B, dostrojony do narzędzi i odmiany imion), a do zadań nocnych **Qwen3.8-27B** (model gęsty z trybem rozumowania). Szczegóły: [propozycja-v5.md](propozycja-v5.md); DESIGN.md v2.40, sekcja 6 pkt 18.

| Model | Aktywne parametry | Szybkość na gnieździe 2 (szac.) | Polski | Obraz | Rola |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Qwen3.5-35B-A3B** (propozycja) | ok. 3 mld (MoE) | generowanie 6–12 tokenów/s, wczytywanie 30–100 tokenów/s | dobry | tak | główny model w tle, w trybie bez rozumowania; paragony bez osobnego modelu z obrazem; część warstw z uwagą liniową tanio obsługuje długi kontekst; ok. 20 GB w Q4 |
| Gemma 4 26B-A4B | ok. 4 mld (MoE) | ok. 25–35% wolniej | dobry, do porównania | tak | pierwszy kandydat, jeśli Qwen wypadnie słabo w polszczyźnie; ta sama linia co Gemini, więc podobny styl w trybie awaryjnym; ok. 16 GB w Q4 |
| Bielik 11B v3.2 | 11 mld (model gęsty) | szac. 4,5–7,5 tokena/s (Q8_0–Q4_K_M) — wolniej niż zmierzony Bocian S (9,2–9,5 w IQ3_S, 12,4 w Q4_K_M; [cpu-numa.md](cpu-numa.md), rozdz. 3); z dekodowaniem DFlash szac. 8–12 w Q4_K_M, wczytywanie promptu nadal ok. 22–29 | najlepszy w tej wielkości | nie | do porównania z DFlash (tryb awaryjny, nocne streszczenia), jeśli testy jakości pokażą przewagę |
| Bielik-Minitron 7B v3.0 | 7,35 mld (model gęsty; przycięty Bielik 11B v3.0) | zmierzone (21.12): Q4_K_M — generowanie 10,95 tokena/s, prompt 43, ale w słowach na sekundę wolniej niż Bocian S (tokenizer); Q8_0 — 6,6 i 30,5 ([cpu-numa.md](cpu-numa.md), rozdz. 3) | test 21.12: 88% kontroli bez narzędzi (Bocian 94%), narzędzi nie wywołuje | nie | odpada — brak przewagi nad Bocianem |
| Bielik-4.5B v3 | 4,5 mld (model gęsty) | zmierzone (21.12) na CPU w Q4_K_M: generowanie 15,7 tokena/s, prompt 63,9 (ok. 1,7–1,9 razy więcej słów na sekundę niż Bocian S); na GPU szybko (wariant B) | test 21.12: 83% kontroli bez narzędzi, bezbłędna odmiana imion domowników, pomija część poleceń, narzędzi nie wywołuje; polski tokenizer APT4 | nie | mały model kaskady (klasyfikacja, krótka ekstrakcja) — na rdzeniach usług obok Bociana albo na GPU (rozdz. 7.2) |
| Bielik 30B-A3B | ok. 3 mld (MoE) | jak Qwen3.5 | prawdopodobnie najlepszy | — | zapowiedziany przez SpeakLeash; gdy się ukaże, sprawdzić jako główny model |
| Bielik-One 4B / 7B / 11B | 4–11 mld (modele gęste) | decyzja to praktycznie wczytanie wejścia: szac. 50–70 (4B) do 22–29 (11B) tokenów/s | dostrojony do decyzji | nie | model decyzyjny (decyzja z rozkładem prawdopodobieństw z osobnych głowic; vLLM z dodatkiem SpeakLeash, bez wsparcia w llama.cpp) — stopień 4 kaskady, gdy będzie GPU |

**Nie polecam:** wariantów z trybem rozumowania (setki tokenów „myślenia” przy 6–12 tokenach/s), gęstych modeli od ok. 11 mld parametrów jako głównego (np. Gemma 4 31B) ani modeli klasy 70B.

**Jak wybrać:** wszyscy kandydaci mieszczą się jednocześnie w RAM (razem ok. 45 GB w Q4), a model to wpis w konfiguracji. Test na polskim zestawie (W16): przyrosty L2 z nagranych rozmów, streszczenia wiadomości, porządkowanie notatek głosowych, odmiana imion i poprawny JSON, do tego `llama-bench` (rozdz. 10). Wygrywa najtańszy model, który przejdzie próg jakości (DESIGN.md, sekcja 6 pkt 18).

## 8. Uczenie małych modeli bez wycieku danych

- **Dane syntetyczne z Gemini:** polecenia, pytania, rodzaje wypowiedzi, tematy wrażliwe, nazwy produktów. To wymyślone przykłady po polsku, bez danych domowników, więc mogą powstać w chmurze.
- **Nauczyciel lokalny:** Qwen w tle oznacza prawdziwe wypowiedzi (rodzaj wypowiedzi, temat), a mały klasyfikator uczy się na nich od razu, przyrostowo. Tekst nie jest zapisywany, zgodnie z zasadą L1 (tylko RAM, 5 min).
- **Poprawki domowników** — potwierdzenia na Signalu, przyciski „przydatne / nieprzydatne”, *„nie o to chodziło”* — to etykiety bez treści rozmów.
- **Przykłady z prawdziwych rozmów** zapisywane tylko za zgodą, jak przy *„Alfred, zgłoś błąd”* (7 dni, W6).
- **Uczenie** trwa sekundy–minuty na CPU, raz w tygodniu albo po określonej liczbie poprawek. Każdy model ma kartę, testy na zapisanym zestawie i monitoring dryfu ([modele.md](modele.md), zasada 7). Własny model statyczny można też w kilka minut wydestylować na CPU z wybranego modelu osadzeń (Model2Vec), bez żadnych danych.

## 9. Budżet: przed i po (szac.)

| Obszar | Dziś (DESIGN.md v2.26) | Po zmianach |
| :--- | :--- | :--- |
| Gniazdo 2 — L2 | jedna strefa: 1,5–8× ponad moc gniazda (W1) | 5–30% gniazda na aktywną strefę; w wariancie B — kilka procent |
| Gniazdo 2 — Wingman, fakty, wiadomości, paragony | wywołanie modelu dla każdego elementu | kilkanaście–kilkadziesiąt wywołań na dobę, głównie nocą i równolegle |
| Gniazdo 1 — percepcja | 8–13 rdzeni (W9) | 2–4 rdzenie średnio, więcej przy zdarzeniach |
| Gniazdo 1 — dźwięk | VAD, słowo „Alfred”, mówca i Parakeet | ok. 1–2 rdzeni, mniej duplikatów i dźwięku z TV |
| GPU | whisper i klasyfikator, zajęte przez mniej niż 1% czasu | wariant A bez zmian; wariant B — mały model językowy w tle |
| Ścieżka krytyczna | klasyfikacja ok. 100 ms na GPU, koniec wypowiedzi po stałej ciszy | 1–20 ms na CPU; wcześniejsze wykrycie końca wypowiedzi (Smart Turn) |
| Gemini — wywołania głosowe | wszystko poza prostymi poleceniami domowymi | 60–80% wywołań głosowych bez Gemini (polecenia domowe są lokalne już dziś, dochodzą typowe pytania) |
| Gemini — tokeny wejściowe na wywołanie | 5–8 tys. | 40–50% mniej |

## 10. Pomiary w etapie 0a i kryteria

| Co | Jak | Kryterium |
| :--- | :--- | :--- |
| Model w tle | `llama-bench` na gnieździe 2: wczytywanie i generowanie dla 512 i 2048 tokenów, 1, 2 i 4 zadania naraz; test pamięci promptu (drugie wywołanie wczytuje tylko nowe tokeny) | punkt wyjścia do budżetu z rozdz. 9 |
| GPU | llama.cpp (Vulkan) na RX 5500 XT: Bielik-4.5B v3 i Qwen3-4B (Q4) — szybkość i pamięć przy kontekście 4 tys. tokenów | mieści się w 4 GB |
| Polecenia na tekst | Parakeet na 4 wątkach i whisper na GPU: opóźnienie i WER na 50 poleceniach (W3) | do 0,3 s dla 3 s nagrania; WER porównywalny z whisperem (próg do ustalenia) |
| Koniec wypowiedzi | Smart Turn v3 na nagraniach domowników | do 60 ms; mało przedwczesnych „końców” |
| Rozpoznanie poleceń | 100 typowych poleceń: gramatyki z lematyzacją i router | pokrycie gramatyk co najmniej 80%, trafność routera co najmniej 90% |
| Osadzenia | Model2Vec, EmbeddingGemma-300M i `mmlw-roberta-base` na 4 wątkach: szybkość i trafność na 50 własnych parach pytanie–fakt | wybór modelu |
| OCR | 30 Waszych paragonów | co najmniej 80% przechodzi kontrolę sum |
| Obraz | dekodowanie klatek kluczowych z Reolinka, czas detekcji na klatkę | budżet rdzeni z rozdz. 9 |

**Na stałe w monitoringu (W6):** odsetek eskalacji na każdym stopniu, czas oczekiwania w kolejce modelu, obciążenie gniazda 2, tokeny na wywołanie Gemini, odsetek odpowiedzi lokalnych.

## 11. Kolejność wdrożenia i zmiany w DESIGN.md

| Etap (sekcja 5) | Co z tej analizy |
| :--- | :--- |
| 0 (moduł 1) | pomiary z rozdz. 10 |
| 1 (moduły 4–6) | percepcja: klatki kluczowe, bramki ruchu i jakości twarzy; bayesowska fuzja tożsamości ([modele.md](modele.md)) |
| 2 (moduły 7–9) | rozpoznanie poleceń bez modelu, odpowiedzi lokalne z szablonów, Smart Turn, pamięć podręczna mowy; kolejność promptu Gemini, pakiety narzędzi, dane pobrane z góry; decyzja o wariancie GPU |
| 3 (moduły 10–11) | bramki przed rozpoznawaniem mowy, adnotacje L1, L2 jako stan z przyrostami, kolejka priorytetów, usługa wyszukiwania, `known_to` z HPS-u |
| 4 (moduły 12–14) | Wingman z szablonami i modelem użyteczności, wiadomości, paragony (najpierw OCR i parser), aliasy produktów, porządkowanie pamięci kodem; opcjonalnie lokalna Wikipedia |
| 5–6 (moduły 17–18) | klasyfikator pozy, zdarzenia z reguł i HMM, opisy z szablonów |

**Zmiany w DESIGN.md (po akceptacji):**
- **nowy pkt 3.3.L** „Modele, klasyfikatory i kaskada przetwarzania” — razem z [modele.md](modele.md);
- **pkt 1.8:** zasada kaskady; `context:snapshot` składany kodem; L2 aktualizowana przy zdarzeniach;
- **pkt 1.9:** wymagania wydajności, np. odsetek wywołań głosowych bez Gemini, średnie obciążenie gniazda 2 w godzinach aktywności najwyżej 60%, odsetek paragonów bez modelu z obrazem;
- **pkt 3.2:** krok 2 — bramki przed rozpoznawaniem mowy, Smart Turn, adnotacje, L2 jako stan; krok 4 — rozpoznanie polecenia bez modelu i odpowiedzi lokalne; krok 5 — kolejność promptu, pakiety narzędzi, dane pobrane z góry;
- **pkt 3.3.A:** wariant GPU po pomiarach; percepcja z klatek kluczowych;
- **pkt 3.3.B:** usługa wyszukiwania, konfiguracja `polish` w PostgreSQL 19, model osadzeń, duplikaty faktów;
- **pkt 3.3.J:** najpierw OCR i parser, model z obrazem zapasowo; aliasy produktów;
- **pkt 4.1–4.2:** adnotacje w `memory:l1:stream` (RAM), `l2:state:<strefa>`, tabele `product_aliases`, `models` i `model_decisions` (z [modele.md](modele.md)), metryki kaskady;
- **sekcja 5:** pomiary w module 1, przypisanie mechanizmów do modułów.

## 12. Pytania

1. Czy wpisać kaskadę do DESIGN.md (razem z [modele.md](modele.md) jako nowy pkt 3.3.L)?
2. ~~GPU~~ — wariant B przyjęty (DESIGN.md v2.28).
3. Odpowiedzi lokalne z szablonów — które kategorie? Propozycja: czas i data, pogoda z HA, minutniki, lista zakupów, kto jest w domu, kalendarz na dziś i jutro, rachunki i wydatki, auta. Wszystko inne przez Gemini.
4. Lokalna polska Wikipedia do fact-checku — w etapie 4, później czy wcale?
5. Uczenie klasyfikatorów na prawdziwych rozmowach: tylko przyrostowo, bez zapisu tekstu, czy także przykłady zapisywane za zgodą (7 dni)?
