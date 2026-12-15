# DESIGN DOCUMENT: ALFRED — Hybrydowy, Prywatny Asystent Domowy (Concierge / Majordomus)

**Wersja dokumentu:** 2.8 (Pełna, jednolita specyfikacja w Markdown: Wymagania, Sprzęt, Topologia, Pełny Pipeline End-to-End z Edge VAD/AEC, `openWakeWord`, *Progressive Elaboration*, Potwierdzeniami Dźwiękowymi/Słownymi, Podsystemami, Bazami Danych, Kontraktami Narzędziowymi i Planem Wdrożenia)  
**Data:** 2026-12-14  
**Lokalizacja mieszkania:** Wrocław, ul. Boczna (Krzyki), ~94 m² + kotłownia w piwnicy  
**Lokalizacja serwerowni:** Serwerownia na Politechnice Wrocławskiej (połączenie VPN Site-to-Site z mieszkaniem)  
**Język interakcji:** Polski (`pl-PL`)  

---

## 1. Wymagania Biznesowe i Funkcjonalne

### 1.1. Cel systemu, persona, domownicy i goście
* **Rola systemu:** Alfred — inteligentny, taktowny, proaktywny i dyskretny majordomus/concierge domowy dla **Przemka** i **Marty** (oraz ich 3-letniego syna **Romka**).
* **Zasada równoważności profili (*Multi-User Symmetric Privacy*):**
  * System projektujemy od początku w architekturze **symetrycznej dla obu dorosłych domowników** (Przemek oraz Marta).
  * Każdy dorosły domownik posiada własną przestrzeń prywatną (*Sejf Osobisty*), własne kanały komunikacji tekstowej, własne powiadomienia dyskretne (*Silent Wingman*), własny układ dashboardu na tablecie oraz własną identyfikację głosową, wizyjną i przestrzenną.
  * W etapie 1 uruchamiamy pełny profil dla Przemka, ale baza danych, pliki `.md` oraz router powiadomień muszą być sparametryzowane pod `user_id` (`przemek` / `marta`), aby dodanie profilu Marty było kwestią konfiguracji, a nie przepisywania kodu.
* **Kategorie osób:** Alfred rozróżnia **Domowników** (Przemek, Marta, Romek), **Rodzinę**, **Gości** i **Obcych** (np. kurier, fachowiec, każda osoba nierozpoznana). Niezależnie od kategorii osoba może być **Dzieckiem** (Romek, a także dzieci rodziny i gości). Zasady dla kategorii — pkt 1.6.
* **Wyłączność wywoływania głosowego (*Resident-Only Wake Authorization*):**
  * **Głosowo wywołać Alfreda (hasłem *„Alfred...”*) mogą wyłącznie Przemek lub Marta.**
  * Każde wykrycie słowa wybudzającego jest natychmiast weryfikowane przez bramkę tożsamości (`ECAPA-TDNN` + powiązanie mówcy ze śledzoną osobą `TrackedPerson`, pkt 1.6).
  * Jeśli hasło *„Alfred”* wypowie ktokolwiek inny (Romek lub inne dziecko, członek rodziny, gość, osoba obca) albo padnie ono z telewizora, system **ignoruje wywołanie** (brak reakcji głosowej i brak odtwarzania fillera/dżingla). Dopiero po wywołaniu przez Przemka lub Martę Alfred wchodzi w interakcję i może zwracać się bezpośrednio również do pozostałych obecnych.
* **Śledzenie wszystkich osób w mieszkaniu (*Unified Multi-Entity Tracking*):**
  * Każda osoba przebywająca w mieszkaniu — domownicy, rodzina, goście i osoby obce — jest śledzona **na bieżąco** jako obiekt `TrackedPerson`. Czujniki mmWave w każdym pomieszczeniu prowadzą ślad pozycji każdej osoby, a kamery i głos przypisują do tego śladu tożsamość (*sticky identity*). Szczegóły — pkt 1.6. Każdy obiekt zawiera:
    1. **Tożsamość i kategorię (`identity`, `category`):** `resident:przemek`, `resident:marta`, `resident:romek`, `family:<id>:<imię>`, `guest:<id>:<imię>` (z lokalnego rejestru osób) lub `stranger:<nr>` (osoba obca lub nierozpoznana); do tego flaga `is_child` i pewność identyfikacji (`identity_confidence`).
    2. **Lokalizacja (`zone` & `coords_xy`):** Strefa (`przedpokoj_wejscie`, `korytarz`, `salon_rtv`, `stol_jadalny`, `aneks_kuchenny`, `balkon`, `lazienka`, `schowek`, `pokoj_dziecka`, `biuro`, `sypialnia`) oraz współrzędne $(x, y)$ na rzucie mieszkania (pkt 2.2). W łazience zapisywana jest tylko strefa, bez pozycji.
    3. **Aktualna czynność (`activity`):** Wyznaczana lokalnie z pozy ciała (`YOLO-Pose`), strefy i stanu urządzeń HA (np. `cooking`, `working_at_desk`, `watching_tv`, `dining_talking`, `entering_exiting`).
    4. **Kto aktualnie mówi (`active_speaker`):** Powiązanie każdej wypowiedzi z osobą mówiącą (**Speaker-to-Location Binding**) poprzez fuzję biometrii głosu (`ECAPA-TDNN`), mikrofonu kierunkowego aktywnego węzła oraz pozycji $(x, y)$.
* **Rola Mediatora i Fact-Checkera w dyskusjach:**
  * Alfred prowadzi ciągły, lokalny nasłuch kontekstowy rozmów w mieszkaniu (zapisywany wyłącznie lokalnie w buforach L1/L2 na serwerze na Politechnice).
  * Kiedy w trakcie ożywionej dyskusji (między Przemkiem a Martą lub przy stole z gośćmi) Przemek lub Marta wywoła Alfreda (np. *„Alfred, kto ma rację?”*, *„Alfred, co Ty o tym sądzisz?”*, *„Alfred, sprawdź jak to było”*), Alfred:
    1. Wykorzystuje przebieg bieżącej rozmowy: wie, o czym była mowa przez ostatnie minuty i jakie stanowiska zajęli rozmówcy. Stanowiska stron syntetyzuje lokalnie w tle (**L2**); do chmury trafia wyłącznie ta synteza, nigdy surowa transkrypcja z **L1** (pkt 1.2).
    2. Zachowuje się jak **taktowny mediator i bezstronny fact-checker**: weryfikuje fakty (z wyszukiwarki, kalendarza lub — w zakresie dozwolonym na głos w bieżącym trybie mieszkania — z pamięci L3 i archiwum wiadomości), porządkuje argumenty obu stron i udziela zwięzłej, dyplomatycznej odpowiedzi bez faworyzowania żadnego z rozmówców.
* **Kontekstowa dygresja proaktywna (*Tactful By-the-Way*):**
  * Po udzieleniu odpowiedzi na wywołanie Przemka lub Marty, Alfred może opcjonalnie dodać na końcu jedno krótkie zdanie proaktywne (np. *„A tak przy okazji, skoro wspominacie o piątku — pamiętajcie o wspólnym wyjściu na kolację o 19:00”*).
  * **Dwa twarde warunki bezpieczeństwa dla dygresji:**
    1. **Warunek wspólnego audytorium (*All-Present Audience Rule*):** Temat dygresji musi dotyczyć i być w pełni jawny dla **wszystkich osób aktualnie obecnych w mieszkaniu** (`present_people`). Jeśli w domu są goście (np. Tomek i Kasia), dygresja może dotyczyć wyłącznie sprawy wspólnej dla domowników **i** tych konkretnych gości (np. wspólnego wyjścia z nimi lub neutralnej sprawy logistycznej).
    2. **Warunek powiązania tematycznego (*Topical Relevance*):** Dygresja musi logicznie nawiązywać do bieżącego wątku rozmowy (brak losowych wtrąceń nie na temat).
* **Styl komunikacji, szybkość reakcji i potwierdzenia (*Progressive Elaboration* & *Earcons*):**
  * **Mówienie „od ogółu do szczegółu” (*Progressive Elaboration*):** Każda wypowiedź głosowa jest budowana od krótkiej konkluzji w **Zdaniu 1** (6–10 słów — np. *„Tak, w piątek wieczorem macie wolne.”*), po którym następują **1–2 zdania rozwinięcia** (np. *„Ostatni wpis w kalendarzu Marty kończy się o siedemnastej.”*). Dzięki temu pierwszy fragment tekstu trafia do syntezy **ElevenLabs Flash v2.5 WS** natychmiast po pierwszym znaku interpunkcyjnym, skracając czas do pierwszego słowa (**TTFS**, liczony od pierwszego fragmentu tekstu z Gemini) poniżej `0,6 s`. Cele opóźnień dla całej ścieżki — pkt 1.9.
  * **Potwierdzenia prostych poleceń (Dżingiel / Earcon vs Słowo):**
    * **Pojedyncze, proste polecenia wykonawcze (*One-Shot Action* — brak otwartej wymiany zdań):** Gdy Przemek lub Marta wydaje izolowaną komendę automatyki (np. *„Alfred, zgaś światło w kuchni”*, *„Alfred, opuść ekran”*, *„Alfred, zamknij drzwi”*) i w ciągu ostatnich 15 sekund nie toczyła się bezpośrednia rozmowa z Alfredem, Alfred po wykonaniu akcji może odpowiedzieć wyłącznie krótkim, dyskretnym **dźwiękiem potwierdzającym (dżingiel / earcon `confirm_chime.wav`)** z lokalnego bufora RAM — bez zbędnego gadania (chyba że akcja się nie powiodła lub wymaga wyjaśnienia).
    * **Aktywna wymiana zdań z Alfredem (*Active Dialogue Turn*):** Gdy trwa wieloturowa rozmowa/wymiana z Alfredem (np. *„Alfred, przygaś tutaj... a jeszcze wyłącz telewizor”*), Alfred rezygnuje z samego dżingla i potwierdza naturalnym, krótkim zwrotem mówionym (np. *„Zrobione.”*, *„Już wyłączam.”*, *„Załatwione.”*).
  * **Kanał tekstowy (Signal + Smartwatch):** Szczegółowe raporty, porównania, linki, podsumowania wątków grupowych, szkice wiadomości oraz dyskretne podpowiedzi (*Silent Wingman*). Zero czytania linków, tabel ani długich list na głos.

### 1.2. Wymagania prywatności, izolacji i bezpieczeństwa (`STRICT_LOCAL` & `EYES_ONLY`)
1. **Co nigdy nie opuszcza infrastruktury lokalnej / VPN (`STRICT_LOCAL`):**
   * surowy dźwięk z mikrofonów i obraz z kamer,
   * **surowe transkrypcje rozmów** — bufor L1 i każdy dosłowny zapis wypowiedzi,
   * **surowa treść wiadomości** (Signal, WhatsApp, Facebook Messenger),
   * dane biometryczne i identyfikacyjne wszystkich osób: wektory twarzy, głosu, sylwetki i wyglądu,
   * surowa telemetria śledzenia (pozycje $(x, y)$ z kamer i czujników mmWave),
   * kody dostępu i hasła (alarm, Nuki, konta).
2. **Co może trafić do chmury (Gemini, ElevenLabs, powiadomienia push):**
   * informacje **zsyntetyzowane**: streszczenia, wyciągnięte fakty, stanowiska rozmówców, odpowiedzi;
   * treść polecenia, które Przemek lub Marta skierowali bezpośrednio do Alfreda.
   * Syntezę surowych danych wykonują lokalne modele na Newtonie, w tle (pkt 1.8); chmura dostaje wyłącznie wynik syntezy.
   * **Kontrola na wyjściu:** każde zapytanie do chmury przechodzi przez deterministyczny filtr, który blokuje dosłowne fragmenty transkrypcji L1 i wiadomości (np. ciągi co najmniej 8 kolejnych słów zgodnych ze źródłem, z wyjątkiem bieżącego polecenia) oraz kody dostępu. Każde wywołanie trafia do dziennika wysyłek (czas, model, cel, rozmiar).
3. **Kanały publiczne i prywatne:**
   * Ograniczenia trybów mieszkania (pkt 4) dotyczą wyłącznie **kanałów publicznych**: głosu w mieszkaniu, wyświetlaczy E-ink `E1001` i `E1002`, matrycy `Ulanzi TC001` oraz tabletu, przed którym nie rozpoznano domownika.
   * **Kanały prywatne** — zegarek (*Silent Wingman*), Signal 1:1 / *Note to Self* i tablet z rozpoznaną twarzą domownika (pkt 5) — zawsze mogą przekazać odbiorcy dane `HOUSEHOLD` i jego własny sejf, niezależnie od trybu mieszkania.
4. **Tryby mieszkania dla kanałów publicznych (`APARTMENT_SOCIAL_MODE`):**
   * Tryb jest wspólny dla całego mieszkania i wynika ze śledzenia osób (pkt 1.6). Wyznacza go **najmniej zaufana kategoria wśród obecnych**: Obcy < Goście < Rodzina < Domownicy. Osoba stojąca w otwartych drzwiach wejściowych liczy się jako obecna.
   * Osoba nierozpoznana to **Obcy**. Gdy tożsamość jest niepewna (np. po minięciu się dwóch osób), przyjmowana jest najmniej zaufana z możliwych kategorii — do czasu ponownej identyfikacji.
   * **Szybko zaostrzaj, powoli luzuj:** przejście do trybu bardziej restrykcyjnego następuje natychmiast (≤ 1 s), do mniej restrykcyjnego dopiero po ok. 2 min spójnych danych.

   | Tryb | Kiedy | Co wolno na kanałach publicznych |
   | :--- | :--- | :--- |
   | `AWAY` | nikogo nie ma w mieszkaniu | cisza; tylko alarmy |
   | `SOLO_PRZEMEK` / `SOLO_MARTA` | w mieszkaniu jest wyłącznie ta osoba | L1, L2, L3 i sejf tej osoby (`PRZEMEK_EYES_ONLY` / `MARTA_EYES_ONLY`) |
   | `FAMILY` | wyłącznie domownicy (oboje dorośli albo jedno z nich z Romkiem) | L1, L2 i wspólna pamięć domu L3 (`HOUSEHOLD`); **twarda blokada obu sejfów** |
   | `RELATIVES` | domownicy i rodzina, bez gości i obcych | L1, L2, a z L3 tylko informacje oznaczone jako dostępne dla rodziny; sejfy zablokowane |
   | `GUESTS` | co najmniej jeden gość, brak obcych | bieżąca rozmowa (L1, L2), mapa obecności i aktywności, powitania gości po imieniu, mediator na bazie bieżącej rozmowy i wiedzy ogólnej, dygresje dotyczące wszystkich obecnych, sterowanie oświetleniem/klimatem/kinem. **Zablokowane:** L3, archiwum wiadomości, sejfy, dane finansowe i prywatne |
   | `STRANGERS` | co najmniej jedna osoba obca (np. kurier w drzwiach, fachowiec) | tylko komunikaty neutralne i potwierdzenia poleceń (dżingiel); bez imion, spraw domowych i treści rozmów |
   | `CARETAKER` | Romek z członkiem rodziny lub gościem, bez dorosłych domowników | jak `RELATIVES` albo `GUESTS` (zależnie od kategorii opiekuna) oraz informacje potrzebne do opieki nad Romkiem, oznaczone przez rodziców |
   | `INTRUSION` | osoba obca lub nierozpoznana, gdy w mieszkaniu nie ma nikogo znanego (domownika, rodziny ani gościa) albo gdy alarm jest uzbrojony | cisza w mieszkaniu; natychmiastowy alert do Przemka i Marty kanałem prywatnym |

   * **Nakładki na tryb:**
     * `CHILDREN_PRESENT` — gdy obecne jest jakiekolwiek dziecko (w tym Romek): na kanałach publicznych bez treści nieodpowiednich dla dzieci i bez tematów ukrywanych przed dziećmi (np. prezenty od Mikołaja).
     * `REMOTE_AUDIENCE` — trwa wideorozmowa lub rozmowa telefoniczna (pkt 1.10): kanały publiczne jak w `GUESTS`, a w pomieszczeniu rozmowy Alfred milczy (przy biurku także w sypialni za szklaną ścianką).
5. **Warunkowy widok osobisty na tablecie przy wejściu (*Face-Gated Tablet UI*):**
   * Niezależnie od trybu mieszkania, **tablet Xiaomi Pad 7 przy drzwiach wejściowych** może wyświetlić wybrane, bezpieczne wizualnie informacje prywatne (np. prywatny kalendarz, spersonalizowany układ panelu sterowania i skrótów stanu domu) **wyłącznie w momencie, gdy przednia kamera tabletu aktywnie rozpoznaje twarz konkretnego dorosłego domownika (`Przemek` lub `Marta`) stojącego bezpośrednio przed ekranem**, a w kadrze za jego plecami nie stoi osoba trzecia (*shoulder-surfing protection*).
   * Gdy domownik odchodzi od tabletu (brak twarzy w kadrze > 3 s) lub obok pojawia się inna osoba, ekran natychmiast wraca do neutralnego widoku wspólnego.
6. **Sejfy osobiste (`PRZEMEK_EYES_ONLY` / `MARTA_EYES_ONLY`) i auto-klasyfikacja:**
   * Alfred **nie może ujawnić na kanale publicznym** tematów poufnych jednego z małżonków (np. zakupu prezentu, niespodzianki, prywatnych spraw finansowych/zawodowych), gdy obecny jest ktokolwiek poza właścicielem sejfu. Na kanałach prywatnych właściciel ma dostęp do swojego sejfu zawsze.
   * Lokalny model językowy (w tle, pkt 1.8) automatycznie klasyfikuje każdą nową informację jako `HOUSEHOLD` lub `PRIVATE:<user_id>` (zasada *Fail-Safe Private*: przy pewności `< 80%` domyślnie utajnia). Dodatkowo oznacza informacje dostępne dla rodziny (`RELATIVES`) i ukrywane przed dziećmi (`HIDE_FROM_CHILDREN`).

### 1.3. Dyskretny Sufler na Nadgarstku (*Silent Wingman* — Przemek & Marta)
* **Cel funkcji:** Ciche, wibracyjne podpowiedzi wysyłane w czasie rzeczywistym bezpośrednio na zegarek **Przemka (Apple Watch)** i/lub **Marty (Garmin Venu 3S przez iPhone)** w trakcie toczącej się w mieszkaniu rozmowy, bez przerywania dyskusji i bez ujawniania informacji na głos.
* **Kanał prywatny:** zegarek jest kanałem prywatnym (pkt 1.2), więc Wingman może korzystać z L3, archiwum wiadomości i sejfu odbiorcy w każdym trybie mieszkania. Obowiązują warunek obecności i limity opisane niżej.
* **Symetryczna obsługa obojga domowników:**
  * Każdy dorosły domownik posiada własną kolejkę i filtr *Wingmana* (`wingman:przemek`, `wingman:marta`).
  * W zależności od kontekstu dyskusji Alfred może wysłać podpowiedź:
    * **Wyłącznie do Przemka** (np. fakt z jego sejfu `PRZEMEK_EYES_ONLY`, prywatna wiadomość z jego Signala, konflikt w jego kalendarzu służbowym),
    * **Wyłącznie do Marty** (np. fakt z jej sejfu `MARTA_EYES_ONLY`, konflikt w jej grafiku, informacja skierowana tylko do niej),
    * **Do obojga jednocześnie** (np. w trybie `GUESTS`, gdy goście proponują termin wyjazdu, a Alfred dyskretnie podpowiada zarówno Przemkowi, jak i Marcie na ich zegarki: *„Uwaga: w ten weekend macie wesele kuzyna i szczepienie Romka”* — bez krępowania gości na głos!).
* **Wyzwalacze *Silent Wingman* (analizowane w tle, pkt 1.8 — lokalnie na Newtonie; do zredagowania podpowiedzi opcjonalnie Gemini na danych zsyntetyzowanych):**
  1. **Mostkowanie informacji niedostępnych na kanałach publicznych:** Gdy goście pytają o coś, co znajduje się w pamięci domu lub na grupach WhatsApp/Messenger/Signal (np. daty, ustalenia, adresy), a w bieżącym trybie nie wolno tego powiedzieć na głos, Alfred po cichu podrzuca odpowiedź na zegarek Przemka/Marty, aby mogli sami odpowiedzieć.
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
  * Rozmowy 1:1 i `Note to Self` są kanałami prywatnymi w rozumieniu pkt 1.2.
* **WhatsApp oraz Facebook Messenger (ściśle *Read-Only* — lokalna archiwizacja i podsumowania):**
  * Dostęp **wyłącznie do odczytu** wątków (grupy przedszkolne, szkolne, sąsiedzkie, rodzinne, ekipy).
  * **ZAKAZ wysyłania wiadomości** na WhatsApp oraz Facebook Messenger (brak uprawnień zapisu w konektorach).

### 1.6. Kategorie osób, śledzenie i identyfikacja
1. **Kategorie osób:**

   | Kategoria | Kto | Może wywołać Alfreda | Profil biometryczny | Tryb mieszkania (pkt 1.2) |
   | :--- | :--- | :--- | :--- | :--- |
   | **Domownicy** | Przemek, Marta (dorośli), Romek (dziecko) | tylko Przemek i Marta | stały; profil głosu Romka odnawiany co ok. 3 miesiące | `SOLO_*`, `FAMILY` |
   | **Rodzina** | np. dziadkowie, rodzeństwo | nie | stały, w rejestrze osób | `RELATIVES` |
   | **Goście** | znajomi (np. Tomek, Kasia) | nie | zarejestrowani: stały; pozostali: tylko na czas wizyty | `GUESTS` |
   | **Obcy** | kurier, fachowiec, każda osoba nierozpoznana | nie | tylko na czas wizyty, usuwany po 24 h | `STRANGERS`, `INTRUSION` |

   * **Dzieci** to cecha (`is_child`), a nie osobna kategoria: dzieckiem jest Romek (domownik), ale także dziecko rodziny lub gości. Obecność dowolnego dziecka włącza nakładkę `CHILDREN_PRESENT`.
   * Nowa osoba jest **Obcym**, dopóki jej twarz lub głos nie zostaną dopasowane do rejestru albo Przemek lub Marta nie przypiszą jej kategorii (np. *„Alfred, to babcia Ela”* → Rodzina, *„to Tomek, nasz znajomy”* → Gość). Kategorie nadają i zmieniają wyłącznie Przemek i Marta.
2. **Śledzenie każdej osoby na bieżąco:**
   * **Ślad pozycji:** czujniki mmWave w każdym pomieszczeniu prowadzą ciągły ślad $(x, y)$ każdej osoby. W strefie otwartej ślady z mmWave są łączone ze śladami z kamery Reolink. Drzwi wewnętrzne są zwykle uchylone, więc przejścia między pomieszczeniami wykrywają strefy przy drzwiach w czujnikach mmWave; kontaktrony (drzwi wejściowe, łazienkowe i balkonowe) i czujki ruchu PIR systemu alarmowego są sygnałami pomocniczymi. Przy przejściu ślad przechodzi do następnego pomieszczenia razem z tożsamością.
   * **Tożsamość przypisana do śladu (*sticky identity*):** kamery — Dahua na korytarzu kamienicy przed drzwiami wejściowymi, tablet przy drzwiach od wewnątrz i Reolink w salonie — rozpoznają osobę i przypisują tożsamość do jej śladu. Tożsamość zostaje przy śladzie także w pomieszczeniach bez kamer.
   * **Kamera na korytarzu kamienicy (Dahua):** obejmuje część wspólną budynku, dlatego rozpoznawanie twarzy działa tylko dla osób przy naszych drzwiach (dzwonek domofonu, otwarcie drzwi, wejście lub wyjście z mieszkania). Osoby, które tylko przechodzą korytarzem (np. sąsiedzi), nie są rozpoznawane ani zapisywane.
   * **Cechy identyfikujące:** twarz, głos (`ECAPA-TDNN`, gdy osoba mówi), sylwetka i sposób poruszania się (wzrost i proporcje z `YOLO-Pose`) oraz wygląd i ubiór (wektor wyglądu ważny w obrębie dnia lub wizyty). Te same mechanizmy dotyczą rodziny, gości i obcych.
   * **Ponowna identyfikacja:** okresowo (np. co ok. 30 s dla każdego śladu widocznego dla kamery) oraz po zdarzeniach grożących zamianą śladów: minięciu się osób blisko siebie (poniżej ok. 0,5–0,8 m), zasłonięciu, wejściu do pomieszczenia lub wyjściu z pola widzenia kamery. Jeśli po takim zdarzeniu tożsamość jest niepewna, ślad dostaje status „niepewna” (pkt 1.2) do czasu potwierdzenia twarzą lub głosem.
   * **Łazienka:** śledzenie tylko na poziomie strefy (obecność, bez zapisu pozycji).
   * **Ograniczenie czujników:** jeden czujnik mmWave śledzi zwykle 3–5 osób. Przy większej grupie w strefie otwartej podstawą śledzenia jest kamera, a mmWave ją uzupełnia.
   * Ślady, wektory biometryczne i wektory wyglądu to dane `STRICT_LOCAL` (pkt 1.2).

### 1.7. Modele Gemini, poziomy rozumowania i limity
* Alfred korzysta z kilku modeli Gemini (**Argon, Neon, Carbon**) i poziomów rozumowania (**low / medium / high / max**), dobierając kombinację do zadania tak, by nie zużywać tokenów bez potrzeby. Przypisanie zadań do modeli jest konfiguracją, a nie kodem.
  > Do potwierdzenia w konsoli projektu: według dokumentacji z grudnia 2026 Argon jest wycofywany i przekierowywany na Carbon (w cenie Carbona), najlżejszym modelem rodziny jest Hydrogen, a poziom „max” nazywa się w API `xhigh` i jest dostępny tylko w Neonie i Hydrogenie. „Szybki model” w tabeli poniżej to Argon albo — jeśli to się potwierdzi — Hydrogen.
* **Zasady doboru:**
  * domyślnie najtańsza kombinacja, która wystarcza do zadania;
  * wyższy poziom rozumowania tylko wtedy, gdy domownik o to prosi (*„Alfred, przemyśl to dokładnie”*), lokalny klasyfikator oceni pytanie jako złożone albo poprzednia próba się nie powiodła;
  * w ścieżce krytycznej (pkt 1.8) poziom musi mieścić się w celach opóźnień z pkt 1.9; dłuższe rozumowanie tylko z zapowiedzią głosową (*„Muszę to przemyśleć, wynik wyślę na Signal”*);
  * `max` wyłącznie w tle albo na wyraźne polecenie.
* **Przypisanie startowe (do strojenia):**

  | Zadanie | Ścieżka | Domyślnie | Zastępczo (po wyczerpaniu limitu) |
  | :--- | :--- | :--- | :--- |
  | krótkie pytanie, potwierdzenie, odpowiedź w trwającym dialogu | krytyczna | szybki model / low | Neon / low |
  | polecenie z kilkoma narzędziami (kalendarz, HA, wiadomości) | krytyczna | Neon / medium | Carbon / low |
  | mediator, fact-check, rozumowanie wieloetapowe | krytyczna | Carbon / medium | Neon / high |
  | analiza na prośbę (*„przemyśl dokładnie”*) | krytyczna, wynik na Signal | Carbon / high | Neon / max |
  | redakcja podpowiedzi Wingmana, podsumowań i briefingu (z danych zsyntetyzowanych) | tło | Neon / low | szybki model / low albo tylko model lokalny |
  | porządkowanie pamięci, raporty okresowe | tło, wsadowo | Carbon / high | Neon / high albo odłożenie do odnowienia limitu |

* **Limity i przełączanie na model zastępczy:**
  * Limity Gemini są liczone osobno dla każdego modelu (zapytania na minutę, tokeny na minutę, zapytania na dzień); dzienne odnawiają się o północy czasu pacyficznego (ok. 9:00 w Polsce).
  * Po błędzie wyczerpania limitu (HTTP 429) lub przeciążenia (503) ścieżka krytyczna od razu przechodzi na model zastępczy, bez długiego ponawiania. Zadania w tle ponawiają z odczekaniem albo czekają na odnowienie limitu.
  * Model z wyczerpanym limitem dziennym jest wyłączany z użycia do czasu odnowienia.
  * Alfred sam liczy zużycie i przełącza model zawczasu, zanim dostanie błąd.
  * **Rezerwa dla ścieżki krytycznej:** zadania w tle mogą zużyć najwyżej ustaloną część limitu każdego modelu (np. 50%).
* **Oszczędzanie tokenów:** pamięć podręczna stałej części promptu (persona, zasady, definicje narzędzi), tryb wsadowy (*Batch API*) dla zadań w tle, krótkie konteksty zsyntetyzowane lokalnie; dzienny i miesięczny budżet z ostrzeżeniem przy 80% i automatycznym obniżaniem poziomów po jego przekroczeniu.

### 1.8. Ścieżka krytyczna i przetwarzanie w tle
* **Ścieżka krytyczna** — uruchamiana wyłącznie po wywołaniu Alfreda przez Przemka lub Martę; tylko tu ktoś czeka na wynik:
  1. potwierdzenie słowa wybudzającego i tożsamości mówcy,
  2. zamiana polecenia na tekst z najwyższym priorytetem na GPU (`PRIORITY_WAKE`),
  3. krótka lokalna klasyfikacja polecenia: proste polecenie domowe → wykonanie lokalne i dżingiel, reszta → Gemini,
  4. złożenie kontekstu z danych przygotowanych wcześniej w tle (bez uruchamiania dużych modeli lokalnych),
  5. wywołanie Gemini (pkt 1.7) i strumieniowa synteza mowy.
* **Przetwarzanie w tle** — wszystko inne; nikt nie czeka na wynik:
  * ciągła percepcja: śledzenie osób, ponowna identyfikacja, rejestr obecności i tryb mieszkania (na CPU Newtona, w czasie rzeczywistym, niezależnie od ścieżki krytycznej);
  * transkrypcja rozmów do L1 (na GPU, z niższym priorytetem niż polecenia; bez wideorozmów i rozmów telefonicznych — pkt 1.10);
  * synteza L2, analiza wyzwalaczy Wingmana, przenoszenie faktów do L3, podsumowania wiadomości i briefingi — lokalny model językowy na CPU Newtona, a do redakcji opcjonalnie Gemini na danych zsyntetyzowanych (tańsze modele, tryb wsadowy);
  * **przygotowanie kontekstu dla ścieżki krytycznej:** tło na bieżąco utrzymuje zsyntetyzowany „kontekst gotowy do użycia” (kto jest obecny i w jakiej kategorii, co robi, stan bieżącej rozmowy z L2, najbliższe wydarzenia), odświeżany przy każdej zmianie i co ok. 30–60 s.
* **Priorytety:** ścieżka krytyczna > percepcja > tło. Zadania w tle są dzielone na krótkie kroki i ustępują ścieżce krytycznej zarówno GPU, jak i limitów Gemini.
* **Podział zasobów Newtona:** GPU — zamiana mowy na tekst i krótkie klasyfikacje w ścieżce krytycznej; jedno gniazdo CPU — percepcja i śledzenie; drugie, dziś wolne gniazdo CPU — lokalny model językowy do zadań w tle (szczegóły — sekcja 3).

### 1.9. Wymagania niefunkcjonalne

| Obszar | Wymaganie |
| :--- | :--- |
| Opóźnienia (od końca wypowiedzi; mediana / 95. percentyl) | sygnał wizualny „słucham” ≤ 0,3 s od słowa wybudzającego; dżingiel po lokalnym poleceniu ≤ 1,0 / 1,8 s; wtrącenie (*„Już sprawdzam…”*), jeśli po 1,2 s nic nie gra; pierwsze słowo odpowiedzi z Gemini (szybki model, poziom low) ≤ 2,0 / 3,5 s; TTFS < 0,6 s (pkt 1.1); podpowiedź Wingmana ≤ 20 s |
| Prywatność | zero wycieków surowej transkrypcji i treści wiadomości (filtr na wyjściu, pkt 1.2); żaden fragment wideorozmowy ani rozmowy telefonicznej w L1, L2 i L3 (pkt 1.10); zero ujawnień niezgodnych z trybem w scenariuszach testowych; zaostrzenie trybu ≤ 1 s, złagodzenie po ok. 2 min |
| Śledzenie i identyfikacja | śledzone wszystkie osoby w mieszkaniu; zamiana tożsamości po minięciu się wykryta i poprawiona w ≤ 10 s (twarz lub głos); słowo wybudzające: ≤ 1 fałszywe wybudzenie na dobę na urządzenie przy włączonym TV i ≤ 5% nierozpoznanych wywołań domowników; weryfikacja mówcy: ≤ 1% osób spoza domowników przyjętych jako domownik |
| Pojemność | co najmniej 12 osób jednocześnie (impreza), 2 równoległe rozmowy z Alfredem (Przemek i Marta), 4 strumienie audio |
| Przechowywanie danych | L1: tylko RAM, 5 min; L2: do końca rozmowy + 24 h; L3: do usunięcia przez właściciela; wektory wyglądu (ubiór): w obrębie dnia lub wizyty; profile obcych: 24 h; zarejestrowani goście: 12 miesięcy od ostatniej wizyty; archiwum wiadomości: np. 24 miesiące; dziennik wysyłek do chmury: 90 dni; logi aplikacji bez treści rozmów i danych osobowych |
| Bezpieczeństwo infrastruktury | szyfrowanie dysków Newtona (serwerownia nie jest wyłącznie nasza); hasła i klucze poza repozytorium; szyfrowane połączenia między usługami |
| Koszty | miesięczny budżet na Gemini i ElevenLabs; ostrzeżenie przy 80%; po przekroczeniu niższe poziomy rozumowania i tańsze modele (pkt 1.7) |
| Testowalność | symulator śledzonych osób i nagrane wypowiedzi; scenariusze prywatności uruchamiane automatycznie przy każdej zmianie zasad (`brain/`, `safety_policy.py`) |

### 1.10. Wideorozmowy i rozmowy telefoniczne
Przemek często prowadzi wideorozmowy przy biurku. Ich treść nie może trafić do transkrypcji, pamięci ani kontekstu Alfreda.
1. **Wykrywanie rozmowy** (wystarczy jeden sygnał). Na komputerze służbowym nie można instalować żadnego oprogramowania, więc Alfred nie dowie się wprost, że mikrofon lub kamera są włączone. Sygnały:
   * **zasada osoby samotnej** (podstawowy mechanizm): domownik, który jest sam w pomieszczeniu i mówi dłużej, nie zwracając się do Alfreda, jest traktowany jak uczestnik rozmowy zdalnej. Biuro i sypialnia liczą się tu jako osobne pomieszczenia. Dotyczy to także rozmów telefonicznych w dowolnym pomieszczeniu;
   * przy biurku słychać głos, który nie należy do żadnej śledzonej osoby (druga strona rozmowy z głośników komputera);
   * w kalendarzu trwa spotkanie z linkiem do wideokonferencji (o ile Alfred ma dostęp do tego kalendarza);
   * domownik włącza tryb ręcznie: przyciskiem na biurku, skrótem na zegarku lub telefonie albo poleceniem *„Alfred, mam rozmowę”* wypowiedzianym przed dołączeniem do rozmowy.
2. **W trakcie rozmowy:**
   * węzeł audio w biurze (Wyse) nie wysyła dźwięku do Newtona — lokalnie działa tylko wykrywanie słowa „Alfred”, więc nic z rozmowy nie trafia do L1, L2 ani L3;
   * drzwi są zwykle uchylone, więc wypowiedzi rozmawiającej osoby wychwycone przez inne mikrofony są odrzucane na podstawie głosu i pozycji śledzonej osoby;
   * głos drugiej strony z głośników komputera nie należy do żadnej śledzonej osoby, więc również jest odrzucany;
   * Alfred nie mówi w biurze ani w sypialni za szklaną ścianką; na wywołanie odpowiada na zegarek lub Signal, a polecenia domowe potwierdza bez dźwięku (np. krótkim mignięciem światła);
   * `E1002` przy biurku pokazuje treść neutralną, bo może być widoczny w kadrze kamery;
   * `Ulanzi TC001` w salonie pokazuje „Przemek: rozmowa”, żeby pozostali domownicy wiedzieli, że trzeba być ciszej;
   * pilne sprawy (domofon, wiadomość z przedszkola) trafiają tylko na zegarek;
   * opcjonalnie: scena oświetlenia do kamery z kinkietów Hue.
3. **Koniec rozmowy:** tryb wyłącza się ok. 1 minuty po zgaśnięciu wszystkich sygnałów (koniec mówienia, cisza po drugiej stronie, koniec spotkania w kalendarzu, ręczne wyłączenie).
4. Te same zasady obowiązują Martę (np. rozmowy telefoniczne w dowolnym pomieszczeniu).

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

**Rzut mieszkania** (źródło: [plan z oznaczeniami](docs/plan/zrodla/Mieszkanie_z_oznaczeniami.pdf) — str. 1: wymiary i przeznaczenie pomieszczeń, str. 2: układ mebli i pozycja kamery; plan oryginalny: [PDF](docs/plan/zrodla/Mieszkanie_oryginalny.pdf), [DWG](docs/plan/zrodla/Mieszkanie.dwg); stan na 2026-12-15). Określenia „góra / dół / lewo / prawo” odnoszą się do rzutu (góra = ściana z drzwiami wejściowymi), a nie do stron świata.

![Plan mieszkania — umeblowanie](docs/img/plan_mieszkania.png)

![Plan mieszkania — urządzenia i czujniki](docs/img/plan_urzadzenia.png)

Plany powyżej są przerysowane z PDF (wymiary przybliżone); generuje je skrypt [docs/plan/generuj_plany.py](docs/plan/generuj_plany.py). Propozycja rozmieszczenia czujników mmWave: [docs/czujniki-mmwave.md](docs/czujniki-mmwave.md).

| Pomieszczenie | Pow. | Wejście | Okna | Umeblowanie / strefy aktywności |
| :--- | :--- | :--- | :--- | :--- |
| **Salon** (open space z aneksem kuchennym i przedpokojem) | 46,5 m² | drzwi wejściowe w górnej ścianie, między szafą przy wejściu a łazienką | dwa okna w dolnej ścianie; drzwi balkonowe obok jadalni | przedpokój: szafa 135×66 tuż przy drzwiach wejściowych; strefa RTV: szafka RTV przy ścianie wspólnej z biurem, narożnik (240 + 170) zwrócony do RTV; jadalnia: stół 200×105 z 6 krzesłami; aneks: lodówka przy ścianie łazienki, zabudowa kuchenna wzdłuż prawej ściany aż do drzwi balkonowych (zlew w części bliżej lodówki, płyta indukcyjna w części bliżej balkonu) |
| **Pokój dziecka** | 14,4 m² | drzwi z korytarza obok schowka | okno w lewej ścianie | łóżko 140×70, szafa 150×65, biureczko z szufladami 310×45 pod oknem |
| **Sypialnia + Biuro** — jedno pomieszczenie podzielone szklaną ścianką loftową z podwójnymi drzwiami przesuwnymi | 20 m² | biuro: drzwi w skośnej ścianie od korytarza; sypialnia: **wyłącznie przez biuro** | okno tylko w części sypialnianej; biuro bez okna | sypialnia (270 cm od ściany z oknem do ścianki): łóżko 180×200, komoda 85×50; biuro: biurko 245×70 na dwa stanowiska przy ścianie zewnętrznej, regały 120×30 i 70×50, szafa 150×60 |
| **Łazienka** | 6,9 m² | drzwi z przedpokoju | na rzucie bez okna | — |
| **Schowek** (szafa sterownicza, pkt 2) | 3,1 m² | drzwi z korytarza | — | — |
| **Balkon** | 2,9 m² | drzwi balkonowe z salonu | — | — |

**Ściany działowe:** między pokojem dziecka a sypialnią/biurem — cegła dziurawka na sztorc; między łazienką a salonem — zabudowa z płyt g-k; między sypialnią a biurem — szklana ścianka loftowa z podwójnymi drzwiami przesuwnymi.

**Czujniki i drzwi w całym mieszkaniu:**
* czujniki temperatury i wilgotności **Aqara** w każdym pomieszczeniu (w podzielonym pokoju osobno w biurze i w sypialni);
* czujki ruchu **PIR** systemu alarmowego (PLC) pod sufitem w każdym pokoju — w salonie obok kamery Reolink, w pozostałych pokojach przy drzwiach; w podzielonym pokoju czujka jest tylko w biurze, a sypialnia za szklaną ścianką nie ma własnej (szczegóły w pkt 4);
* kontaktrony na drzwiach wejściowych, łazienkowych i balkonowych;
* drzwi wewnętrzne są zwykle lekko uchylone; drzwi do pokoju Romka są zamknięte, gdy Romek śpi.

1. **Strefa otwarta (Open Space: Salon 46,5 m² łącznie z aneksem kuchennym i przedpokojem):**
   * **Wejście:** Drzwi wejściowe z zamkiem **Nuki** (odcisk palca / klawiatura) i kontaktronem, drzwi balkonowe (kontaktrony Aqara) oraz **słuchawka domofonu Aco INS-UP 720** przy wejściu. Przed drzwiami, **poza mieszkaniem**, na suficie korytarza kamienicy wisi kamera **Dahua**: patrzy na drzwi wejściowe pod kątem ok. 30° od ich osi i widzi osoby przychodzące oraz wychodzące (wychodzące od przodu); służy do detekcji i rozpoznawania twarzy domowników i gości przy wejściu.
   * **Kino domowe i multimedia (szafka RTV w salonie):** Amplituner **Denon AVR-X2800H**, kolumny **Polk Audio**, telewizor, **projektor na windzie sufitowej**, **ekran projekcyjny** (sterowane z szafy w schowku), dekoder **Octagon SF8008**, konsola **PS5**.
   * **Klimat i sensory:** Klimatyzator **AUX** (jednostka wewnętrzna pod sufitem, na środku ściany pod kamerą Reolink, nad narożnikiem stołu jadalnego), czujniki temperatury/wilgotności **Aqara** (w każdym pomieszczeniu), kamera szerokokątna **Reolink Duo 2V** (180°; mapowanie 2D $(x, y)$, śledzenie trajektorii i rozpoznawanie aktywności/pozy `YOLO-Pose` wszystkich osób), czujka ruchu PIR systemu alarmowego (pod sufitem, obok kamery Reolink).
   * **Montaż i pole widzenia Reolinka:** narożnik ściany przy stole jadalnym, obok drzwi balkonowych, pod sufitem na wysokości 280 cm; kamera patrzy po przekątnej salonu na wprost na szafę przy drzwiach wejściowych. Według rzutu (do sprawdzenia na obrazie z kamery) w kadrze są: przedpokój z drzwiami wejściowymi, dojścia do łazienki, schowka, pokoju dziecka i biura, strefa RTV z narożnikiem (siedzący widoczni z boku lub od tyłu), lewa strona i szczyt stołu jadalnego (twarze od przodu lub z ukosa) oraz cała zabudowa kuchenna z lodówką, zlewem i płytą indukcyjną (płytę widać — potwierdzone). Poza kadrem lub na jego krawędzi: wnętrza pokoi, łazienki i schowka, drzwi balkonowe i balkon oraz prawa strona stołu tuż przy kamerze.
   * **Głos i wyświetlacze w Open Space:**
     * Głośnik/mikrofon **Amazon Alexa** na szafce RTV.
     * Matryca LED **Ulanzi TC001** na szafce RTV.
     * Wyświetlacz **E-ink `E1001`** na półce przy drzwiach wejściowych.
     * *(Planowane)* Tablet ścienny **Xiaomi Pad 7** (Kiosk Mode / *Fully Kiosk Browser* + *HA Assist Satellite*) przy drzwiach wejściowych obok domofonu **Aco INS-UP 720** (po lewej stronie drzwi, patrząc od wewnątrz — między drzwiami a szafą): **węzeł audio (4 mikrofony + 4 głośniki + lokalny bufor RAM fillerów i dżingli potwierdzających + Edge VAD/AEC + `openWakeWord`)**, ekran sterowania domem oraz **przednia kamera IP z lokalnym rozpoznawaniem twarzy** (identyfikująca każdego domownika i gościa oraz odblokowująca prywatny układ/kalendarz dla patrzącego domownika).
     * *(Planowane)* Czujniki mmWave w każdym pomieszczeniu, śledzące jednocześnie wiele osób ze współrzędnymi $(x, y)$ i działające lokalnie, bez chmury (pkt 1.6). Aqara FP2 lokalnie podaje tylko zajętość stref, bez współrzędnych, więc do śledzenia pozycji się nie nadaje. Liczba i rozmieszczenie — do zatwierdzenia (propozycja: 7 czujników).
2. **Schowek (Szafa sterownicza i teletechniczna mieszkania):**
   * **Sterowanie budynkowe:** Ekspander/kontroler **Kincony T16M** (główna logika oświetlenia), sterownik **PLC** (system alarmowy — komunikacja **Modbus RTU / Modbus TCP**, moduły przekaźnikowe do obwodów, moduły wejść binarnych z włączników ściennych, możliwość współsterowania oświetleniem i failover), sterowanie **windą projektora i ekranem**.
   * **Obliczenia lokalne i sieć:** Serwer **QNAP TS-453D** (hostuje **Home Assistant** z serwerem **MCP** oraz **Jellyfin**), mikrokomputer **Gigabyte Brix J3160**, router, switche zarządzalne, Access Point Wi-Fi, rozdzielnia sieciowa z patchpanelem oraz główna rozdzielnia elektryczna (z pomiarem zużycia energii na 3 fazach).
3. **Biuro** (część pomieszczenia *Sypialnia + Biuro* od strony korytarza, bez okna; za szklaną ścianką loftową z podwójnymi drzwiami przesuwnymi jest sypialnia):
   * Podwójne biurko do pracy z dwoma kinkietami **Philips Hue RGB** na ścianie.
   * **Dell Wyse J4105** (w szafce biurowej) — obsługa e-papieru (*Larapaper*), lokalny bufor RAM dla natychmiastowych mikro-fillerów audio i **dżingli potwierdzających (`confirm_chime.wav`)**, odbiornik bezprzewodowego zestawu głośnomówiącego (mikrofony + głośnik) oraz **lokalny filtr brzegowy audio (`Silero VAD` + `AEC` + `openWakeWord`)** wycinający ciszę/szumy tła przed wysłaniem głosu przez VPN.
   * Wyświetlacz **E-ink `E1002`** na półce obok blatu biurka.
   * Czujnik temperatury **Aqara** (osobny od sypialni) i czujka ruchu PIR systemu alarmowego przy drzwiach.
4. **Sypialnia i Pokój dziecka:**
   * **Sypialnia** (za szklaną ścianką loftową, dostępna wyłącznie przez biuro; okno w ścianie zewnętrznej): Drugi głośnik/mikrofon **Amazon Alexa**, czujnik temperatury **Aqara** (osobny od biura). **Brak czujki PIR alarmu:** szkło nie przepuszcza podczerwieni, więc czujka w biurze nie widzi sypialni, gdy drzwi przesuwne są zamknięte — to luka w ochronie alarmowej. Przewodowej czujki nie będzie; ewentualnie bezprzewodowa.
   * **Pokój dziecka** (pokój Romka, 14,4 m², osobne drzwi z korytarza, zamknięte, gdy Romek śpi): Czujnik temperatury **Aqara**, czujka ruchu PIR systemu alarmowego przy drzwiach, kamera **TP-Link Tapo** na blacie biurka w rogu pokoju od strony sypialni (odizolowana sieciowo VLAN, wyłączona z przetwarzania przez Alfreda).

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
