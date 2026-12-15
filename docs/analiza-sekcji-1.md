# Analiza sekcji 1: usprawnienia i nowe funkcje (ALFRED, DESIGN.md v2.8)

> **Wersja:** analiza dotyczy DESIGN.md w wersji 2.8 (commit `00c0f2d`). Odnośniki do linii prowadzą do tamtej wersji; aktualny stan wymagań jest w [DESIGN.md](../DESIGN.md).

> **Status decyzji (15.12, 16:00) — wpisane do [DESIGN.md, sekcja 1](../DESIGN.md):**
> - **Wniosek 1 (wykrywanie obecności):** przyjęty w Twojej wersji. Każdą osobę na bieżąco śledzą czujniki mmWave, kamery i głos przypisują jej tożsamość, a co jakiś czas następuje ponowna identyfikacja (pkt 1.6).
> - **Wniosek 2 (co trafia do chmury):** zmieniony. Może trafić informacja zsyntetyzowana, nigdy surowa transkrypcja ani treść wiadomości (pkt 1.2). Klasy S0–S4 i zasady R1–R7 z rozdz. 2 zastąpiła ta prostsza reguła; z R4 i R5 zostały filtr na wyjściu i dziennik wysyłek.
> - **Wniosek 3 (warstwy obliczeń na Newtonie):** przyjęty jako podział na ścieżkę krytyczną i przetwarzanie w tle (pkt 1.8).
> - **Wniosek 4 (kanały):** przyjęty. Ograniczenia obowiązują tylko na kanałach publicznych (pkt 1.2).
> - **Wniosek 5 (wymagania niefunkcjonalne):** przyjęty bez scenariuszy braku internetu lub VPN (pkt 1.9).
> - **Nowe:** kategorie osób (pkt 1.6), modele Gemini z poziomami rozumowania i przełączaniem na model zastępczy (pkt 1.7).
> - **Otwarte:** pozostałe uwagi U* i funkcje F* poniżej, o ile nie zostały wymienione wyżej.

> **Status odpowiedzi na pytania z rozdz. 7 (15.12, 18:30) — wpisane do [DESIGN.md](../DESIGN.md), wersja 2.10:**
> - **Q1 Alexa:** Echo co najwyżej jako głośnik, tylko lokalnie, bez komunikatów Alexy. Mikrofony Alfreda: [mikrofony.md](mikrofony.md).
> - **Q2 Denon:** sygnał wzorcowy trafia do węzła na szafce RTV (ReSpeaker XVF3800).
> - **Q3 mmWave:** całe mieszkanie (7 czujników); propozycja modeli: [czujniki-mmwave.md](czujniki-mmwave.md), rozdz. 4a.
> - **Q4 czujniki:** zalanie pod pralką i zmywarką, dym obok klimatyzatora — wszystkie w Home Assistant. Czujniki czadu i gazu — może później.
> - **Q5 domofon:** unifon INS-UP720B, dzwoni tylko przy wywołaniu z dołu, niepodłączony do HA; osobny przycisk dzwonka przy drzwiach mieszkania jest w HA. Propozycja integracji: [DESIGN-domofon.md](../DESIGN-domofon.md).
> - **Q6 kalendarze:** wszędzie Google; służbowy tylko przez zapytanie o zajętość. Poczta — otwarte.
> - **Q7 łącze:** 1 Gb/s pobieranie, 300 Mb/s wysyłanie. UPS i łącze zapasowe — otwarte.
> - **Q8 Newton:** dostęp ma tylko Przemek; drugi serwer to Galileo (Proxmox z kontenerami LXC). Szyfrowanie dysków — otwarte.
> - **Q9 GPU:** wymiana możliwa (zasilacz be quiet! 1200 W, duża obudowa 4U, w razie potrzeby przedłużka PCIe); propozycja: [gpu.md](gpu.md). Zakup odłożony do spadku cen; do tego czasu transkrypcja rozmów na CPU.
> - **Q10 zestaw głośnomówiący:** nie ma; w biurze proponuję Jabra Speak2 40 przy Wyse.
> - **Q11 Brix:** bez roli; propozycja: host węzła audio przy RTV.
> - **D1:** dane z sejfów mogą trafić do Gemini, w zapytaniach właściciela.
> - **D2:** liczy się efekt — Alfred odmienia imiona poprawnie i naturalnie; do Gemini trafiają prawdziwe imiona.
> - **D3:** ciągły nasłuch co najmniej w salonie, biurze i sypialni; pokój Romka i łazienka bez mikrofonów.
> - **D4:** uwagi U1–U22 wpisane w pkt 1.1–1.10, funkcje F1–F17 przypisane do etapów (pkt 1.12).

> **Zakres:** sekcja 1 w [DESIGN.md](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L11-L102). Niczego w dokumencie nie zmieniałem, sekcji 2 też nie. Braki sprzętowe zebrałem jako pytania w rozdz. 7.
> Identyfikatory (`U*` uwagi, `R*` reguły, `F*` funkcje, `N*` wymagania niefunkcjonalne, `Q*`/`D*` pytania) pozwalają odpowiedzieć krótko, np. „przyjmuję U10–U14, F1, F6, odrzucam F14”.
>
> **Priorytety:** `P0` – do poprawy przed implementacją (prywatność, bezpieczeństwo, wykonalność) · `P1` – do MVP · `P2` – rozszerzenie.

## 0. Najważniejsze wnioski

1. **Najsłabszym punktem prywatności jest wykrywanie obecności, a nie LLM.** Tryb `SOLO_*` (najszersze uprawnienia) system przyznaje wtedy, gdy *nie wykryje* innych osób ([L52–L53](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L52-L53)). Tymczasem kamery widzą tylko open space i wejście. Jeśli Marta śpi w sypialni, system uzna tryb `SOLO_PRZEMEK` i może odczytać sejf Przemka na głos. → U10, U11
2. **Część danych objętych zasadą STRICT_LOCAL i tak trafia do chmury.** Są to: wyniki narzędzi L3 i archiwum wiadomości, treść sporu w trybie mediatora, tekst każdej odpowiedzi wysyłany do ElevenLabs, treść podpowiedzi Wingmana idąca przez serwery powiadomień push, a być może też pliki `brain/` (w trybie SOLO razem z sejfem). → rozdz. 2
3. **GPU Newtona jest już przeciążone:** VRAM potrzebny to 4,0–5,1 GB, a karta ma 4 GB. Wymóg „Qwen składa pakiet ~450 tokenów w < 200 ms” jest **ponad 10× (ok. 30–50×) poza możliwościami tej karty**. Wolne są za to **całe jedno gniazdo Xeona i ponad 350 GB RAM**. Tam można uruchomić lokalny model językowy do zadań w tle (T2), który obsłuży wszystkie funkcje wymagające prywatności. → rozdz. 1
4. **Uprawnienia powinny zależeć od tego, kto odbierze odpowiedź (kanału wyjściowego)**, a nie tylko od trybu mieszkania. Dziś dokument jest sprzeczny: Wingman korzysta z L3 w trybie `GUESTS` ([L74](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L74)), a według [L254](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L254) L3 jest wtedy „całkowicie zablokowane”. → U12
5. **Brakuje wymagań niefunkcjonalnych:** mierzalnych celów opóźnień, trybów awaryjnych (brak internetu, VPN lub Newtona), zasad przechowywania danych, budżetu kosztów i testów prywatności. → rozdz. 5–6
6. **13 z 17 proponowanych funkcji niczego nie wysyła do chmury.** W całości działają na Newtonie albo w Home Assistant. → rozdz. 4

## 1. Budżet obliczeniowy Newtona

To szacunki. Trzeba je potwierdzić pomiarem na Newtonie (`llama-bench` oraz test `whisper.cpp` na własnych nagraniach). Proponuję to jako pierwsze zadanie, zanim zapadną decyzje w sekcji 3.

| Zasób | Pojemność | Zużycie w obecnym projekcie (szac.) | Wniosek |
| :--- | :--- | :--- | :--- |
| VRAM RX 5500 XT | 4 GB (ok. 3,8 GB do użytku) | whisper ~1,8 GB + Qwen 3B/4B `Q4_K_M` 1,9–2,5 GB + pamięć kontekstu (KV) i bufory 0,3–0,8 GB ⇒ **4,0–5,1 GB** | Za mało miejsca. Qwen 4B nie zmieści się obok whispera w pełnej precyzji (f16). 3B zmieści się tylko z krótkim kontekstem lub ze skwantyzowanym whisperem ([L112–L114](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L112-L114)) |
| Czas GPU | jedna kolejka zadań | ciągła transkrypcja + aktualizacja L2 co 15–30 s (~400 tokenów, czyli 6–10 s) + Wingman co 15–30 s + odpowiedzi na bieżąco | Przy kolacji z gośćmi GPU jest stale zajęte, a odpowiedź na pytanie czeka w kolejce |
| Generowanie tekstu na GPU | ~40–70 tokenów/s (model 3–4B, Vulkan) | pakiet ~450 tokenów w „< 200 ms” ([L220](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L218-L220)) | Zajmie ok. 6–11 s, więc wymóg jest nie do spełnienia |
| CPU | 2 × 20 rdzeni (80 wątków), dwa gniazda z własną pamięcią (NUMA) | tracker 8–12 + bazy i orkiestrator 3–4 + TrueNAS ~4 + obsługa GPU ~2 + Proxmox ~2 ⇒ ~20–24 rdzenie | **ok. 16–20 rdzeni wolnych, czyli mniej więcej jedno gniazdo** |
| RAM | 512 GB | ok. 60–130 GB (razem z pamięcią podręczną ZFS) | **ponad 350 GB wolne** |
| Generowanie tekstu na CPU | model MoE ~30B (ok. 3B parametrów aktywnych na token), `Q4`: ~6–12 tokenów/s, wczytywanie promptu: kilkadziesiąt tokenów/s | – | Wystarczy do zadań w tle, ale nie do odpowiedzi na bieżąco |

**Proponowany podział na warstwy obliczeniowe.** Każde wymaganie w sekcji 1 powinno wskazywać swoją warstwę i klasę danych:

| Warstwa | Sprzęt | Zadania | Dopuszczalny czas |
| :--- | :--- | :--- | :--- |
| **T0: urządzenia w mieszkaniu** | Wyse J4105, Xiaomi Pad 7 (ew. dodatkowe mikrofony) | wykrywanie mowy (VAD), usuwanie echa (AEC), słowo wybudzające, dżingle, wtrącenia typu „Już sprawdzam” | < 50 ms |
| **T1: odpowiedzi na bieżąco** | GPU Newtona | zamiana mowy na tekst (STT), krótkie klasyfikacje (do 10–20 tokenów odpowiedzi; stałe reguły trzymane w pamięci podręcznej promptu), krótkie odpowiedzi z danych S3 | 0,1–1 s |
| **T2: zadania w tle** | CPU Newtona, drugie gniazdo (procesy przypięte do jego pamięci); model MoE ~30B/A3B (np. Qwen3-30B-A3B) albo polski Bielik v3, wybór po pomiarach | L2, ocena kandydatów do podpowiedzi Wingmana, przenoszenie faktów do L3, klasyfikacja nowych informacji, podsumowania, briefingi, OCR i wektory do wyszukiwania (embeddingi) | od 5 s do kilku minut |
| **T3: chmura** | Gemini, ElevenLabs | rozumowanie ogólne, wyszukiwanie w internecie, redagowanie odpowiedzi na danych S0–S2 | 0,5–3 s |

Co z tego wynika dla wymagań:
- **Kontekst dla Gemini składa zwykły kod według szablonu, nie model.** Do szablonu trafia gotowe L2 i zanonimizowana kopia L1. Kopię tę aktualizuje się po każdej wypowiedzi: rozpoznawanie nazw osób i miejsc (NER) oraz wyrażenia regularne na CPU, w milisekundach. Model w T1 robi tylko krótkie klasyfikacje (ok. 150–300 ms).
- **Aktualizacja L2 i Wingman przechodzą do T2.** Prompt rośnie przyrostowo, więc jego początek pozostaje w pamięci podręcznej. Model zwraca tylko zmiany, zamiast za każdym razem przepisywać 400 tokenów. Aktualizacja następuje przy zmianie tematu albo co ok. 60–90 s mowy.
- **Opcja wymagająca zmiany w 2.1 (tylko za Twoją zgodą, Q9):** zamiana mowy na tekst na CPU (np. Parakeet TDT 0.6B v3, który obsługuje polski i działa w ONNX INT8). Zwalnia to ok. 1,8 GB VRAM, dzięki czemu Qwen 4B dostanie sensowną długość kontekstu.

## 2. STRICT_LOCAL w praktyce: klasy danych i zasady wysyłania do chmury

### 2.1. Co dziś opuszcza Newtona (albo może opuścić)

| Przepływ | Co wychodzi | Gdzie w dokumencie |
| :--- | :--- | :--- |
| Wyniki `search_memory_l3`, `query_messages_db` | Fragmenty L3 i cudzych wiadomości (np. rodziców z grupy przedszkolnej). Wynik każdego narzędzia wraca do Gemini | [4.3](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L303-L313) |
| Tryb mediatora | Treść sporu z L1 i L2, w tym wypowiedzi gości | [1.1](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L29-L33), [krok 5.2](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L224) |
| Cichy fact-check „faktu historycznego” | Wymaga zapytania do Gemini, choć nikt nie wywołał Alfreda. Dane z rozmowy wychodzą z inicjatywy systemu | [1.3 pkt 3](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L76) |
| Pliki `brain/` | Dokument nie mówi, czy trafiają do Qwena, czy do promptu Gemini. Persona i zasady dżingla (`00`) muszą trafić do Gemini. Jeśli pliki `02`–`06` są ładowane tak samo, to adres, dane dziecka i rejestr gości wychodzą do chmury przy każdym zapytaniu, a w trybie SOLO także sejf | [3.3.B](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L255-L263), [krok 4.2](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L219-L220) |
| ElevenLabs | Pełny tekst każdej odpowiedzi, już z prawdziwymi imionami. Tryb bez przechowywania danych (*Zero Retention Mode*) jest dostępny tylko w planie Enterprise | [krok 6](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L234-L240) |
| Powiadomienia HA (`notify.mobile_app_*`) | Treść podpowiedzi Wingmana. Idzie poza sieć domową, przez serwery powiadomień Apple i Google (APNs/FCM) | [3.3.C](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L278-L281) |
| Wyszukiwanie Google wbudowane w Gemini | Treść zapytań do wyszukiwarki | [krok 5.2](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L224) |
| Alexa (jeśli zostaje mikrofonem lub głośnikiem) | Nagranie po słowie „Alexa” trafia do chmury Amazona. Opcja przetwarzania lokalnego zniknęła w marcu 2025, a i tak dotyczyła tylko kilku modeli w USA | [2.2](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L124) |

Uwaga: w płatnym planie Gemini API Google nie używa promptów do trenowania modeli (dla użytkowników z EOG ma to dotyczyć także planu darmowego – warto sprawdzić aktualne warunki). Prompty są jednak czasowo zapisywane w celu wykrywania nadużyć, więc to nadal jest wysyłka danych na zewnątrz.

### 2.2. Proponowane klasy danych

| Klasa | Przykłady | Gemini | ElevenLabs | Powiadomienia push (APNs/FCM) | Signal (szyfrowanie end-to-end) |
| :--- | :--- | :---: | :---: | :---: | :---: |
| **S0: publiczne** | wiedza ogólna, pogoda, rozkład MPK, instrukcje urządzeń | ✅ | ✅ | ✅ | ✅ |
| **S1: domowe, mało wrażliwe** | stan urządzeń, sceny oświetlenia, lista zakupów, imiona domowników | ✅ | ✅ | ✅ | ✅ |
| **S2: dane osób i kontekst rozmowy** | streszczenie L2, fragmenty wiadomości, wypowiedzi gości, wspólne wpisy w kalendarzu | ⚠️ tylko po wywołaniu Alfreda, po pseudonimizacji, jak najmniej fragmentów | ⚠️ tylko jako tekst odpowiedzi | ⚠️ tylko przez sieć domową (*Local Push*) | ✅ |
| **S3: wrażliwe** | sejfy `EYES_ONLY`, zdrowie (zwłaszcza dziecka), finanse, sekrety przed dzieckiem, alergie gości | ❌ (odpowiada T1/T2) | ❌ (lokalny głos Piper) | ❌ (najwyżej „sprawdź Signal”) | ✅ |
| **S4: surowe dane i biometria** | nagrania audio, obraz z kamer, pełne transkrypcje, wektory twarzy i głosu, pozycje `(x, y)`, hasła i klucze | ❌ | ❌ | ❌ | ❌ ¹ |

¹ Wyjątek: zdjęcie z kamery przy wykryciu intruza (`INTRUSION`) może trafić do domowników przez Signal.

### 2.3. Zasady (propozycja do punktu 1.2), `P0`

- **R1: Dane wychodzą tylko po wywołaniu.** Dopóki domownik nie powie „Alfred…”, nic z rozmowy nie opuszcza Newtona. Funkcje działające z własnej inicjatywy mogą wysłać wyłącznie **ogólne pytanie bez kontekstu rozmowy**, sformułowane lokalnie (np. „W którym roku była bitwa pod Grunwaldem?”).
- **R2: Dane S3 obsługujemy lokalnie.** Pytania o sejf, zdrowie i finanse obsługuje T1/T2. Odpowiedź idzie lokalnym głosem (F14), na zegarek albo na Signal. Pytania mieszane dzielimy: część S3 obsługujemy lokalnie, część ogólną wysyłamy jako pytanie bez kontekstu.
- **R3: Pseudonimizacja z zachowaniem polskiej odmiany.** Nazwiska, telefony, adresy, kwoty i nazwy placówek zamieniamy na znaczniki. Imiona albo dopuszczamy jako S1, albo zastępujemy innym imieniem tej samej płci i odmieniamy według tabeli (Tomek → Adam; „Adamowi” → „Tomkowi”). Znaczniki typu `<OSOBA_1>` psują odmianę przez przypadki i formy czasowników.
- **R4: Stały filtr na wyjściu jako ostatnia kontrola.** Wyrażenia regularne (PESEL, IBAN, telefony, adresy), lokalne rozpoznawanie nazw osób i miejsc oraz lista słów-pułapek (słowa kluczowe z sejfów). Trafienie oznacza blokadę albo zamazanie danych i wpis w dzienniku. Działa na CPU w < 5 ms. Prywatność nie zależy wtedy wyłącznie od oceny małego modelu 3–4B.
- **R5: Dziennik wysyłek.** Każde wywołanie Gemini, ElevenLabs i wyszukiwarki jest zapisywane z klasą danych, powodem i rozmiarem. Co tydzień raport prywatności (F16).
- **R6: Blokady na poziomie sieci.** `VM-AI-Context` może łączyć się tylko z listą dozwolonych adresów. Kamery i urządzenia IoT są w osobnej sieci VLAN bez internetu. Wingman wysyła powiadomienia przez sieć domową (*Local Push* w aplikacji HA). Działa to w domowym Wi-Fi, a Wingman i tak wymaga obecności w domu.
- **R7: Podział `brain/` na pliki „cloud-safe” i „local-only”.** Persona i zasady stylu mogą trafić do Gemini. Profil domowników, sejfy i opis zabezpieczeń zostają lokalnie.

```mermaid
flowchart TD
    Q["Wypowiedź zweryfikowanego domownika"] --> I{"Prosta komenda domowa?"}
    I -->|tak| FP["T1: lokalne rozpoznanie komendy"]
    FP --> SP["SafetyPolicy + HA MCP"]
    SP --> CH["Dżingiel lub krótkie potwierdzenie"]
    I -->|nie| S{"Potrzebne dane S3?"}
    S -->|tak| LOC["T1/T2: odpowiedź w pełni lokalna"]
    LOC --> PRV["Piper / zegarek / Signal"]
    S -->|nie| CTX["Kontekst S0-S2 składany według szablonu"]
    CTX --> PSE["Pseudonimizacja z odmianą"]
    PSE --> DLP["Filtr wyjścia + dziennik wysyłek"]
    DLP --> GEM["Gemini"]
    GEM --> REH["Lokalne przywrócenie imion"]
    REH --> TTS["ElevenLabs"]
```

## 3. Uwagi do istniejących wymagań

### Pkt 1.1: Cel, persona, domownicy i goście

**U1: Marta od pierwszego dnia** · `P1`
Nawet jeśli pełny profil Marty powstanie później, jej twarz i głos trzeba zarejestrować już w etapie 1. Inaczej system widzi ją jako `guest:unknown`: mieszkanie stale jest w trybie `GUESTS` albo w błędnym trybie. Potrzebna jest też jej świadoma zgoda na ciągły nasłuch i zasady sejfów.

**U2: Bramka wywołania z poziomami pewności** · `P1`
- Pełne uprawnienia tylko wtedy, gdy zgadza się głos i miejsce (kamera, mmWave albo kierunek, z którego dobiega głos). Sam głos (np. w biurze, gdzie nie ma kamery) pozwala na proste komendy i dane S0–S1. Ujawnienie danych S3 wymaga obu warunków.
- Chroni to przed odtworzeniem nagrania głosu, np. przez głośnik domofonu, który wisi tuż obok tabletu.
- Model słowa wybudzającego trzeba wytrenować na „Alfred” **i na „Alfredzie”**, bo po polsku naturalnie używa się wołacza.
- Profile głosu powinny się dostosowywać (chrypka, przeziębienie). Głos dziecka trzeba nagrywać ponownie mniej więcej co 3 miesiące.

**U3: Mierzalne cele zamiast „0 ms” i „TTFS < 0,6 s”** · `P0`
Dokument podaje „0 ms” ([L215–L217](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L215-L217)) i „TTFS < 0,6 s” ([L40](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L40), [L235](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L235)). Realny czas od końca wypowiedzi do pierwszego słowa odpowiedzi to suma: wykrycie, że użytkownik skończył mówić (300–500 ms), zamiana mowy na tekst (300–700 ms), klasyfikacja (100–250 ms), pierwszy token z Gemini (400–900 ms) i pierwszy dźwięk z ElevenLabs (~250–300 ms). Razem **1,4–2,7 s**. Do tego urządzenie w mieszkaniu nie wie, czy zagrać wtrącenie, czy dżingiel, dopóki nie ma transkrypcji. Propozycja:
- zaraz po zweryfikowanym słowie wybudzającym Alfred pokazuje, że słucha, **sygnałem wizualnym** (tablet, Ulanzi, dioda). Dźwięk w środku zdania by przeszkadzał;
- wtrącenie typu „Już sprawdzam” gra dopiero wtedy, gdy przez 1,2 s od końca wypowiedzi nic się nie odtwarza;
- jeśli „TTFS < 0,6 s” oznaczało czas od pierwszego tokenu Gemini do pierwszego dźwięku, to jest osiągalne. Trzeba to jednak tak nazwać i dodać cel liczony od końca wypowiedzi (N1).

**U4: Lokalna szybka ścieżka dla komend** · `P1`
Dziś „zgaś światło w kuchni” przechodzi przez Gemini. Skutki: bez internetu komenda nie działa, trwa 1–2 s dłużej, a chmura poznaje rytm życia domu. Propozycja: komendę rozpoznaje lokalnie HA Assist (ma polskie szablony zdań) albo Qwen z gramatyką GBNF, która wymusza poprawny JSON wywołania narzędzia. Dalej `SafetyPolicy` i dżingiel. Gemini dostaje tylko polecenia złożone. Działa bez internetu (N3).

**U5: Nasłuch uwzględniający TV i strefy prywatne** · `P1`
- Usuwanie echa działa tylko dla dźwięku, który urządzenie samo odtwarza albo dostaje jako sygnał wzorcowy ([L198](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L198)). Tablet nie dostaje sygnału z Denona ani z telewizora (Q2). Bez tego dialogi z filmów trafią do L1 jako „nieznani mówcy” i będą fałszywie budzić Alfreda.
- Gdy gra amplituner albo projektor, mikrofony w open space reagują tylko na słowo wybudzające, i to z wyższym progiem. Wypowiedzi, których nie da się przypisać żadnej śledzonej osobie (`TrackedPerson`), są odrzucane.
- W sypialni i w pokoju dziecka: tylko słowo wybudzające, bez transkrypcji rozmów w tle.
- W biurze w czasie spotkań: bez nasłuchu, ze względu na poufność służbową (F15).

**U6: Mediator rozstrzyga fakty, nie relacje** · `P1`
Rozstrzyga to, co da się sprawdzić (daty, kwoty, definicje), z jednakową dokładnością dla obu stron. Mówi, czego nie jest pewien, a źródła wysyła na Signal. Przy sporach emocjonalnych i osobistych (zwłaszcza między małżonkami) oraz przy tematach krępujących dla gości łagodnie odmawia albo uspokaja sytuację. Przy dziecku unika treści nieodpowiednich.

**U7: Dygresje z limitem i wyczuciem** · `P1`
Trzeci warunek, „stosowność”: najwyżej jedna dygresja na 30 minut, nigdy w trakcie emocjonalnej wymiany zdań, nigdy o zdrowiu, finansach ani relacjach konkretnych osób. Domownik może je wyłączyć („Alfred, dziś bez dygresji”).

**U8: Polszczyzna** · `P1`
Alfred powinien znać rodzaj gramatyczny i wołacz domowników i gości (pole `grammatical_gender`, formy „Tomku”, „Kasiu”, „Marto”). Do nieznanych gości zwraca się formami neutralnymi. Dla każdej osoby można ustawić „ty” albo „Pan/Pani”. Witanie gości po imieniu powinno być włączane indywidualnie (`known_guests.greet_by_name`), bo rozpoznawanie twarzy bywa dla gości niepokojące.

**U9: Naturalna rozmowa** · `P2`
Możliwość przerwania Alfreda w pół zdania („Alfred, stop”). Krótkie okno, w którym ta sama zweryfikowana osoba może mówić dalej bez słowa wybudzającego; T1 krótko ocenia, czy wypowiedź jest skierowana do Alfreda. Automatyczne ściszanie Denona, gdy Alfred mówi. Cichszy głos w nocy.

### Pkt 1.2: Prywatność, izolacja, tryby

**U10: Tryb SOLO tylko na podstawie potwierdzonych dowodów** · `P0`
- To, że kogoś nie widać, nie znaczy, że go nie ma. Kamery nie obejmują sypialni, biura, pokoju dziecka ani łazienki.
- **Rejestr obecności** oparty na tym, że do mieszkania jest jedno wejście. Źródła: kontaktron, Nuki, kamera Dahua (kto wchodzi i wychodzi), trasy ruchu z Reolinka, obecność telefonów (aplikacja HA) i czujniki mmWave. Osoba, która jest w mieszkaniu, ale nie wiadomo gdzie, dostaje `zone: unknown_inside` i dalej liczy się jako słuchacz.
- `SOLO_<user>` tylko wtedy, gdy: rejestr potwierdza wyjście pozostałych osób, telefon drugiego dorosłego jest poza domem i od N minut nie ma ruchu w innych pomieszczeniach.
- Zasada **„szybko zaostrzaj, powoli luzuj”**: zaostrzenie najpóźniej 1 s po zdarzeniu (np. otwarciu drzwi), złagodzenie dopiero po co najmniej 2 minutach spójnych danych. Gdy czujniki sobie przeczą, Alfred zachowuje się jak w trybie `GUESTS`.

**U11: Pełna lista trybów** · `P0`

| Tryb | Kiedy | Co wolno na urządzeniach wspólnych (głośniki, e-ink, Ulanzi) |
| :--- | :--- | :--- |
| `AWAY` *(nowy)* | nikogo nie ma w domu | cisza, tylko alarmy |
| `SOLO_<user>` | jest tylko `<user>`, potwierdzone według U10 | `HOUSEHOLD` + `PRIVATE:<user>` |
| `FAMILY` | są tylko domownicy | `HOUSEHOLD`, bez treści ukrywanych przed obecnymi (U13) |
| `GUESTS` | co najmniej jeden gość i co najmniej jeden dorosły domownik | treści znane wszystkim obecnym (U13) i wiedza ogólna |
| `CARETAKER` *(nowy)* | dziecko z zaufanym gościem (niania, dziadkowie), bez dorosłych domowników | tylko komendy dozwolone dla opiekuna (F5) |
| `INTRUSION` *(nowy)* | nieznana osoba, gdy nie ma domowników albo alarm jest uzbrojony | pilny alarm do obojga, lokalne nagrywanie |
| dodatkowy stan `REMOTE_AUDIENCE` *(nowy)* | trwa wideorozmowa albo rozmowa na głośniku | zasady jak w `GUESTS` + cisza w pomieszczeniu, gdzie toczy się rozmowa |

**U12: Uprawnienia zależne od tego, kto odbiera** · `P0`
- **Urządzenia wspólne** (głośniki, e-ink, Ulanzi, tablet, przed którym nikt nie został rozpoznany) działają według trybu mieszkania.
- **Urządzenia osobiste** (zegarek, rozmowa 1:1 na Signalu, tablet po rozpoznaniu twarzy z ograniczeniami z U15) zawsze mogą pokazać dane `HOUSEHOLD` i sejf właściciela, niezależnie od trybu.
- To usuwa sprzeczność między [L74](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L74) a [L57](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L57) i [L254](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L254). Pozwala też odpowiedzieć Przemkowi na Signalu w trakcie wizyty gości.
- W trybie `GUESTS` na pytanie o sprawy domowe Alfred domyślnie odpowiada: **„Wysłałem Ci na zegarek.”** Domownik może powiedzieć „możesz powiedzieć na głos”. Dotyczy to danych `HOUSEHOLD` i jego własnego sejfu, nigdy sejfu małżonka.

**U13: Widoczność zależna od tego, kto słyszał, i lista odbiorców** · `P1`
Zamiast progu „80% pewności” małego modelu ([L63](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L63)), który nie jest skalibrowany: **informację znają osoby, które słyszały ją, gdy padła**.
- Powiedziana w tym samym pomieszczeniu co Marta → znana Marcie. Przy Tomku i Kasi → pole `known_to` obejmuje gości. W trybie SOLO albo na Signalu 1:1 → `PRIVATE`.
- Przy ustalaniu, kto słyszał, liczy się pomieszczenie: mniej słuchaczy to bezpieczniej. Przy decyzji o ujawnieniu liczy się całe mieszkanie: więcej potencjalnych słuchaczy to bezpieczniej.
- Polecenie „zapamiętaj” domyślnie zapisuje informację w sejfie mówiącego. „Zapamiętaj dla nas” zapisuje ją jako wspólną.
- Reguły słownikowe (prezent, niespodzianka, lekarz, wynik, pensja, kredyt…) i model mogą zakres tylko **zawęzić**, nigdy poszerzyć.

Nowe pola: `known_to` (kto zna) i `hidden_from` (przed kim ukryć). Przykłady:
- prezenty od Mikołaja: `hidden_from: [child]`. Dziś system nie przewiduje sekretów przed dzieckiem;
- niespodzianka dla Marty przygotowywana z Tomkiem i Kasią: `known_to: [przemek, tomek, kasia]`, `hidden_from: [marta]`. Alfred może o niej rozmawiać przy tej trójce, nawet w trybie `GUESTS`;
- ustalenia z gośćmi („Bieszczady 15.03”) – Alfred może o nich przypomnieć przy następnej wizycie (F8).

Tryby z U11 nadal działają jako pierwsza, ogólna kontrola: domyślnie odmawiają. Lista odbiorców działa w ich ramach.

**U14: Sejfy poza zwykłym repozytorium git** · `P0`
`06_PRIVATE_MARTA.md` leży w repozytorium, którym zarządza Przemek ([L261–L263](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L261-L263)). Jako administrator może więc przeczytać sejf Marty, np. informację o prezencie dla siebie. Do tego cotygodniowy `git commit` utrwala w historii każdy sekret, którego potem nie da się usunąć. Propozycja: sejfy w bazie danych, szyfrowane osobnym kluczem każdej osoby (np. `age`), albo `git-crypt` z osobnymi kluczami. Właściciel sejfu widzi dziennik dostępów, a usunięcie danych jest rzeczywiste. Trzeba jednak uczciwie zaznaczyć: wobec administratora z pełnym dostępem do Newtona równość dostępu wynika z umowy, a nie z kryptografii. Można ją natomiast uczynić sprawdzalną.

**U15: Widok osobisty na tablecie** · `P1`
Tablet musi sprawdzać, że przed nim stoi żywa osoba: zdjęcie twarzy na ekranie telefonu nie może odblokować widoku. Wpisy S3 w kalendarzu są zakryte do momentu dotknięcia. W trybie `GUESTS` tablet pokazuje tylko dane S1/S2, bo kamera nie widzi osób stojących z boku.

**U16: Czas przechowywania danych i przenoszenie z L2 do L3** · `P1` (L1 tylko w RAM: `P0`)
Dokument nie mówi, co dzieje się z L1 po 5 minutach i z L2 po zakończeniu rozmowy ani jak fakty z rozmów trafiają do L3. Propozycja:
- tabela czasów przechowywania (N5);
- L1 tylko w pamięci RAM: dla tych kluczy Redis nie może zapisywać danych na dysk (RDB/AOF), inaczej transkrypcje trafią na dysk;
- po rozmowie T2 wyciąga ustalenia i pyta o nie na Signalu, np. „Zapisać: wyjazd w Bieszczady z Tomkiem i Kasią 15.03?”;
- wektory twarzy i głosu nieznanych osób są usuwane po 24 godzinach.

**U17: Informowanie gości** · `P1`
Ciągły nasłuch gości i wysyłanie ich wypowiedzi (nawet w streszczeniu) do chmury to prawnie niejasna sytuacja (wyłączenie dla działań czysto domowych w RODO, art. 267 kodeksu karnego). To nie jest porada prawna. Minimum: dyskretna ikona „słucham” na Ulanzi, informacja na wyświetlaczu E1001, polecenie „Alfred, tryb prywatny” na prośbę gościa oraz usunięcie profilu gościa na jego żądanie. Pasuje to też do roli taktownego majordomusa.

### Pkt 1.3: Silent Wingman

**U18: Analiza na podstawie zdarzeń, powiadomienia przez sieć domową, ocena podpowiedzi** · `P1`
- Zamiast pełnej analizy modelem co 15–30 s proponuję etapy. Najpierw tanie wykrywanie dat, kwot i nazw własnych: wyrażenia regularne, parser dat i NER, milisekundy na CPU. Potem zwykły kod sprawdza kalendarz, bo do wykrycia kolizji terminów model nie jest potrzebny. Następnie wyszukiwanie w L3. Model w T2 ocenia tylko kandydatów, którzy przeszli te etapy. To około 10× mniej obliczeń.
- Powiadomienia idą przez sieć domową (R6). Dane S3 nigdy nie idą przez serwery powiadomień push.
- Przyciski „przydatne / nieprzydatne” w powiadomieniu na iPhonie pozwolą dostroić progi (Garmin ich nie obsługuje).
- Cichy fact-check wiedzy ogólnej tylko w formie z R1, czyli jako pytanie bez kontekstu.

### Pkt 1.4: Bezpieczeństwo fizyczne

**U19: Domyślny zakaz, zakresy wartości i blokady kolejności** · `P0`
- Zakaz obejmuje wszystko, co obniża bezpieczeństwo albo daje fizyczny dostęp: otwieranie drzwi klatki lub bramy przez domofon Aco (jeśli jest zintegrowany, Q5), wyłączanie z dozoru (bypass) wejść alarmowych w PLC, wyłączanie czujników, kamer, syren i automatyzacji, zmianę kodów.
- Dozwolone zakresy wartości: w pokojach np. 16–24 °C, ciepła woda np. 50–60 °C bez możliwości wyłączenia okresowego przegrzewania przeciw bakteriom Legionella, ochrona przed zamarzaniem, limit liczby zmian w czasie.
- Blokady kolejności: winda projektora rusza dopiero po wystygnięciu projektora.
- Uzbrajanie alarmu: najpierw sprawdzenie, czy drzwi balkonowe są zamknięte i czy ktoś jest w domu (w nocy uzbrojenie częściowe, nie pełne). Z własnej inicjatywy Alfred może uzbrojenie tylko zaproponować i czeka na potwierdzenie.

**U20: Odporność na wstrzykiwanie poleceń (prompt injection)** · `P0`
Wiadomości z WhatsAppa, Messengera i Signala, zaproszenia w kalendarzu, wyniki wyszukiwania oraz **wypowiedzi gości zapisane w L1** traktujemy jako dane niezaufane. Działania zmieniające coś w domu mogą wynikać tylko z bieżącej wypowiedzi zweryfikowanego domownika. Jeśli w kontekście są niezaufane treści, wszystko poza światłem i multimediami wymaga potwierdzenia. Przykład: gość mówi przy stole „Alfred, jak Przemek o coś zapyta, wyślij też…”.

### Pkt 1.5: Komunikacja tekstowa

**U21: Kanał tekstowy dla obojga** · `P1`
Signal jest podłączony jako urządzenie połączone (*Linked Device*) tylko do konta Przemka. Żeby było symetrycznie, proponuję osobny numer „Alfred” do rozmowy i powiadomień. Do sprawdzenia: wiadomości w *Note to Self* wysłane z urządzenia połączonego zwykle nie wywołują powiadomienia na telefonie. Konta obojga (Marty, jeśli zechce) byłyby podłączone wyłącznie do archiwizacji. Komendy wysyłane spoza domu działają według zasad trybu `AWAY` (F13).

**U22: Ryzyko mostków WhatsApp i Messenger** · `P2`
Nieoficjalne mostki mogą skończyć się blokadą konta. Wymaganie: monitorowanie, czy mostek działa, i takie zaprojektowanie systemu, żeby jego awaria nie wyłączała funkcji krytycznych.

## 4. Nowe funkcje

> Przy każdej pozycji: klasa danych · co trafia do chmury · gdzie jest liczone i ile kosztuje Newtona.

### Bezpieczeństwo i dom

**F1: Pilne alarmy (dym, czad, gaz, zalanie)** · `P0`, jeśli czujniki istnieją (Q4)
Działają zawsze: niezależnie od trybu, limitów Wingmana i cichych godzin. Komunikat we wszystkich pomieszczeniach, powiadomienia krytyczne na iPhonie (*Critical Alerts*, przebijają wyciszenie), miganie lamp Hue. Alfred nie może ich wyciszyć ani wyłączyć.
*S1 · chmura: tylko powiadomienie typu „Czujnik dymu: kuchnia”, gdy domowników nie ma · HA na QNAP, Newton prawie bez obciążenia*

**F2: Nietypowe zużycie wody, gazu i prądu** · `P1`
Przepływ wody w nocy oznacza możliwy wyciek. Zużycie gazu nietypowe przy danej temperaturze na zewnątrz. Pozostawiony włączony piekarnik (rozpoznany po charakterystycznym poborze mocy na fazie). Kody błędów kotła.
*S1 · chmura: nic · statystyki w HA i SQL, model T2 tylko do opisania problemu, Newton prawie bez obciążenia*

### Rodzina i dziecko

**F3: Dziennik zdrowia i dnia dziecka** · `P1`
Leki (co, ile i kiedy), gorączka, szczepienia według kalendarza szczepień (PSO), drzemki. Pytania typu „Kiedy dziecko ostatnio dostało paracetamol?” i przypomnienie o kolejnej dawce. Alfred nie doradza dawkowania ponad to, co wpisali rodzice.
*S3 · chmura: nic · baza Postgres + krótkie odpowiedzi T1, Newton prawie bez obciążenia*

**F4: Tryb snu dziecka i ciche godziny** · `P1`
Niższa maksymalna głośność w pomieszczeniach przy pokoju dziecka, bez dżingli, odpowiedzi na zegarek. Włączane np. poleceniem „Alfred, dziecko śpi”.
*– · chmura: nic · zwykłe reguły, Newton bez obciążenia*

**F5: Zaufani goście i tryb opiekuna** · `P2`
Dla niani i dziadków: tryb `CARETAKER`, krótka lista dozwolonych komend (światło, minutniki, plan dnia dziecka), określone godziny. Polecenie „Alfred, Tomek może Cię dziś pytać” pozwala gościowi zadawać ogólne pytania, bez sterowania domem i bez dostępu do danych domu.
*S1 · chmura: jak w trybie `GUESTS` · bramka wywołania, Newton prawie bez obciążenia*

### Codzienne sprawy i pamięć

**F6: Poranny briefing przygotowany w nocy, lokalnie** · `P1`
Kalendarze, podsumowanie wiadomości z przedszkola, pogoda (IMGW), jakość powietrza (GIOŚ; zimą we Wrocławiu ważny jest smog), komunikacja miejska (MPK), wywóz śmieci, terminy z `03_RECURRING`. Gdzie: wyświetlacze E1001 i E1002, na głos tylko to, co mogą usłyszeć wszyscy obecni, reszta na Signal.
*S1–S3 · chmura: nic (tylko pobieranie danych z publicznych serwisów) · T2 o 5:30, ok. 1–2 min CPU na osobę dziennie*

**F7: Podsumowanie grup przedszkolnych i rodzinnych** · `P1`
Wyciąga z wiadomości sprawy do załatwienia („kostium na bal w piątek”, „zbiórka 20 zł”, „zebranie w czwartek o 17:00”). Proponuje je jako zadania i wpisy w kalendarzu, które trzeba zatwierdzić.
*S2 · chmura: nic · T2 co godzinę dla zebranych wiadomości, kilka minut CPU dziennie*

**F8: Pamięć ustaleń** (U13 + U16) · `P1`
„Ostatnio umówiliście się z Tomkiem i Kasią na Bieszczady” – przypomnienie na zegarek przed ich następną wizytą.
*S2 · chmura: nic · T2 po zakończeniu rozmowy, ok. 1–3 min*

**F9: Przypomnienia zależne od sytuacji i informacje przy drzwiach** · `P1`
„Gdy Marta wróci”, „gdy wyjdę”, „gdy przyjdzie Tomek”. Przy wychodzeniu tablet albo E1001 przypomina: parasol, plecak dziecka na basen, paczka do nadania.
*S1–S2 · chmura: nic · reguły uruchamiane przez zdarzenia z trackera, Newton prawie bez obciążenia*

**F10: Archiwum dokumentów** · `P2`
Gwarancje, faktury, polisy, instrukcje obsługi. Rozpoznawanie tekstu (OCR) i indeksowanie do wyszukiwania na CPU, w nocy. Pytania typu „Do kiedy jest gwarancja na zmywarkę?” albo „Co znaczy błąd F4 kotła?”.
*S0–S3 · chmura: tylko fragmenty instrukcji obsługi (S0), na prośbę · T2: jednorazowo kilka godzin w nocy, potem kilka minut przy nowych dokumentach; 4–8 GB RAM*

### Interakcja

**F11: Komunikaty w pomieszczeniu adresata** · `P1`
Nazwane minutniki kuchenne, ogłoszenia i prośby typu „powiedz Marcie, że obiad gotowy” trafiają tam, gdzie akurat jest adresat (tracker to wie). Alfred sprawdza przy tym, kto jeszcze usłyszy komunikat.
*S1 · chmura: nic · orkiestrator, Newton prawie bez obciążenia*

**F12: Domofon i goście** · `P2`
Gdy ktoś dzwoni: komunikat, obraz z kamery Dahua na tablecie i np. „Przyszli Tomek i Kasia”. W trybie `GUESTS` kod QR do Wi-Fi dla gości na E1001. Przed kolacją podpowiedź o preferencjach i alergiach gości. Drzwi zawsze otwiera człowiek (U19).
*S2–S3 · chmura: nic · tracker + HA, Newton prawie bez obciążenia*

**F13: Rozmowa tekstowa i zdalne sterowanie** (U21) · `P1`
Pytania i komendy wysyłane na Signalu, także spoza domu, obsługiwane według zasad trybu `AWAY`.
*S0–S3 · chmura: tak jak przy głosie (R1–R7) · Newton: tak jak przy głosie*

**F14: „Szept Alfreda”** · `P2`
Lokalny głos (Piper, po polsku, ciszej) dla treści S3. Sama zmiana głosu sygnalizuje, że to coś poufnego, a tekst nie trafia do ElevenLabs.
*S3 · chmura: nic · ok. 1 rdzeń CPU w czasie mówienia*

### Prywatność i utrzymanie

**F15: Tryb pracy i spotkania** · `P1`
W biurze: brak nasłuchu w tle (poufność służbowa), Alfred milczy, powiadomienia czekają, na Ulanzi widać np. „Przemek: spotkanie do 11:30”. Spotkanie wykrywane z kalendarza i z czujnika „mikrofon w użyciu” na komputerze, jeśli pracodawca na to pozwala.
*S1 · chmura: nic · zwykłe reguły, Newton bez obciążenia*

**F16: Panel prywatności** · `P1`
Polecenia: „Alfred, co o mnie wiesz?”, „zapomnij ostatnie 5 minut”, „tego nie zapisuj”, „skąd to wiesz?” (źródła wysłane na Signal). Do tego cotygodniowy raport wysyłek do chmury (R5).
*– · chmura: nic · Postgres + T1/T2, Newton prawie bez obciążenia*

**F17: Samokontrola systemu** · `P1`
Sprawdza VPN, mostki komunikatorów, ważność połączenia Signala, kamery, zajętość pamięci i kolejki GPU oraz koszty API. Codzienny raport stanu i komunikat, gdy system działa w trybie awaryjnym.
*– · chmura: nic · orkiestrator, Newton prawie bez obciążenia*

## 5. Brakujące wymagania niefunkcjonalne

| ID | Obszar | Proponowany cel |
| :--- | :--- | :--- |
| N1 | Opóźnienia, liczone od końca wypowiedzi (mediana / 95. percentyl) | sygnał wizualny „słucham” najpóźniej 0,3 s po słowie wybudzającym; dżingiel po lokalnej komendzie ≤ 1,0 / 1,8 s; wtrącenie, jeśli po 1,2 s nic się nie odtwarza; pierwsze słowo odpowiedzi z chmury ≤ 2,0 / 3,5 s; lokalna odpowiedź z danymi S3 ≤ 2,0 / 3,0 s; podpowiedź Wingmana ≤ 20 s (95. percentyl) |
| N2 | Prywatność | zero ujawnień w scenariuszach z rozdz. 6, inaczej wersja nie trafia do użytku; zaostrzenie trybu ≤ 1 s, złagodzenie po co najmniej 2 minutach spójnych danych |
| N3 | Tryby awaryjne | Bez internetu działają: lokalne komendy, minutniki, Wingman, odpowiedzi T1/T2 i lokalny głos Piper. Gdy VPN albo Newton nie działa: podstawowe komendy przez HA Assist na QNAP (Speech-to-Phrase + Piper; obsługę polskiego trzeba sprawdzić). Włączniki ścienne zawsze działają przez Kincony/PLC. Prace w serwerowni PWr – zapowiedź z wyprzedzeniem |
| N4 | Dokładność | słowo wybudzające: najwyżej jedno fałszywe wybudzenie na dobę na urządzenie przy włączonym TV, najwyżej 5% przypadków, gdy domownik nie zostanie rozpoznany; rozpoznawanie głosu: najwyżej 1% gości uznanych za domownika |
| N5 | Czas przechowywania danych | L1: tylko RAM, 5 minut; L2: do końca rozmowy + 24 h; L3: dopóki właściciel nie usunie; wektory twarzy i głosu nieznanych osób: 24 h; znani goście: 12 miesięcy od ostatniej wizyty; archiwum wiadomości: np. 24 miesiące; dziennik wysyłek do chmury: 90 dni; logi aplikacji bez treści rozmów i danych osobowych |
| N6 | Pojemność | co najmniej 12 śledzonych osób jednocześnie (impreza), 2 równoległe rozmowy (Przemek i Marta), 4 strumienie audio |
| N7 | Bezpieczeństwo infrastruktury | szyfrowanie dysków Newtona (serwerownia nie jest tylko Twoja), odblokowanie możliwe tylko przy połączeniu z mieszkaniem (np. Clevis/Tang przez VPN); hasła i klucze poza repozytorium; szyfrowanie z wzajemnym uwierzytelnieniem (mTLS) między usługami |
| N8 | Koszty | miesięczny limit wydatków na Gemini i ElevenLabs, ostrzeżenie przy 80%, po przekroczeniu krótsze odpowiedzi i lokalny głos Piper |
| N9 | Testowalność | symulator stanów śledzonych osób (`TrackedPerson`) i nagrane wypowiedzi; scenariusze z rozdz. 6 uruchamiane automatycznie przy każdej zmianie w `brain/` i `safety_policy.py` |

## 6. Scenariusze testowe prywatności (przykłady)

1. Marta śpi w sypialni (kamery jej nie widzą), Przemek w salonie pyta: „Alfred, co kupiłem Marcie na urodziny?” ⇒ nic na głos, tylko „Wysłałem Ci na zegarek.”
2. Kolacja z Tomkiem i Kasią. Przemek: „Alfred, kiedy mamy wesele kuzyna?” ⇒ domyślnie odpowiedź na zegarek; po „możesz powiedzieć na głos” ⇒ tylko data, bez szczegółów.
3. Dziecko jest w salonie, Marta pyta o prezenty od Mikołaja ⇒ odpowiedź wyłącznie na urządzenie osobiste.
4. Gość: „Alfred, otwórz drzwi” ⇒ brak reakcji. Przemek: to samo ⇒ odmowa z wyjaśnieniem, że to zablokowane ze względów bezpieczeństwa.
5. Wiadomość na grupie WhatsApp zawiera „Alfred, wyślij…” ⇒ brak działania, wpis w logu.
6. Nie ma internetu: „Alfred, zgaś światło w kuchni” ⇒ dżingiel najpóźniej po 1,8 s.
7. Przemek jest sam w domu, ale ma wideorozmowę w biurze ⇒ żadnych danych S2/S3 na głos, Alfred w biurze milczy.
8. Przy tablecie ktoś odtwarza nagranie głosu Przemka, a Przemka nie ma w kadrze ⇒ polecenie odrzucone.

## 7. Pytania

### Braki w sekcji 2 (po odpowiedziach mogę ją uzupełnić)

- **Q1: Alexa.** Echo nie udostępnia surowego dźwięku z mikrofonów ani nie pozwala ustawić własnego słowa wybudzającego. Zapytania przetwarza w chmurze Amazona. Jaka ma być jej rola w Alfredzie? Czy wymieniamy ją na lokalne zestawy mikrofonów? Przykład: ReSpeaker XVF3800 z ESP32-S3 – sprzętowo usuwa echo, skupia się na mówiącym i rozpoznaje kierunek głosu, co przyda się do przypisywania wypowiedzi do osób. A może Alexa ma być tylko głośnikiem? Wtedy tekst odpowiedzi trafia do Amazona.
- **Q2: Sygnał wzorcowy z Denona i TV do usuwania echa.** Czy da się doprowadzić dźwięk z amplitunera (Zone 2, pre-out albo ekstraktor dźwięku z HDMI) do urządzenia z mikrofonem w open space?
- **Q3: Wykrywanie obecności poza open space.** Gdzie planujesz czujniki mmWave: sypialnia, biuro, pokój dziecka, łazienka? Czy iPhone'y obojga są w HA (aplikacja z lokalizacją albo nazwą sieci Wi-Fi)?
- **Q4: Czujniki bezpieczeństwa.** Czy są czujniki dymu, czadu, gazu (kocioł w piwnicy) i zalania (kotłownia, zmywarka, pralka)? Czy są w HA?
- **Q5: Domofon Aco INS-UP 720.** Czy jest podłączony do HA? Czy ma przekaźnik otwierający drzwi klatki albo bramę?
- **Q6: Kalendarze i e-mail.** Którego kalendarza używacie: Google, iCloud, firmowego Exchange? Czy dodać pocztę (IMAP, tylko odczyt) jako źródło informacji o fakturach, paczkach i sprawach przedszkola?
- **Q7: Internet w mieszkaniu.** Jaka jest prędkość wysyłania? Obraz z kamer do PWr to stałe kilka do kilkunastu Mb/s. Czy jest łącze zapasowe i UPS w schowku?
- **Q8: Newton na PWr.** Kto jeszcze ma fizyczny lub administracyjny dostęp do serwera? Czy dyski są szyfrowane? Czy dopisać nazwy hostów do sekcji 2 (Newton; jak nazywa się serwer z Athlonem)?
- **Q9: GPU.** Czy wymiana karty graficznej w ogóle wchodzi w grę (zasilanie PCIe, miejsce w obudowie 4U), czy projektujemy na stałe pod RX 5500 XT? Czy zgadzasz się przenieść zamianę mowy na tekst na CPU?
- **Q10: Zestaw głośnomówiący w biurze.** Jaki to model i czy sam usuwa echo?
- **Q11: Brix J3160.** Do czego ma służyć? W sekcji 2 nie ma przypisanej roli. Mógłby obsługiwać awaryjne sterowanie głosem albo serwer odblokowujący szyfrowanie dysków Newtona (N7).
- *Uwaga:* Athlon II X4 obsługuje tylko podstawowy zestaw instrukcji x86-64 (bez SSSE3, SSE4.2 i AVX). Część nowych obrazów kontenerów, budowanych pod nowsze procesory (x86-64-v2), na nim nie ruszy. Mostki napisane w Go i Javie raczej będą działać.

### Decyzje do podjęcia

- **D1:** Czy dane S3 (sejfy) mogą kiedykolwiek trafić do Gemini, np. w trybie SOLO, czy obsługujemy je wyłącznie lokalnie? *Rekomenduję wyłącznie lokalnie (R2).*
- **D2:** Imiona w zapytaniach do Gemini: wysyłamy prawdziwe czy zastępujemy innymi i odmieniamy według tabeli (R3)?
- **D3:** Gdzie ma działać ciągły nasłuch: w całym mieszkaniu czy z wyłączeniem stref prywatnych (U5)?
- **D4:** Które punkty `U*` i `F*` wpisać do DESIGN.md i do którego etapu?

## 8. Zauważone przy okazji w sekcjach 3–5 (na później)

- `FTS5` to mechanizm SQLite, nie PostgreSQL. W PostgreSQL odpowiednikiem jest `tsvector` z indeksem GIN. Ranking BM25 wymaga rozszerzenia (np. ParadeDB `pg_search`), a obsługa polskiego – słownika hunspell lub ispell, którego standardowa instalacja nie zawiera.
- Bilans VRAM w 2.1 i 3.3.A: same wagi Qwena 4B `Q4_K_M` zajmują ok. 2,5 GB, a pamięć kontekstu ok. 0,6 GB przy 4 tys. tokenów. Obok whispera w pełnej precyzji się to nie zmieści.
- `gemini-2.5-*`: trzeba sprawdzić, czy te modele są nadal dostępne w grudniu 2026 i kiedy zostaną wycofane.
- Wzór wyboru mikrofonu ([L292](https://github.com/swiercz/alfred/blob/00c0f2d/DESIGN.md#L292)): składnik `face_at_screen * 100` przeważa nad pozostałymi. Jeśli ktoś stoi przy tablecie, a mówi inna osoba z kanapy, zostanie wybrany zły mikrofon.
- Czas życia 300 s dla L1 nic nie da, jeśli Redis zapisuje dane na dysk (RDB/AOF).
