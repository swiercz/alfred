# DESIGN DOCUMENT: ALFRED — Hybrydowy, Prywatny Asystent Domowy (Concierge / Majordomus)

**Wersja dokumentu:** 2.8 (Pełna, jednolita specyfikacja w Markdown: Wymagania, Sprzęt, Topologia, Pełny Pipeline End-to-End z Edge VAD/AEC, `openWakeWord`, *Progressive Elaboration*, Potwierdzeniami Dźwiękowymi/Słownymi, Podsystemami, Bazami Danych, Kontraktami Narzędziowymi i Planem Wdrożenia)  
**Data:** 2026-12-14  
**Lokalizacja mieszkania:** Wrocław, ul. Boczna (Krzyki), ~94 m² + kotłownia w piwnicy  
**Lokalizacja serwerowni:** Serwerownia na Politechnice Wrocławskiej (połączenie VPN Site-to-Site z mieszkaniem)  
**Język interakcji:** Polski (`pl-PL`)  

---

## 1. Wymagania Biznesowe i Funkcjonalne

### 1.1. Cel systemu, persona, domownicy i goście
* **Rola systemu:** Alfred — inteligentny, taktowny, proaktywny i dyskretny majordomus/concierge domowy dla **Przemka** i **Marty** (oraz ich 3-letniego dziecka).
* **Zasada równoważności profili (*Multi-User Symmetric Privacy*):**
  * System projektujemy od początku w architekturze **symetrycznej dla obu dorosłych domowników** (Przemek oraz Marta).
  * Każdy dorosły domownik posiada własną przestrzeń prywatną (*Sejf Osobisty*), własne kanały komunikacji tekstowej, własne powiadomienia dyskretne (*Silent Wingman*), własny układ dashboardu na tablecie oraz własną identyfikację głosową, wizyjną i przestrzenną.
  * W etapie 1 uruchamiamy pełny profil dla Przemka, ale baza danych, pliki `.md` oraz router powiadomień muszą być sparametryzowane pod `user_id` (`przemek` / `marta`), aby dodanie profilu Marty było kwestią konfiguracji, a nie przepisywania kodu.
* **Wyłączność wywoływania głosowego (*Resident-Only Wake Authorization*):**
  * **Głosowo wywołać Alfreda (hasłem *„Alfred...”*) mogą wyłącznie Przemek lub Marta.**
  * Każde wykrycie słowa wybudzającego jest natychmiast weryfikowane przez bramkę tożsamości (`ECAPA-TDNN` + powiązanie mówcy z obiektem `TrackedPerson` na mapie mieszkania).
  * Jeśli hasło *„Alfred”* wypowie gość (lub dziecko / głos z telewizora), system **ignoruje wywołanie** (brak reakcji głosowej i brak odtwarzania fillera/dżingla). Dopiero po wywołaniu przez Przemka lub Martę Alfred wchodzi w interakcję i może zwracać się bezpośrednio również do gości.
* **Zunifikowane śledzenie wszystkich osób w mieszkaniu (*Unified Multi-Entity Tracking*):**
  * Każda osoba przebywająca w mieszkaniu — **zarówno domownicy (Przemek, Marta, dziecko), jak i rozpoznani goście oraz osoby nieznane** — jest śledzona jako jednolity obiekt `TrackedPerson` w czasie rzeczywistym:
    1. **Tożsamość (`identity`):** `resident:przemek`, `resident:marta`, `resident:child`, `guest:<id>:<imię>` (z lokalnej tabeli `known_guests`) lub `guest:unknown_<nr>`.
    2. **Lokalizacja (`zone` & `coords_xy`):** Strefa (np. `aneks_kuchenny`, `salon_rtv`, `stol_jadalny`, `przedpokoj_wejscie`, `biuro`, `sypialnia`, `pokoj_dziecka`) oraz współrzędne $(x, y)$ na rzucie mieszkania 94 m².
    3. **Aktualna czynność (`activity`):** Wyznaczana lokalnie z pozy ciała (`YOLO-Pose`), strefy i stanu urządzeń HA (np. `cooking`, `working_at_desk`, `watching_tv`, `dining_talking`, `entering_exiting`).
    4. **Kto aktualnie mówi (`active_speaker`):** Powiązanie każdej wypowiedzi z osobą mówiącą (**Speaker-to-Location Binding**) poprzez fuzję biometrii głosu (`ECAPA-TDNN`), mikrofonu kierunkowego aktywnego węzła oraz pozycji $(x, y)$.
* **Rola Mediatora i Fact-Checkera w dyskusjach:**
  * Alfred prowadzi ciągły, lokalny nasłuch kontekstowy rozmów w mieszkaniu (zapisywany wyłącznie lokalnie w buforach L1/L2 na serwerze na Politechnice).
  * Kiedy w trakcie ożywionej dyskusji (między Przemkiem a Martą lub przy stole z gośćmi) Przemek lub Marta wywoła Alfreda (np. *„Alfred, kto ma rację?”*, *„Alfred, co Ty o tym sądzisz?”*, *„Alfred, sprawdź jak to było”*), Alfred:
    1. Wykorzystuje pełny przebieg bieżącej rozmowy z **L1 + L2** (wie, o czym była mowa przez ostatnie minuty i jakie stanowiska zajęli rozmówcy).
    2. Zachowuje się jak **taktowny mediator i bezstronny fact-checker**: weryfikuje fakty (z wyszukiwarki, kalendarza lub — jeśli pozwala na to tryb społeczny — z pamięci L3 i archiwum wiadomości), porządkuje argumenty obu stron i udziela zwięzłej, dyplomatycznej odpowiedzi bez faworyzowania żadnego z rozmówców.
* **Kontekstowa dygresja proaktywna (*Tactful By-the-Way*):**
  * Po udzieleniu odpowiedzi na wywołanie Przemka lub Marty, Alfred może opcjonalnie dodać na końcu jedno krótkie zdanie proaktywne (np. *„A tak przy okazji, skoro wspominacie o piątku — pamiętajcie o wspólnym wyjściu na kolację o 19:00”*).
  * **Dwa twarde warunki bezpieczeństwa dla dygresji:**
    1. **Warunek wspólnego audytorium (*All-Present Audience Rule*):** Temat dygresji musi dotyczyć i być w pełni jawny dla **wszystkich osób aktualnie obecnych w mieszkaniu** (`present_people`). Jeśli w domu są goście (np. Tomek i Kasia), dygresja może dotyczyć wyłącznie sprawy wspólnej dla domowników **i** tych konkretnych gości (np. wspólnego wyjścia z nimi lub neutralnej sprawy logistycznej).
    2. **Warunek powiązania tematycznego (*Topical Relevance*):** Dygresja musi logicznie nawiązywać do bieżącego wątku rozmowy (brak losowych wtrąceń nie na temat).
* **Styl komunikacji, szybkość reakcji i potwierdzenia (*Progressive Elaboration* & *Earcons*):**
  * **Mówienie „od ogółu do szczegółu” (*Progressive Elaboration*):** Każda wypowiedź głosowa jest budowana od krótkiej konkluzji w **Zdaniu 1** (6–10 słów — np. *„Tak, w piątek wieczorem macie wolne.”*), po którym następują **1–2 zdania rozwinięcia** (np. *„Ostatni wpis w kalendarzu Marty kończy się o siedemnastej.”*). Dzięki temu pierwszy fragment tekstu trafia do syntezy **ElevenLabs Flash v2.5 WS** natychmiast po pierwszym znaku interpunkcyjnym, skracając czas do pierwszego słowa (**TTFS**) poniżej `0,6 s`.
  * **Potwierdzenia prostych poleceń (Dżingiel / Earcon vs Słowo):**
    * **Pojedyncze, proste polecenia wykonawcze (*One-Shot Action* — brak otwartej wymiany zdań):** Gdy Przemek lub Marta wydaje izolowaną komendę automatyki (np. *„Alfred, zgaś światło w kuchni”*, *„Alfred, opuść ekran”*, *„Alfred, zamknij drzwi”*) i w ciągu ostatnich 15 sekund nie toczyła się bezpośrednia rozmowa z Alfredem, Alfred po wykonaniu akcji może odpowiedzieć wyłącznie krótkim, dyskretnym **dźwiękiem potwierdzającym (dżingiel / earcon `confirm_chime.wav`)** z lokalnego bufora RAM — bez zbędnego gadania (chyba że akcja się nie powiodła lub wymaga wyjaśnienia).
    * **Aktywna wymiana zdań z Alfredem (*Active Dialogue Turn*):** Gdy trwa wieloturowa rozmowa/wymiana z Alfredem (np. *„Alfred, przygaś tutaj... a jeszcze wyłącz telewizor”*), Alfred rezygnuje z samego dżingla i potwierdza naturalnym, krótkim zwrotem mówionym (np. *„Zrobione.”*, *„Już wyłączam.”*, *„Załatwione.”*).
  * **Kanał tekstowy (Signal + Smartwatch):** Szczegółowe raporty, porównania, linki, podsumowania wątków grupowych, szkice wiadomości oraz dyskretne podpowiedzi (*Silent Wingman*). Zero czytania linków, tabel ani długich list na głos.

### 1.2. Wymagania prywatności, izolacji i bezpieczeństwa (`STRICT_LOCAL` & `EYES_ONLY`)
1. **Przetwarzanie lokalne i minimalizacja danych w chmurze (`STRICT_LOCAL`):**
   * Surowy strumień audio z mikrofonów, pełne transkrypcje rozmów, strumienie wideo z kamer, wektory biometryczne twarzy/głosu (domowników i gości), surowa telemetria śledzenia $(x, y)$ oraz pełne archiwum wiadomości (Signal, WhatsApp, Facebook Messenger) **nigdy nie opuszczają infrastruktury lokalnej / VPN**.
   * Lokalny model językowy (`Qwen` na GPU w serwerowni na Politechnice) działa jako brama sanityzująca: oczyszcza, anonimizuje i kompresuje kontekst przed wysłaniem zapytania do chmurowego API (Gemini).
2. **Globalne tryby społeczne dla CAŁEGO mieszkania (`APARTMENT_SOCIAL_MODE`):**
   * Tryb społeczny jest stanem **globalnym dla całego mieszkania (~94 m²)** wyznaczanym automatycznie ze zbioru aktywnych obiektów `TrackedPerson` w lokalu:
     * **`SOLO_PRZEMEK`:** W całym mieszkaniu jedyną wykrytą osobą jest `resident:przemek`. Pełny dostęp do pamięci L1, L2, L3 oraz sejfu `PRZEMEK_EYES_ONLY` na wszystkich kanałach (głos + ekrany).
     * **`SOLO_MARTA`:** W całym mieszkaniu jedyną wykrytą osobą jest `resident:marta`. Pełny dostęp do pamięci L1, L2, L3 oraz sejfu `MARTA_EYES_ONLY` na wszystkich kanałach.
     * **`FAMILY`:** W mieszkaniu obecni są **oboje małżonkowie** lub jeden z rodziców z **dzieckiem** (brak osób z rolą `guest`). Dostęp do L1, L2 oraz wspólnej pamięci domu L3 (`HOUSEHOLD`). **Twarda blokada obu sejfów osobistych** na głośnikach w całym mieszkaniu oraz na ekranach pasywnych (`E1001`, `E1002`, `Ulanzi TC001`).
     * **`GUESTS`:** W mieszkaniu przebywa **jakakolwiek osoba z rolą `guest`** (rozpoznany gość z rejestru lub osoba nieznana).
       * **Dozwolone w trybie `GUESTS`:** Pełny dostęp do bieżącego strumienia rozmowy **L1**, kroczącego stanu bieżącej dyskusji **L2** oraz **bieżącej mapy aktywności osób w mieszkaniu** (kto, gdzie jest, co robi i kto mówi), powitania gości po imieniu, rola mediatora/fact-checkera na bazie bieżącej rozmowy i wiedzy ogólnej, dygresje dotyczące wszystkich obecnych oraz sterowanie oświetleniem/klimatem/kinem.
       * **Zablokowane w trybie `GUESTS`:** Pamięć długoterminowa **L3**, archiwum wiadomości (Signal, WhatsApp, Messenger), sejfy osobiste (`EYES_ONLY`) oraz dane finansowe/prywatne na głośnikach i ekranach pasywnych.
3. **Warunkowy widok osobisty na tablecie przy wejściu (*Face-Gated Tablet UI*):**
   * Niezależnie od globalnego trybu w mieszkaniu (`FAMILY` lub `GUESTS`), **tablet Xiaomi Pad 7 przy drzwiach wejściowych** może wyświetlić wybrane, bezpieczne wizualnie informacje prywatne (np. prywatny kalendarz, spersonalizowany układ panelu sterowania i skrótów stanu domu) **wyłącznie w momencie, gdy przednia kamera tabletu aktywnie rozpoznaje twarz konkretnego dorosłego domownika (`Przemek` lub `Marta`) stojącego bezpośrednio przed ekranem**, a w kadrze za jego plecami nie stoi osoba trzecia (*shoulder-surfing protection*).
   * Gdy domownik odchodzi od tabletu (brak twarzy w kadrze > 3 s) lub obok pojawia się inna osoba, ekran natychmiast wraca do neutralnego widoku wspólnego.
4. **Sejfy osobiste (`PRZEMEK_EYES_ONLY` / `MARTA_EYES_ONLY`) i auto-klasyfikacja:**
   * Alfred **nie może ujawnić głosowo przy małżonku** tematów poufnych drugiego małżonka (np. zakupu prezentu, niespodzianki, prywatnych spraw finansowych/zawodowych).
   * Lokalny `Qwen` automatycznie klasyfikuje każdą nową informację jako `HOUSEHOLD` lub `PRIVATE:<user_id>` (zasada *Fail-Safe Private*: przy pewności `< 80%` domyślnie utajnia).

### 1.3. Dyskretny Sufler na Nadgarstku (*Silent Wingman* — Przemek & Marta)
* **Cel funkcji:** Ciche, wibracyjne podpowiedzi wysyłane w czasie rzeczywistym bezpośrednio na zegarek **Przemka (Apple Watch)** i/lub **Marty (Garmin Venu 3S przez iPhone)** w trakcie toczącej się w mieszkaniu rozmowy, bez przerywania dyskusji i bez ujawniania informacji na głos.
* **Symetryczna obsługa obojga domowników:**
  * Każdy dorosły domownik posiada własną kolejkę i filtr *Wingmana* (`wingman:przemek`, `wingman:marta`).
  * W zależności od kontekstu dyskusji Alfred może wysłać podpowiedź:
    * **Wyłącznie do Przemka** (np. fakt z jego sejfu `PRZEMEK_EYES_ONLY`, prywatna wiadomość z jego Signala, konflikt w jego kalendarzu służbowym),
    * **Wyłącznie do Marty** (np. fakt z jej sejfu `MARTA_EYES_ONLY`, konflikt w jej grafiku, informacja skierowana tylko do niej),
    * **Do obojga jednocześnie** (np. w trybie `GUESTS`, gdy goście proponują termin wyjazdu, a Alfred dyskretnie podpowiada zarówno Przemkowi, jak i Marcie na ich zegarki: *„Uwaga: w ten weekend macie wesele kuzyna i szczepienie dziecka”* — bez krępowania gości na głos!).
* **Wyzwalacze *Silent Wingman* (analizowane w tle przez lokalnego Qwena co 15–30 s):**
  1. **Mostkowanie informacji z zablokowanego L3 w trybie `GUESTS`:** Gdy goście pytają o coś, co znajduje się w pamięci domu lub na grupach WhatsApp/Messenger/Signal (np. daty, ustalenia, adresy), a głosowo L3 jest zablokowane, Alfred po cichu podrzuca odpowiedź na zegarek Przemka/Marty, aby mogli sami odpowiedzieć.
  2. **Wykrycie konfliktu w kalendarzu lub zadaniach:** Gdy podczas rozmowy pada propozycja terminu kolidującego z istniejącym wpisem w kalendarzu Przemka lub Marty.
  3. **Cichy Fact-Check w trakcie sporu:** Gdy w dyskusji pada błędna data, kwota lub fakt historyczny z archiwum wiadomości/dokumentów, a nikt jeszcze nie wywołał Alfreda na głos.
  4. **Pilna wiadomość przychodząca (Signal / WhatsApp / Messenger):** Gdy w trakcie spotkania z goścmi przyjdzie ważna wiadomość (np. z przedszkola lub od kuriera), Alfred wysyła 1-zdaniowe streszczenie na zegarek właściwego domownika.
* **Zabezpieczenia przed spamem (*Anti-Noise Guardrails*):**
  * **Limit częstotliwości (Cooldown):** Maksymalnie 1 powiadomienie *Wingman* na 3 minuty na osobę (chyba że wykryto krytyczny alert bezpieczeństwa/domofonu).
  * **Zwięzłość ekranowa:** Maksymalnie **120 znaków** (tytuł + 1 krótkie zdanie), zoptymalizowane pod szybki rzut oka na tarczę Apple Watch / Garmin Venu 3S.
  * **Warunek obecności:** Powiadomienie jest wysyłane wyłącznie wtedy, gdy dany domownik faktycznie przebywa w mieszkaniu (`present_people`).

### 1.4. Bezpieczeństwo fizyczne i twarde ograniczenia sterowania (*Hard Safety Guardrails*)
Alfred steruje automatyką domową przez **Home Assistant MCP**, z następującymi **nieprzekraczalnymi blokadami w kodzie orkiestratora (Hardcoded Policy)**:
* **DOZWOLONE autonomicznie / na polecenie głosowe:**
  * Sterowanie oświetleniem (główna logika na **Kincony T16M** we współpracy ze sterownikiem **PLC** + kinkiety **Philips Hue RGB**).
  * Sterowanie windą projektora oraz ekranem projekcyjnym w salonie.
  * Sterowanie kinem domowym (Denon AVR-X2800H, TV, dekoder Octagon SF8008, PS5).
  * Sterowanie ogrzewaniem i CWU (kocioł Viessmann, zawory podłogówki, Kincony KC868-A16v3 w piwnicy) oraz klimatyzacją AUX w salonie.
  * **Uzbrajanie alarmu** (zapis po Modbus RTU/TCP do sterownika PLC w schowku).
  * **Zamykanie zamka Nuki** w drzwiach wejściowych (`lock`).
* **ZABRONIONE BEZWZGLĘDNIE (Hard Block w warstwie narzędziowej MCP):**
  * **ZAKAZ rozbrajania alarmu** (żadne polecenie głosowe, tekstowe ani reguła AI nie może wywołać komendy rozbrojenia na sterowniku PLC).
  * **ZAKAZ otwierania/odryglowywania zamka Nuki** (`unlock` / `unlatch` zablokowane na poziomie białej listy usług HA).

### 1.5. Wielokanałowa komunikacja tekstowa (Signal + WhatsApp Read-Only + Messenger Read-Only)
* **Signal (*Linked Device* — dwukierunkowy z ograniczeniami):**
  * Pełny odbiór i lokalna archiwizacja w `PostgreSQL` (czaty 1-na-1 i grupowe).
  * Autonomiczna wysyłka wyłącznie do `Note to Self`; wysyłka do małżonka wyłącznie po potwierdzeniu głosowym; wszystkie pozostałe czaty ściśle *Read-Only* (generowanie szkiców).
* **WhatsApp oraz Facebook Messenger (ściśle *Read-Only* — lokalna archiwizacja i podsumowania):**
  * Dostęp **wyłącznie do odczytu** wątków (grupy przedszkolne, szkolne, sąsiedzkie, rodzinne, ekipy).
  * **ZAKAZ wysyłania wiadomości** na WhatsApp oraz Facebook Messenger (brak uprawnień zapisu w konektorach).

---

## 2. Dostępny Sprzęt i Topologia Infrastruktury

### 2.1. Serwerownia na Politechnice Wrocławskiej (Zdalne centrum obliczeniowe AI — VPN)
* **Serwer główny (Supermicro 4U):**
  * Procesory: **2x Intel Xeon E5-2698 v4** (40 rdzeni / 80 wątków), **512 GB RAM ECC**.
  * Hypervisor: **Proxmox VE** — hostuje maszynę wirtualną **`VM-AI-Context`** (główny orkiestrator Alfreda, `PostgreSQL`, `Redis`, `whisper.cpp`, `llama.cpp`, silnik śledzenia wieloobiektowego, baza wektorów biometrycznych) oraz VM **TrueNAS** (pula ZFS 40 TB udostępniana w trybie `read-only`).
  * GPU: **AMD Radeon RX 5500 XT (4 GB VRAM)** pracujący na stosie **Vulkan**, na stałe przypisany do:
    * `whisper.cpp` (~1,8 GB VRAM — lokalne STT),
    * `llama.cpp` z lokalnym modelem `Qwen 3B / 4B` Q4_K_M (~2,0 GB VRAM — klasyfikacja, sanityzacja, kompresja L2, wyzwalacz *Silent Wingman*).
* **Serwer pomocniczy (Athlon II X4, 12 GB RAM):**
  * Drugi serwer fizyczny w serwerowni na Politechnice (12 GB RAM) — dedykowany jako izolowany host dla mostków komunikacyjnych i kolektorów danych w trybie *Read-Only* (`signal-cli-rest-api`, kontenery bridge dla **WhatsApp** i **Facebook Messenger**, harmonogramy porannych briefingów i zadania wsadowe).

### 2.2. Mieszkanie (~94 m², Wrocław, ul. Boczna) — Rozkład stref i węzły sprzętowe
1. **Strefa otwarta (Open Space: Salon 52 m² + Aneks kuchenny + Przedpokój):**
   * **Wejście:** Drzwi wejściowe z zamkiem **Nuki** (odcisk palca / klawiatura), drzwi balkonowe (kontaktrony Aqara) oraz **słuchawka domofonu Aco INS-UP 720** przy wejściu.
   * **Kino domowe i multimedia (szafka RTV w salonie):** Amplituner **Denon AVR-X2800H**, kolumny **Polk Audio**, telewizor, **projektor na windzie sufitowej**, **ekran projekcyjny** (sterowane z szafy w schowku), dekoder **Octagon SF8008**, konsola **PS5**.
   * **Klimat i sensory:** Klimatyzator **AUX**, czujniki temperatury/wilgotności **Aqara** (w każdym pomieszczeniu), kamera szerokokątna **Reolink Duo 2V** (mapowanie 2D $(x, y)$, śledzenie trajektorii i rozpoznawanie aktywności/pozy `YOLO-Pose` wszystkich osób), kamera wejściowa **Dahua** (detekcja i rozpoznawanie twarzy domowników/gości przy wejściu).
   * **Głos i wyświetlacze w Open Space:**
     * Głośnik/mikrofon **Amazon Alexa** na szafce RTV.
     * Matryca LED **Ulanzi TC001** na szafce RTV.
     * Wyświetlacz **E-ink `E1001`** na półce przy drzwiach wejściowych.
     * *(Planowane)* Tablet ścienny **Xiaomi Pad 7** (Kiosk Mode / *Fully Kiosk Browser* + *HA Assist Satellite*) przy drzwiach wejściowych obok domofonu **Aco INS-UP 720**: **węzeł audio (4 mikrofony + 4 głośniki + lokalny bufor RAM fillerów i dżingli potwierdzających + Edge VAD/AEC + `openWakeWord`)**, ekran sterowania domem oraz **przednia kamera IP z lokalnym rozpoznawaniem twarzy** (identyfikująca każdego domownika i gościa oraz odblokowująca prywatny układ/kalendarz dla patrzącego domownika).
     * *(Planowane)* Czujniki obecności mmWave (np. Aqara FP2) — architektura gotowa na wpięcie wieloobiektowych współrzędnych $(x, y)$.
2. **Schowek (Szafa sterownicza i teletechniczna mieszkania):**
   * **Sterowanie budynkowe:** Ekspander/kontroler **Kincony T16M** (główna logika oświetlenia), sterownik **PLC** (system alarmowy — komunikacja **Modbus RTU / Modbus TCP**, moduły przekaźnikowe do obwodów, moduły wejść binarnych z włączników ściennych, możliwość współsterowania oświetleniem i failover), sterowanie **windą projektora i ekranem**.
   * **Obliczenia lokalne i sieć:** Serwer **QNAP TS-453D** (hostuje **Home Assistant** z serwerem **MCP** oraz **Jellyfin**), mikrokomputer **Gigabyte Brix J3160**, router, switche zarządzalne, Access Point Wi-Fi, rozdzielnia sieciowa z patchpanelem oraz główna rozdzielnia elektryczna (z pomiarem zużycia energii na 3 fazach).
3. **Biuro:**
   * Podwójne biurko do pracy z dwoma kinkietami **Philips Hue RGB** na ścianie.
   * **Dell Wyse J4105** (w szafce biurowej) — obsługa e-papieru (*Larapaper*), lokalny bufor RAM dla natychmiastowych mikro-fillerów audio i **dżingli potwierdzających (`confirm_chime.wav`)**, odbiornik bezprzewodowego zestawu głośnomówiącego (mikrofony + głośnik) oraz **lokalny filtr brzegowy audio (`Silero VAD` + `AEC` + `openWakeWord`)** wycinający ciszę/szumy tła przed wysłaniem głosu przez VPN.
   * Wyświetlacz **E-ink `E1002`** na półce obok blatu biurka.
   * Czujnik temperatury **Aqara**.
4. **Sypialnia i Pokój dziecka:**
   * **Sypialnia:** Drugi głośnik/mikrofon **Amazon Alexa**, czujnik temperatury **Aqara**.
   * **Pokój dziecka:** Czujnik temperatury **Aqara**, kamera **TP-Link Tapo** (odizolowana sieciowo VLAN, wyłączona z przetwarzania przez Alfreda).

### 2.3. Piwnica (Kotłownia i opomiarowanie budynku)
* **Ogrzewanie i CWU:** Kocioł gazowy **Viessmann**, zasobnik ciepłej wody użytkowej (CWU), rozdzielacz ogrzewania podłogowego z siłownikami/zaworami.
* **Sterowanie i liczniki:** Kontroler **Kincony KC868-A16v3**, odczyt **gazomierza** oraz **wodomierza** zintegrowany z Home Assistant na QNAP-ie.

---

## 3. Zaproponowana Architektura Rozwiązania

### 3.1. Topologia połączeń (Politechnika ↔ Schowek / QNAP ↔ Węzły w mieszkaniu)

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│                       SERWEROWNIA NA POLITECHNICE (VPN Site-to-Site)                   │
│                                                                                        │
│  [Supermicro 2x Xeon, 512GB RAM]                  [Serwer Athlon II X4, 12GB RAM]      │
│   ├── TrueNAS VM (40TB ZFS, ro)                    └── Izolowany węzeł komunikacyjny:  │
│   └── VM-AI-Context (Główny Orkiestrator)               ├── signal-cli-rest-api        │
│        ├── RX 5500 XT (4GB Vulkan):                     ├── WhatsApp Bridge (Read-Only)│
│        │    ├── whisper.cpp (~1.8GB VRAM)               └── Messenger Bridge (Read-Only)│
│        │    └── llama.cpp Qwen 3B/4B (~2.0GB VRAM)                 │                   │
│        ├── Multi-Entity Tracker (CPU Xeon: YOLO-Pose + Homografia + ECAPA-TDNN + FaceID)│
│        ├── PostgreSQL (L2, L3, archiwum czatów, profile biometryczne domowników/gości) │
│        └── Redis (L1 hot stream, mapa obiektów TrackedPerson, arbitraż audio 300ms)     │
└───────────────────────────────────────────┬────────────────────────────────────────────┘
                                            │ Szyfrowany tunel VPN (WireGuard / IPsec)
┌───────────────────────────────────────────▼────────────────────────────────────────────┐
│               MIESZKANIE (~94 m², ul. Boczna) & PIWNICA (Sieć lokalna)                 │
│                                                                                        │
│  [Schowek — Szafa Sterownicza]                                                         │
│   ├── QNAP TS-453D: Home Assistant + MCP Server + Jellyfin                             │
│   ├── Kincony T16M (główna logika świateł) + PLC Modbus RTU/TCP (alarm: tylko uzbr.)   │
│   ├── Winda projektora/ekranu + Rozdzielnia 3-fazowa + Brix J3160                      │
│                                                                                        │
│  [Piwnica] ──► Kocioł Viessmann, CWU, Podłogówka, Kincony A16v3, Gazomierz, Wodomierz  │
│                                                                                        │
│  [Strefy Mieszkania]                                                                   │
│   ├── Biuro: Dell Wyse J4105 (Edge VAD/AEC+WakeWord, RAM fillers/chimes, Larapaper),   │
│   │          E-ink E1002, Philips Hue RGB                                              │
│   ├── Salon/Open Space: Denon AVR, Projektor/Ekran, AUX Klima, Alexa RTV, Ulanzi,      │
│   │                     E-ink E1001, Nuki (tylko zamykanie!), Reolink Duo 2V, Dahua,   │
│   │                     Aco INS-UP 720 (domofon), Xiaomi Pad 7 (Kiosk+FaceID+Audio),   │
│   │                     [przyszłe czujniki obecności mmWave]                           │
│   └── Sypialnia: Alexa | Pokój dziecka: Tapo (izolowana) | Wszędzie: Aqara Temp        │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

### 3.2. Szczegółowy przebieg działania całego pipeline'u (End-to-End Flow)

Poniższy opis przedstawia pełną ścieżkę przetwarzania danych w systemie — od brzegowej filtracji dźwięku w mieszkaniu i pasywnego nasłuchu rozmów, aż po ekspresową odpowiedź głosową (*Progressive Elaboration*), dżingiel potwierdzający, dygresję proaktywną lub cichą podpowiedź *Silent Wingman*:

#### Krok 1: Pasywna percepcja przestrzeni i identyfikacja wszystkich osób (`Multi-Entity Tracker` — praca ciągła 24/7)
1. **Śledzenie wizyjno-sensoryczne:** Strumienie RTSP z kamer (**Reolink Duo 2V** w salonie, **Dahua** przy drzwiach, **Xiaomi Pad 7** na ścianie) oraz zdarzenia z Home Assistant (zamek **Nuki**, kontaktrony **Aqara**, wywołanie domofonu **Aco INS-UP 720**, a docelowo radary **mmWave**) trafiają szyfrowanym tunelem VPN na `VM-AI-Context` (CPU `2x Xeon`).
2. **Budowa żywej mapy mieszkania (`Redis: apartment:entities`):** Silnik `Multi-Entity Tracker` lokalnie wykrywa sylwetki (`YOLO-Pose`), przekształca ich pozycje macierzą homografii na współrzędne $(x, y)$ rzutu mieszkania 94 m², rozpoznaje twarze (`FaceID`) oraz klasyfikuje bieżącą czynność każdej osoby (`cooking`, `working_at_desk`, `watching_tv`, `dining_talking`, `entering_exiting`).
3. **Wyliczenie globalnego trybu społecznego (`APARTMENT_SOCIAL_MODE`):** Każda zmiana liczby lub ról osób w całym mieszkaniu w czasie `< 200 ms` aktualizuje globalny tryb (`SOLO_PRZEMEK`, `SOLO_MARTA`, `FAMILY` lub `GUESTS`).

#### Krok 2: Brzegowa filtracja mowy w mieszkaniu (`Edge VAD + AEC + openWakeWord`) oraz arbitraż i budowa pamięci L1/L2
1. **Filtracja mowy jeszcze w mieszkaniu (`Wyse J4105` / `Xiaomi Pad 7` — narzut `< 5 ms`):**
   * **Acoustic Echo Cancellation (AEC):** Węzły w mieszkaniu odejmują od sygnału mikrofonowego bieżący strumień audio odtwarzany przez głośniki Alfreda oraz amplituner Denon/TV, zapobiegając zapętlaniu własnych wypowiedzi.
   * **Silero VAD (Voice Activity Detection):** Cisza, szum okapu/zmywarki oraz dźwięki tła są odrzucane lokalnie w mieszkaniu — przez VPN na Politechnikę przesyłane są wyłącznie pakiety zawierające aktywną mowę ludzką.
   * **Lokalny Pre-Filter słowa wybudzającego (`openWakeWord` `< 15 ms`):** Węzeł w mieszkaniu wykrywa hasło *„Alfred”* w locie, zanim jeszcze użytkownik skończy zdanie. Jeśli padło *„Alfred”*, pakiet audio otrzymuje flagę `PRIORITY_WAKE=True` i omija kolejki tła.
2. **Arbitraż mikrofonów (okno 300 ms):** Jeśli dwa mikrofony w strefie otwartej (np. `Xiaomi Pad 7` i `Alexa RTV`) odbiorą ten sam głos, kolejka w **Redis (okno 300 ms)** wybiera pojedynczy węzeł wygrywający (na podstawie detekcji twarzy przy tablecie, pozycji mówcy $(x, y)$ i poziomu SNR), a drugi strumień wycisza.
3. **Lokalna transkrypcja strumieniowa i powiązanie mówcy (`whisper.cpp` + `ECAPA-TDNN`):** Karta **RX 5500 XT (Vulkan)** transkrybuje mowę strumieniowo na tekst polski (`whisper.cpp`, ~1,8 GB VRAM), a moduł `ECAPA-TDNN` (CPU) dopasowuje barwę głosu do bazy `biometric_profiles` i łączy ją ze współrzędnymi $(x, y)$ w strefie mikrofonu (*Speaker-to-Location Binding*).
4. **Zapis do L1 i przyrostowa kompresja L2 (pętla tła co 15–30 s):**
   * Każda wypowiedź trafia do gorącego bufora **L1 (`Redis`, okno 5 min)** wraz z metadanymi: `[19:42] Przemek (stół jadalny, rozmawia): ...` lub `[19:43] Gość Tomek (stół jadalny, rozmawia): ...`.
   * W tle lokalny model **Qwen 3B/4B** (`llama.cpp` na RX 5500 XT, ~2,0 GB VRAM) przyrostowo aktualizuje kroczące streszczenie bieżącej dyskusji **L2 (`PostgreSQL`, ~400 tokenów)** oraz sprawdza, czy nie zaszła przesłanka do wysłania cichej podpowiedzi **Silent Wingman** na zegarek Przemka lub Marty.
   * **Ważne:** Na tym etapie **żadne dane z rozmowy nie opuszczają serwerowni na Politechnice** (`STRICT_LOCAL`).

#### Krok 3: Wywołanie głosowe Alfreda i bramka autoryzacji (`Resident-Only Wake Gate`)
1. **Detekcja hasła wybudzającego (*„Alfred...”*):** Gdy pakiet posiada flagę `PRIORITY_WAKE=True` (lub w transkrypcji padnie *„Alfred”*), orkiestrator sprawdza zidentyfikowanego mówcę z Kroku 2.
2. **Weryfikacja uprawnień mówcy:**
   * Jeśli mówcą jest **`guest:*`** lub **`resident:child`** → **ODRZUĆ** (brak reakcji, rozmowa toczy się dalej w buforze L1/L2).
   * Jeśli mówcą jest **`resident:przemek`** lub **`resident:marta`** → **AKCEPTUJ** i natychmiast uruchom ścieżkę odpowiedzi.

#### Krok 4: Natychmiastowa reakcja lokalna (`0 ms`) + Lokalna bramka prywatności (`Qwen`)
1. **Natychmiastowa reakcja akustyczna w mieszkaniu (`0 ms` po zakończeniu zdania):**
   * Jeśli wypowiedź to złożone pytanie lub element rozmowy → węzeł głosowy w strefie mówcy (`Xiaomi Pad 7`, `Wyse J4105`, strefa RTV lub sypialnia) natychmiast odtwarza z lokalnego bufora RAM krótki mikro-filler (*„Już sprawdzam...”* / *„Sekundkę...”*).
   * Jeśli wypowiedź wygląda na prostą, pojedynczą komendę sterowania domem bez wcześniejszej wymiany zdań z Alfredem → węzeł wstrzymuje filler, czekając na wykonanie akcji przez HA MCP, aby odegrać czysty dżingiel potwierdzający (`confirm_chime.wav`).
2. **Przygotowanie kontekstu i sanityzacja (`Qwen 3B/4B` < 200 ms):**
   * `brain_loader.py` ładuje z `/opt/alfred/brain/` wyłącznie pliki i sekcje dozwolone dla aktualnego globalnego trybu `APARTMENT_SOCIAL_MODE` (np. w trybie `GUESTS` lub `FAMILY` fizycznie blokuje `05_PRIVATE_PRZEMEK.md` i `06_PRIVATE_MARTA.md`).
   * Lokalny `Qwen` (z przypiętym w KV-cache blokiem reguł prywatności) oczyszcza bieżące zapytanie oraz stan **L1 + L2** ze zbędnych danych wrażliwych i buduje zwięzły pakiet kontekstowy (~450 tokenów) zawierający: kto wywołał Alfreda, kto i gdzie jest w mieszkaniu, co robią obecne osoby, czy trwa aktywna wymiana zdań (`is_active_dialogue`) oraz o czym toczyła się rozmowa.

#### Krok 5: Rozumowanie chmurowe, Mediator / Fact-Checker, Potwierdzenia i Pętla Narzędziowa (`Gemini API`)
1. **Wywołanie `Gemini` (`gemini-2.5-flash` / `gemini-2.5-pro`):** Model otrzymuje zanonimizowany kontekst oraz zestaw dozwolonych narzędzi (w trybie `GUESTS` narzędzia `search_memory_l3` oraz `query_messages_db` są całkowicie odłączone).
2. **Tryb Mediatora / Fact-Checkera:** Jeśli Przemek lub Marta poprosił o rozstrzygnięcie sporu lub opinię w dyskusji (*„Alfred, kto ma rację?”*, *„Co sądzisz?”*), Gemini analizuje argumenty obu stron zapisane w **L1 + L2**, w razie potrzeby weryfikuje fakty przez wyszukiwarkę internetową lub dozwolone narzędzia, a następnie formułuje obiektywną, taktowną odpowiedź odnoszącą się bezpośrednio do rozmówców po imieniu.
3. **Wykonanie akcji domowych (`HA MCP` + `SafetyPolicy`) oraz wybór formy potwierdzenia:**
   * Gemini wywołuje narzędzie `ha_mcp_call`, które przechodzi przez twardy filtr bezpieczeństwa (blokujący rozbrojenie alarmu PLC i otwarcie zamka Nuki) i wykonuje akcję na QNAP-ie.
   * **Decyzja o potwierdzeniu akcji:**
     * Gdy polecenie było **prostą, pojedynczą komendą wykonawczą** (`is_simple_one_shot_command = True` i `is_active_dialogue = False`) i zakończyło się sukcesem → Gemini zwraca specjalny token sterujący `[CHIME_CONFIRM]`, dzięki czemu węzeł w mieszkaniu odtwarza wyłącznie krótki, przyjemny **dżingiel potwierdzający (`confirm_chime.wav`)** bez wypowiadania słów.
     * Gdy polecenie padło **w trakcie wymiany zdań z Alfredem** (`is_active_dialogue = True`) lub było częścią bardziej złożonego pytania → Gemini odpowiada naturalnym, krótkim potwierdzeniem mówionym (np. *„Zrobione.”*, *„Już przygaszam.”*).
4. **Ocena dygresji proaktywnej (*Tactful By-the-Way*):** Przed zakończeniem generowania odpowiedzi Gemini sprawdza, czy w dozwolonym kontekście (kalendarz, zadania, ustalenia) istnieje ważna sprawa:
   * powiązana tematycznie z bieżącą rozmową, **ORAZ**
   * dotycząca **wszystkich osób aktualnie widocznych w `present_people`** (wszystkich obecnych domowników i obecnych gości). Jeśli oba warunki są spełnione, dopisuje krótkie zdanie zaczynające się od *„A tak przy okazji...”*.

#### Krok 6: Dwutorowy streaming odpowiedzi „od ogółu do szczegółu” (`ElevenLabs Flash v2.5 WS` + `Signal`)
1. **Strumieniowanie od ogółu do szczegółu (`Time-to-First-Speech < 0,6 s`):**
   * Gemini generuje wypowiedź zgodnie z zasadą **Progressive Elaboration**: **Zdanie 1** zawiera krótką, bezpośrednią konkluzję (6–10 słów), a **Zdanie 2–3** rozwija szczegóły.
   * Bufor strumieniowy w Pythonie przechwytuje pierwsze kilka słów z `generate_content_stream` **natychmiast po pierwszym znaku interpunkcyjnym** (`.` / `,` / `—`) i wypycha je otwartym WebSocketem do **ElevenLabs Flash v2.5** (`~75 ms` latencji).
   * Głośnik w strefie mówcy zaczyna odtwarzać Zdanie 1 w czasie, gdy Gemini i ElevenLabs w tle generują i doklejają bezszwowo Zdanie 2–3.
2. **Obsługa dżingla (`[CHIME_CONFIRM]`):** Jeśli strumień zawiera token `[CHIME_CONFIRM]`, orkiestrator pomija połączenie z ElevenLabs i wyzwala lokalne odtworzenie `confirm_chime.wav` z bufora RAM węzła w mieszkaniu (opóźnienie `< 20 ms`).
3. **Strumień tekstowy (`---SIGNAL---`):** Jeśli odpowiedź zawiera szczegóły (linki, tabele, rozbudowane zestawienie faktów), Gemini oddziela je znacznikiem `---SIGNAL---`. Orkiestrator zamyka strumień audio po części mówionej, a część tekstową wysyła bezgłośnie na **Signal (`Note to Self`)** osoby, która wywołała Alfreda.

### 3.3. Szczegółowy opis pozostałych podsystemów

#### A. Podział zadań na serwerach w serwerowni na Politechnice
* **`VM-AI-Context` (Supermicro 2x Xeon + 512 GB RAM + RX 5500 XT 4 GB):**
  * **GPU (`RX 5500 XT`, Vulkan):** `whisper.cpp` (~1,8 GB VRAM) + `llama.cpp` z `Qwen 3B/4B` `Q4_K_M` (~2,0 GB VRAM) z włączonym **Prefix Cachingiem** dla reguł prywatności.
  * **CPU (`80 wątków`):** Silnik `Multi-Entity Tracker` (`YOLO-Pose` + homografia 2D + `FaceID` + `ECAPA-TDNN`), bazy `PostgreSQL` i `Redis`, główny orkiestrator FastAPI/asyncio.
* **Serwer pomocniczy `Athlon II X4` (12 GB RAM):**
  * Izolowany host kontenerów komunikacyjnych: `signal-cli-rest-api` (*Linked Device*), mostek **WhatsApp (Read-Only)** oraz mostek **Facebook Messenger (Read-Only)**. Wszystkie wiadomości trafiają do `PostgreSQL` na `VM-AI-Context`, a mostki WhatsApp/Messenger mają twardo zablokowaną metodę wysyłki.

#### B. Wielopoziomowa pamięć sesyjna (L1–L3) i partycjonowana baza wiedzy `.md`
* **L1 (`Redis` — gorące okno 5 min):** Surowy przebieg rozmowy z oznaczeniem mówcy i strefy + żywa mapa obiektów `TrackedPerson` + flaga aktywnego dialogu z Alfredem (`alfred:dialogue:active` z TTL 15 s). Dostępne we wszystkich trybach (w tym `GUESTS`).
* **L2 (`PostgreSQL` — kroczący stan sesji ~400 tokenów):** Przyrostowo aktualizowane streszczenie bieżącej dyskusji (podstawa pracy Alfreda jako mediatora/fact-checkera oraz źródło kontekstu dla *Silent Wingman*). Dostępne we wszystkich trybach (w tym `GUESTS`).
* **L3 (`PostgreSQL` + `FTS5/BM25`):** Długoterminowa baza faktów (`HOUSEHOLD`, `PRIVATE:przemek`, `PRIVATE:marta`), rejestr znanych gości (`known_guests`) oraz zindeksowane archiwum **Signal, WhatsApp, Messenger**. **Całkowicie zablokowane w trybie `GUESTS`.**
* **Pliki Markdown (`/opt/alfred/brain/`, wersjonowane w `git`):**
  * `00_IDENTITY_AND_VOICE.md` (~450 tok.) — persona, reguła *Progressive Elaboration* (od ogółu do szczegółu), reguły użycia dżingla `[CHIME_CONFIRM]` vs potwierdzenia słownego *„Zrobione”*, reguły mediatora/fact-checkera, zasady dygresji proaktywnych oraz warianty zachowania dla trybów `SOLO`, `FAMILY`, `GUESTS` (ładowana wyłącznie sekcja aktywnego trybu).
  * `01_PRIVACY_AND_MODES.md` (~350 tok.) — reguły `STRICT_LOCAL`, `EYES_ONLY`, macierz uprawnień L1/L2/L3, blokady sprzętowe (PLC alarm disarm, Nuki unlock) oraz reguły wyzwalania *Silent Wingman*.
  * `02_HOUSEHOLD_PROFILE.md` (~450 tok.) — profil domowników (Przemek, Marta, 3-letnie dziecko), rejestr znanych gości (`known_guests`) oraz topologia mieszkania na ul. Bocznej i piwnicy.
  * `03_RECURRING_AND_SEASONAL.md` (~500 tok.) — przeglądy aut, ubezpieczenia, serwis kotła Viessmann i klimatyzacji AUX (ładowane rano do briefu lub na zapytanie).
  * `04_ACTIVE_TASKS.md` (~300–600 tok.) — wspólne zadania domowe i listy spraw.
  * `05_PRIVATE_PRZEMEK.md` (~300–800 tok.) — sejf osobisty Przemka; **fizycznie nieładowany**, gdy globalny tryb != `SOLO_PRZEMEK`.
  * `06_PRIVATE_MARTA.md` (~300–800 tok.) — szablon sejfu osobistego Marty; **fizycznie nieładowany**, gdy globalny tryb != `SOLO_MARTA`.
  * *Cotygodniowa konserwacja (`cron` niedziela 03:00):* Archiwizuje odhaczone zadania `[x]` do `archive/` i wykonuje `git commit`, utrzymując aktywne pliki w limicie 20–40 linijek.

#### C. Strefy mieszkania, tablet przy wejściu i automatyka budynkowa
* **Węzły brzegowe audio w mieszkaniu (`Wyse J4105` & `Xiaomi Pad 7`):**
  * Uruchamiają lekki proces brzegowy (`edge_audio_daemon`): `Silero VAD` + `AEC` + `openWakeWord` + lokalny bufor RAM (`fillers/*.wav` oraz `confirm_chime.wav`), zapewniający zerowe opóźnienie startu reakcji oraz czystą transmisję mowy po VPN.
* **Tablet przy drzwiach wejściowych (`Xiaomi Pad 7` — Kiosk Mode, Audio & Face-Gated UI):**
  * Zamontowany obok domofonu **Aco INS-UP 720**. Działa na **Fully Kiosk Browser** + **Home Assistant Assist Satellite** (4 mikrofony + 4 głośniki).
  * **Warunkowy widok prywatny (*Face-Gated Tablet UI*):** Nawet w trybie `FAMILY` lub `GUESTS`, gdy **Przemek** lub **Marta** podejdzie sam przed ekran tabletu (brak osób trzecich w kadrze za jego plecami), przednia kamera IP rozpoznaje domownika i odblokowuje jego spersonalizowany układ panelu sterowania i prywatny kalendarz na czas patrzenia w ekran (timeout 3 s po odejściu).
* **Ekrany pasywne (`E1001`, `E1002`, `Ulanzi TC001`):**
  * `E1001` (wejście) i `Ulanzi TC001` (salon): wyłącznie dane `HOUSEHOLD` / `NEUTRAL_PUBLIC`.
  * `E1002` (biuro): kontekst pracy Przemka (aktywny wyłącznie w trybie `SOLO_PRZEMEK`).
* **Automatyka (Schowek + Piwnica):**
  * **Oświetlenie i kino:** Główna logika świateł na **Kincony T16M** (we współpracy z **PLC**), kinkiety **Philips Hue RGB** w biurze, winda projektora i ekran w salonie.
  * **Alarm i dostęp:** Uzbrajanie alarmu na **PLC (Modbus RTU/TCP)** oraz zamykanie **Nuki** dozwolone; rozbrajanie PLC i otwieranie Nuki zablokowane w kodzie MCP.
  * **Kotłownia (Piwnica):** Kocioł **Viessmann**, zasobnik CWU, zawory podłogówki przez **Kincony KC868-A16v3** oraz liczniki prądu (3 fazy), gazu i wody.
* **Powiadomienia *Silent Wingman* (Apple Watch Przemka + Garmin Venu 3S Marty):**
  * Router powiadomień `notify_wingman(user_id, title, body, priority)` dostarcza dyskretne wskazówki na nadgarstek niezależnie od trybu w mieszkaniu:
    * `przemek` → **Apple Watch** (`notify.mobile_app_iphone_przemek`).
    * `marta` → **Garmin Venu 3S** (`notify.mobile_app_iphone_marta` przez powiadomienia iOS).

---

## 4. Schemat Danych i Kontrakty Narzędziowe (Specyfikacja dla Agenta)

### 4.1. Struktury stanu w `Redis` (Pamięć L1, śledzenie i arbitraż)
* `apartment:social_mode` (`STRING`): Aktualny globalny tryb mieszkania (`SOLO_PRZEMEK` | `SOLO_MARTA` | `FAMILY` | `GUESTS`).
* `apartment:entities` (`HASH` -> JSON): Aktywne obiekty `TrackedPerson` z kluczami `entity_id`, `role` (`resident` | `guest`), `display_name`, `zone`, `coords_xy`, `activity`, `confidence`, `last_seen_ts`, `is_speaking`.
* `memory:l1:stream` (`STREAM` / `LIST` z TTL 300 s): Ostatnie 30 wypowiedzi z metadanymi `{ts, speaker_id, speaker_name, zone, text}`.
* `alfred:dialogue:active` (`STRING` z TTL 15 s): Znacznik aktywnej wymiany zdań z Alfredem (steruje wyborem między dżinglem `[CHIME_CONFIRM]` a mówionym potwierdzeniem *„Zrobione”*).
* `audio:arbitration:<utterance_hash>` (`HASH` z TTL 300 ms): Bufor wyboru zwycięskiego węzła mikrofonowego (`tablet_entrance`, `alexa_rtv`, `wyse_office`, `alexa_bedroom`) wg wzoru: `score = face_at_screen * 100 + spatial_proximity * 50 + snr_db`.
* `wingman:cooldown:<user_id>` (`STRING` z TTL 180 s): Blokada anty-spamowa dla powiadomień na zegarek Przemka i Marty.

### 4.2. Schemat tabel w `PostgreSQL` (`VM-AI-Context`)
* `users`: `(user_id PK, display_name, role, notify_service, private_vault_file)` — wpisy dla `przemek` i `marta`.
* `known_guests`: `(guest_id PK, display_name, relation, notes, first_seen_at, last_seen_at)`.
* `biometric_profiles`: `(profile_id PK, subject_id, subject_type ['resident'|'guest'], face_embedding VECTOR(512), voice_embedding VECTOR(192), updated_at)`.
* `memory_l2`: `(session_id PK, updated_at, active_topic, participants JSONB, rolling_summary TEXT)` — kroczący stan bieżącej dyskusji (~400 tokenów), bezpieczny dla trybu `GUESTS`.
* `memory_l3`: `(fact_id PK, visibility_scope ['HOUSEHOLD'|'PRIVATE:przemek'|'PRIVATE:marta'], owner_id, category, content TEXT, search_tsv TSVECTOR, created_at)` — indeksowane `GIN` (FTS5/BM25).
* `messages_archive`: `(msg_id PK, platform ['signal'|'whatsapp'|'messenger'], chat_id, chat_name, is_group BOOLEAN, sender_name, owner_user_id, visibility_scope, content TEXT, search_tsv TSVECTOR, sent_at)`.

### 4.3. Kontrakty narzędziowe dla `Gemini` (`Function Calling`)

| Nazwa narzędzia | Parametry wejściowe | Dostępność w trybach | Walidacja i polityka bezpieczeństwa (`SafetyPolicy`) |
| :--- | :--- | :--- | :--- |
| `ha_mcp_call` | `domain`, `service`, `entity_id`, `data` | Wszystkie (`SOLO`, `FAMILY`, `GUESTS`) | **Hard Block:** Zwraca `SecurityViolationError` dla `alarm_control_panel.alarm_disarm` oraz `lock.unlock` / `lock.open` (Nuki). |
| `search_memory_l3` | `query`, `limit=5` | Tylko `SOLO_*` oraz `FAMILY` | **Niedostępne w `GUESTS`.** W `FAMILY` wymusza filtr `visibility_scope = 'HOUSEHOLD'`. |
| `query_messages_db` | `query`, `platform`, `chat_name`, `days_back=7` | Tylko `SOLO_*` oraz `FAMILY` | **Niedostępne w `GUESTS`.** Odczyt z `messages_archive` (`signal`, `whatsapp`, `messenger`) z zachowaniem `visibility_scope`. |
| `send_signal_message` | `recipient`, `text`, `confirmed_by_voice` | Tylko `SOLO_*` oraz `FAMILY` | Autonomicznie wyłącznie `recipient = 'note_to_self'`. Dla małżonka wymaga `confirmed_by_voice = True`. Inni odbiorcy zablokowani (*Read-Only*). |
| `manage_guest_profile` | `action ['register'|'update']`, `unknown_entity_id`, `name`, `relation` | Wszystkie (wywołane przez Przemka/Martę) | Wiąże bieżący embedding twarzy/głosu obiektu `guest:unknown_*` z imieniem w `known_guests` i `biometric_profiles`. |
| `get_calendar_events` | `user_id`, `date_from`, `date_to` | Wszystkie (z filtrem zakresu) | W trybie `GUESTS` zwraca wyłącznie wydarzenia oznaczone jako wspólne dla wszystkich obecnych (`present_people`). |
| `get_utility_meters` | `meter_type ['power_3phase'|'gas'|'water'|'all']` | Tylko `SOLO_*` oraz `FAMILY` | Odczyt liczników z QNAP/HA (rozdzielnia 3-fazowa w schowku + gazomierz/wodomierz z piwnicy). |

---

## 5. Plan Wdrożenia (Kolejność prac dla Agenta Budującego)

1. **Moduł 1: Baza wiedzy `.md`, strażnik prywatności i autoryzacja wywołań (`brain_loader.py` & `safety_policy.py`):**
   * Inicjalizacja repozytorium `/opt/alfred/brain/` z plikami `00`–`06` `.md` (w tym reguły *Progressive Elaboration* oraz tokenu `[CHIME_CONFIRM]`), twarda bramka `EYES_ONLY` (osobna dla Przemka i Marty), reguła **Resident-Only Wake Authorization** (odrzucanie wywołań głosowych gości), dostęp do L1/L2 w trybie `GUESTS`, walidator dygresji proaktywnych (*All-Present Audience Rule*) oraz biała lista usług HA MCP (blokada rozbrajania PLC i otwierania Nuki).
2. **Moduł 2: Infrastruktura kontenerowa na Politechnice (`VM-AI-Context` + `Athlon II X4`):**
   * Konfiguracja `PostgreSQL` (`users`, `known_guests`, `biometric_profiles`, `memory_l2`, `memory_l3`, `messages_archive` dla `signal` / `whatsapp` / `messenger`) oraz `Redis` (`L1`, mapa `apartment:entities`, znacznik `alfred:dialogue:active`, arbitraż audio 300 ms, cooldowny *Silent Wingman*).
   * Konfiguracja na serwerze `Athlon II X4` (12 GB RAM) kontenerów `signal-cli-rest-api` (*Linked Device*) oraz mostków **WhatsApp** i **Facebook Messenger** wymuszających tryb **Read-Only**.
3. **Moduł 3: Lokalny pipeline AI, `Multi-Entity Tracker` i silnik *Silent Wingman* (`RX 5500 XT` + `2x Xeon`):**
   * Skonfigurowanie strumieniowego `whisper.cpp` i `llama.cpp` (`Qwen 3B/4B` z Prefix Cachingiem) na `RX 5500 XT`, implementacja `local_qwen.py` (klasyfikator `HOUSEHOLD` vs `PRIVATE:<user_id>`, sanityzator promptów, przyrostowy kompresor L2 oraz asynchroniczny analizator *Silent Wingman* dla Przemka i Marty).
   * Implementacja na CPU silnika `Multi-Entity Tracker` (`YOLO-Pose` + homografia 2D + `FaceID` + `ECAPA-TDNN` + `Speaker-to-Location Binding`).
4. **Moduł 4: Orkiestrator strumieniowy (`Gemini Stream -> ElevenLabs Flash v2.5 WS + Chime + Signal + Wingman`):**
   * Pętla narzędziowa Google GenAI SDK spięta z **Home Assistant MCP na QNAP**, obsługa strumieniowania „od ogółu do szczegółu” z wypychaniem po pierwszym znaku interpunkcyjnym, obsługa `[CHIME_CONFIRM]` vs potwierdzenia słownego w aktywnym dialogu, logika Mediatora/Fact-Checkera (L1+L2), generator kontekstowych dygresji proaktywnych, obsługa znacznika `---SIGNAL---` oraz symetryczny router powiadomień `notify_wingman` (Apple Watch Przemka + Garmin Venu 3S Marty).
5. **Moduł 5: Integracja ze strefami mieszkania i brzegiem (`Wyse J4105`, `Xiaomi Pad 7`, `Aco INS-UP 720`, `Kincony/PLC`, `mmWave`):**
   * Demon brzegowy audio na `Wyse J4105` (`Silero VAD` + `AEC` + `openWakeWord` + bufor RAM dla fillerów i `confirm_chime.wav`), integracja **Xiaomi Pad 7** (*Fully Kiosk Browser* + *HA Assist Satellite* + *Face-Gated Tablet UI* dla patrzącego domownika + arbitraż audio względem Alexy RTV), obsługa zdarzeń domofonu **Aco INS-UP 720** oraz interfejs w `Multi-Entity Tracker` gotowy na wpięcie radarów obecności mmWave.
