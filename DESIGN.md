# DESIGN DOCUMENT: ALFRED — Hybrydowy, Prywatny Asystent Domowy (Concierge / Majordomus)

**Wersja dokumentu:** 2.9 (pełna specyfikacja: wymagania, sprzęt i topologia, architektura i przebieg end-to-end, dane i kontrakty narzędzi, plan wdrożenia, otwarte kwestie; historia zmian — sekcja 8)  
**Data:** 2026-12-15  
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
  * Alfred prowadzi ciągły, lokalny nasłuch kontekstowy rozmów w mieszkaniu (zapisywany wyłącznie lokalnie w buforach L1/L2 na serwerze na Politechnice). Ciągły nasłuch obejmuje strefy z węzłami ciągłymi: stół, wejście i biuro; w aneksie, przy RTV i w sypialni Alfred słyszy tylko polecenia po słowie wybudzającym (pkt 3.3.C).
  * Kiedy w trakcie ożywionej dyskusji (między Przemkiem a Martą lub przy stole z gośćmi) Przemek lub Marta wywoła Alfreda (np. *„Alfred, kto ma rację?”*, *„Alfred, co Ty o tym sądzisz?”*, *„Alfred, sprawdź jak to było”*), Alfred:
    1. Wykorzystuje przebieg bieżącej rozmowy: wie, o czym była mowa przez ostatnie minuty i jakie stanowiska zajęli rozmówcy. Stanowiska stron syntetyzuje lokalnie w tle (**L2**); do chmury trafia wyłącznie ta synteza, nigdy surowa transkrypcja z **L1** (pkt 1.2).
    2. Zachowuje się jak **taktowny mediator i bezstronny fact-checker**: weryfikuje fakty (z wyszukiwarki, kalendarza lub — w zakresie dozwolonym na głos w bieżącym trybie mieszkania — z pamięci L3 i archiwum wiadomości), porządkuje argumenty obu stron i udziela zwięzłej, dyplomatycznej odpowiedzi bez faworyzowania żadnego z rozmówców.
* **Kontekstowa dygresja proaktywna (*Tactful By-the-Way*):**
  * Po udzieleniu odpowiedzi na wywołanie Przemka lub Marty, Alfred może opcjonalnie dodać na końcu jedno krótkie zdanie proaktywne (np. *„A tak przy okazji, skoro wspominacie o piątku — pamiętajcie o wspólnym wyjściu na kolację o 19:00”*).
  * **Dwa twarde warunki bezpieczeństwa dla dygresji:**
    1. **Warunek wspólnego audytorium (*All-Present Audience Rule*):** Temat dygresji musi dotyczyć i być w pełni jawny dla **wszystkich osób aktualnie obecnych w mieszkaniu** (`present_people`). Jeśli w domu są goście (np. Tomek i Kasia), dygresja może dotyczyć wyłącznie sprawy wspólnej dla domowników **i** tych konkretnych gości (np. wspólnego wyjścia z nimi lub neutralnej sprawy logistycznej).
    2. **Warunek powiązania tematycznego (*Topical Relevance*):** Dygresja musi logicznie nawiązywać do bieżącego wątku rozmowy (brak losowych wtrąceń nie na temat).
* **Styl komunikacji, szybkość reakcji i potwierdzenia (*Progressive Elaboration* & *Earcons*):**
  * **Mówienie „od ogółu do szczegółu” (*Progressive Elaboration*):** Każda wypowiedź głosowa jest budowana od krótkiej konkluzji w **Zdaniu 1** (6–10 słów — np. *„Tak, w piątek wieczorem macie wolne.”*), po którym następują **1–2 zdania rozwinięcia** (np. *„Ostatni wpis we wspólnym kalendarzu kończy się o siedemnastej.”*). Dzięki temu pierwszy fragment tekstu trafia do syntezy **ElevenLabs Flash v2.5 WS** natychmiast po pierwszym znaku interpunkcyjnym, skracając czas do pierwszego słowa (**TTFS**, liczony od pierwszego fragmentu tekstu z Gemini) poniżej `0,6 s`. Cele opóźnień dla całej ścieżki — pkt 1.9.
  * **Potwierdzenia prostych poleceń (Dżingiel / Earcon vs Słowo):**
    * **Pojedyncze, proste polecenia wykonawcze (*One-Shot Action* — brak otwartej wymiany zdań):** Gdy Przemek lub Marta wydaje izolowaną komendę automatyki (np. *„Alfred, zgaś światło w kuchni”*, *„Alfred, opuść ekran”*, *„Alfred, zamknij drzwi”*) i w ciągu ostatnich 15 sekund nie toczyła się bezpośrednia rozmowa z Alfredem, Alfred po wykonaniu akcji może odpowiedzieć wyłącznie krótkim, dyskretnym **dźwiękiem potwierdzającym (dżingiel / earcon `confirm_chime.wav`)** z lokalnego bufora RAM — bez zbędnego gadania (chyba że akcja się nie powiodła lub wymaga wyjaśnienia).
    * **Aktywna wymiana zdań z Alfredem (*Active Dialogue Turn*):** Gdy trwa wieloturowa rozmowa/wymiana z Alfredem (np. *„Alfred, przygaś tutaj... a jeszcze wyłącz telewizor”*), Alfred rezygnuje z samego dżingla i potwierdza naturalnym, krótkim zwrotem mówionym (np. *„Zrobione.”*, *„Już wyłączam.”*, *„Załatwione.”*).
  * **Kanał tekstowy (Signal + Smartwatch):** Szczegółowe raporty, porównania, linki, podsumowania wątków grupowych, szkice wiadomości oraz dyskretne podpowiedzi (*Silent Wingman*). Zero czytania linków, tabel ani długich list na głos.

### 1.2. Wymagania prywatności, izolacji i bezpieczeństwa (`STRICT_LOCAL` & `EYES_ONLY`)
1. **Co nigdy nie opuszcza infrastruktury lokalnej / VPN (`STRICT_LOCAL`):**
   * surowy dźwięk z mikrofonów i obraz z kamer, w tym nagrania (rejestrator na QNAP, kopia zapasowa na Newtonie),
   * **surowe transkrypcje rozmów** — bufor L1 i każdy dosłowny zapis wypowiedzi,
   * **surowa treść wiadomości** (Signal, WhatsApp, Facebook Messenger),
   * dane biometryczne i identyfikacyjne wszystkich osób: wektory twarzy, głosu, sylwetki i wyglądu,
   * surowa telemetria śledzenia (pozycje $(x, y)$ z kamer i czujników mmWave),
   * kody dostępu i hasła (alarm, Nuki, konta),
   * tytuły, opisy, uczestnicy i linki spotkań z kalendarza służbowego Przemka — Alfred w ogóle ich nie przechowuje (pkt 1.11).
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
   * **Kamera na korytarzu kamienicy (Dahua):** obejmuje część wspólną budynku, dlatego rozpoznawanie twarzy działa tylko dla osób przy naszych drzwiach (dzwonek domofonu, otwarcie drzwi, wejście lub wyjście z mieszkania). Osoby, które tylko przechodzą korytarzem (np. sąsiedzi), nie są rozpoznawane ani zapisywane. Rejestrator nagrywa z tej kamery tylko zdarzenia przy naszych drzwiach, z maską prywatności na resztę korytarza (propozycja, pkt 1.9).
   * **Cechy identyfikujące:** twarz, głos (`ECAPA-TDNN`, gdy osoba mówi), sylwetka i sposób poruszania się (wzrost i proporcje z `YOLO-Pose`) oraz wygląd i ubiór (wektor wyglądu ważny w obrębie dnia lub wizyty). Te same mechanizmy dotyczą rodziny, gości i obcych.
   * **Ponowna identyfikacja:** okresowo (np. co ok. 30 s dla każdego śladu widocznego dla kamery) oraz po zdarzeniach grożących zamianą śladów: minięciu się osób blisko siebie (poniżej ok. 0,5–0,8 m), zasłonięciu, wejściu do pomieszczenia lub wyjściu z pola widzenia kamery. Jeśli po takim zdarzeniu tożsamość jest niepewna, ślad dostaje status „niepewna” (pkt 1.2) do czasu potwierdzenia twarzą lub głosem.
   * **Łazienka:** śledzenie tylko na poziomie strefy (obecność, bez zapisu pozycji).
   * **Kot i robot sprzątający:** w mieszkaniu jest kot, a robot Xiaomi jest uruchamiany rzadko. Czujniki mmWave widzą je jak ludzi, dlatego tracker oznacza je jako zwierzę lub robota (pkt 3.2, krok 1). Nie liczą się do obecnych, nie zmieniają trybu mieszkania i nie wywołują `STRANGERS` ani `INTRUSION`.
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
| Pojemność | co najmniej 12 osób jednocześnie (impreza), 2 równoległe rozmowy z Alfredem (Przemek i Marta), do 6 strumieni audio (3 węzły ciągłe i 3 satelity po słowie wybudzającym, pkt 3.3.C); przy dużej liczbie osób percepcja zwalnia, żeby nie opóźniać odpowiedzi |
| Przechowywanie danych | L1: tylko RAM, 5 min; L2: do końca rozmowy + 24 h; L3: do usunięcia przez właściciela; wektory wyglądu (ubiór): w obrębie dnia lub wizyty; profile obcych: 24 h; zarejestrowani goście: 12 miesięcy od ostatniej wizyty; archiwum wiadomości: np. 24 miesiące; dziennik wysyłek do chmury: 90 dni; dziennik akcji (narzędzia zmieniające stan): 90 dni; kalendarz służbowy: tylko bloki zajętości (pkt 1.11); logi aplikacji bez treści rozmów i danych osobowych |
| Nagrania z kamer | rejestrator na QNAP, kopia zapasowa na Newtonie (VM TrueNAS), bez chmury producentów; retencja — propozycja do potwierdzenia: Reolink 7 dni, Dahua 72 h i tylko zdarzenia przy naszych drzwiach, z maską prywatności na resztę korytarza; kopia przechowywana nie dłużej niż oryginał; dostęp mają tylko Przemek i Marta; Alfred korzysta wyłącznie z obrazu na żywo. Kamera Dahua obejmuje część wspólną budynku, więc jej nagrania nie korzystają z wyłączenia RODO dla celów czysto osobistych (do sprawdzenia: oznaczenie kamery, uzgodnienie z zarządcą) |
| Bezpieczeństwo infrastruktury | szyfrowanie dysków Newtona (serwerownia nie jest wyłącznie nasza), także kopii nagrań na VM TrueNAS; kamery i urządzenia IoT w osobnych sieciach (VLAN) bez dostępu do internetu; maszyna wirtualna Alfreda łączy się z internetem tylko z listą dozwolonych usług (pkt 3.3.E); hasła i klucze poza repozytorium; szyfrowane połączenia między usługami; szyfrowane kopie zapasowe baz (pkt 3.3.G) |
| Koszty | miesięczny budżet na Gemini i ElevenLabs; ostrzeżenie przy 80%; po przekroczeniu niższe poziomy rozumowania i tańsze modele (pkt 1.7) |
| Testowalność | symulator śledzonych osób (także kota i robota) i nagrane wypowiedzi; scenariusze prywatności uruchamiane automatycznie przy każdej zmianie zasad (`brain/`, `safety_policy.py`) i każdej zmianie wersji modelu Gemini (pkt 3.3.D) |

### 1.10. Wideorozmowy i rozmowy telefoniczne
Przemek często prowadzi wideorozmowy przy biurku. Ich treść nie może trafić do transkrypcji, pamięci ani kontekstu Alfreda.
1. **Wykrywanie rozmowy** (wystarczy jeden sygnał). Na komputerze służbowym nie można instalować żadnego oprogramowania, więc Alfred nie dowie się wprost, że mikrofon lub kamera są włączone. Sygnały:
   * **zasada osoby samotnej** (podstawowy mechanizm): domownik, który jest sam w pomieszczeniu i mówi dłużej, nie zwracając się do Alfreda, jest traktowany jak uczestnik rozmowy zdalnej. Biuro i sypialnia liczą się tu jako osobne pomieszczenia. Dotyczy to także rozmów telefonicznych w dowolnym pomieszczeniu;
   * przy biurku słychać głos, który nie należy do żadnej śledzonej osoby (druga strona rozmowy z głośników komputera);
   * w kalendarzu służbowym Przemka trwa blok „zajęty” — to tylko wskazówka, bo Alfred widzi wyłącznie zajętość, bez tytułów i linków (pkt 1.11), a zajętość nie zawsze oznacza rozmowę;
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
3. **Koniec rozmowy:** tryb wyłącza się ok. 1 minuty po zgaśnięciu wszystkich sygnałów (koniec mówienia, cisza po drugiej stronie, koniec bloku zajętości w kalendarzu, ręczne wyłączenie).
4. Te same zasady obowiązują Martę (np. rozmowy telefoniczne w dowolnym pomieszczeniu).

### 1.11. Kalendarze

| Kalendarz | Zakres | Co Alfred przechowuje | Gdzie może to pokazać |
| :--- | :--- | :--- | :--- |
| prywatny Przemka | sejf `PRIVATE:przemek` | pełne wpisy | kanały prywatne Przemka; kanały publiczne tylko w trybie `SOLO_PRZEMEK` |
| prywatny Marty | sejf `PRIVATE:marta` | pełne wpisy | kanały prywatne Marty; kanały publiczne tylko w trybie `SOLO_MARTA` |
| wspólny | `HOUSEHOLD` | pełne wpisy | kanały prywatne obojga; kanały publiczne według trybu (pkt 1.2), w `GUESTS` tylko wydarzenia wspólne z obecnymi gośćmi |
| służbowy Przemka | zajętość | tylko początek, koniec i stan (zajęty, wstępnie, poza biurem) | jak `HOUSEHOLD` (propozycja, do potwierdzenia) |

* **Filtr kalendarza służbowego:** kalendarz służbowy czasem udostępnia więcej niż zajętość (tytuły, uczestników, linki). Filtr działa już przy imporcie: z każdego wpisu zostają tylko początek, koniec i stan, a reszta jest odrzucana przed zapisem. Nie trafia więc do bazy, logów, L3 ani do Gemini. Baza dodatkowo odrzuca wpisy służbowe z wypełnionymi polami opisowymi (pkt 3.3.H i 4.2).
* **Konflikty terminów (Wingman, pkt 1.3):** Alfred sprawdza wszystkie kalendarze, ale podpowiedź o konflikcie w kalendarzu prywatnym dostaje tylko jego właściciel.
* **Wspólne planowanie** (np. *„Alfred, czy w piątek oboje mamy wolne?”*): propozycja — Alfred może użyć zajętości z obu kalendarzy prywatnych, bez tytułów wpisów. Wymaga zgody Przemka i Marty.
* **Źródła kalendarzy** (Google, iCloud, Exchange) — do ustalenia (sekcja 6).

---

## 2. Dostępny Sprzęt i Topologia Infrastruktury

### 2.1. Serwerownia na Politechnice Wrocławskiej (Zdalne centrum obliczeniowe AI — VPN)
* **Serwer główny „Newton” (Supermicro 4U):**
  * Procesory: **2x Intel Xeon E5-2698 v4** (40 rdzeni / 80 wątków), **512 GB RAM ECC**.
  * Hypervisor: **Proxmox VE** — hostuje maszynę wirtualną **`VM-AI-Context`** (główny orkiestrator Alfreda, `PostgreSQL`, `Redis`, `whisper.cpp`, `llama.cpp`, silnik śledzenia wieloobiektowego, baza wektorów biometrycznych) oraz VM **TrueNAS** (pula ZFS 40 TB udostępniana w trybie `read-only`). VM TrueNAS przechowuje też kopię zapasową nagrań z kamer z QNAP-a w mieszkaniu.
  * GPU: **AMD Radeon RX 5500 XT (4 GB VRAM)** pracujący na stosie **Vulkan**, na stałe przypisany do:
    * `whisper.cpp` (~1,8 GB VRAM — lokalne STT),
    * `llama.cpp` z lokalnym modelem `Qwen 3B / 4B` Q4_K_M (~2,0 GB VRAM — klasyfikacja, sanityzacja, kompresja L2, wyzwalacz *Silent Wingman*).
* **Serwer pomocniczy (Athlon II X4, 12 GB RAM):**
  * Drugi serwer fizyczny w serwerowni na Politechnice (12 GB RAM) — dedykowany jako izolowany host dla mostków komunikacyjnych i kolektorów danych w trybie *Read-Only* (`signal-cli-rest-api`, kontenery bridge dla **WhatsApp** i **Facebook Messenger**, harmonogramy porannych briefingów i zadania wsadowe).

### 2.2. Mieszkanie (~94 m², Wrocław, ul. Boczna) — Rozkład stref i węzły sprzętowe

**Rzut mieszkania** (źródło: [plan z oznaczeniami](docs/plan/zrodla/Mieszkanie_z_oznaczeniami.pdf) — str. 1: wymiary i przeznaczenie pomieszczeń, str. 2: układ mebli i pozycja kamery; plan oryginalny: [PDF](docs/plan/zrodla/Mieszkanie_oryginalny.pdf), [DWG](docs/plan/zrodla/Mieszkanie.dwg); stan na 2026-12-15). Określenia „góra / dół / lewo / prawo” odnoszą się do rzutu (góra = ściana z drzwiami wejściowymi), a nie do stron świata.

![Plan mieszkania — umeblowanie](docs/img/plan_mieszkania.png)

![Plan mieszkania — urządzenia i czujniki](docs/img/plan_urzadzenia.png)

Plany powyżej są przerysowane z PDF (wymiary przybliżone); generuje je skrypt [docs/plan/generuj_plany.py](docs/plan/generuj_plany.py). Propozycja rozmieszczenia czujników mmWave: [docs/czujniki-mmwave.md](docs/czujniki-mmwave.md). Propozycja mikrofonów i głośników Alfreda: [docs/mikrofony.md](docs/mikrofony.md).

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
* drzwi wewnętrzne są zwykle lekko uchylone; drzwi do pokoju Romka są zamknięte, gdy Romek śpi;
* w mieszkaniu jest **kot**; robot sprzątający **Xiaomi** jest uruchamiany rzadko (położenie stacji dokującej oraz miejsc kota — kuwety, misek, legowiska — do uzupełnienia).

1. **Strefa otwarta (Open Space: Salon 46,5 m² łącznie z aneksem kuchennym i przedpokojem):**
   * **Wejście:** Drzwi wejściowe z zamkiem **Nuki** (odcisk palca / klawiatura) i kontaktronem, drzwi balkonowe (kontaktrony Aqara) oraz **słuchawka domofonu Aco INS-UP 720** przy wejściu. Przed drzwiami, **poza mieszkaniem**, na suficie korytarza kamienicy wisi kamera **Dahua**: patrzy na drzwi wejściowe pod kątem ok. 30° od ich osi i widzi osoby przychodzące oraz wychodzące (wychodzące od przodu); służy do detekcji i rozpoznawania twarzy domowników i gości przy wejściu.
   * **Kino domowe i multimedia (szafka RTV w salonie):** Amplituner **Denon AVR-X2800H**, kolumny **Polk Audio**, telewizor, **projektor na windzie sufitowej**, **ekran projekcyjny** (sterowane z szafy w schowku), dekoder **Octagon SF8008**, konsola **PS5**.
   * **Klimat i sensory:** Klimatyzator **AUX** (jednostka wewnętrzna pod sufitem, na środku ściany pod kamerą Reolink, nad narożnikiem stołu jadalnego), czujniki temperatury/wilgotności **Aqara** (w każdym pomieszczeniu), kamera szerokokątna **Reolink Duo 2V** (180°; mapowanie 2D $(x, y)$, śledzenie trajektorii i rozpoznawanie aktywności/pozy `YOLO-Pose` wszystkich osób), czujka ruchu PIR systemu alarmowego (pod sufitem, obok kamery Reolink).
   * **Montaż i pole widzenia Reolinka:** narożnik ściany przy stole jadalnym, obok drzwi balkonowych, pod sufitem na wysokości 280 cm; kamera patrzy po przekątnej salonu na wprost na szafę przy drzwiach wejściowych. Według rzutu (do sprawdzenia na obrazie z kamery) w kadrze są: przedpokój z drzwiami wejściowymi, dojścia do łazienki, schowka, pokoju dziecka i biura, strefa RTV z narożnikiem (siedzący widoczni z boku lub od tyłu), lewa strona i szczyt stołu jadalnego (twarze od przodu lub z ukosa) oraz cała zabudowa kuchenna z lodówką, zlewem i płytą indukcyjną (płytę widać — potwierdzone). Poza kadrem lub na jego krawędzi: wnętrza pokoi, łazienki i schowka, drzwi balkonowe i balkon oraz prawa strona stołu tuż przy kamerze.
   * **Głos i wyświetlacze w Open Space:**
     * Głośnik/mikrofon **Amazon Alexa** na szafce RTV (nie jest częścią Alfreda — dźwięk z niej trafia tylko do chmury Amazona).
     * Matryca LED **Ulanzi TC001** na szafce RTV.
     * Wyświetlacz **E-ink `E1001`** na półce przy drzwiach wejściowych.
     * *(Planowane)* Tablet ścienny **Xiaomi Pad 7** (Kiosk Mode / *Fully Kiosk Browser* + *HA Assist Satellite*) przy drzwiach wejściowych obok domofonu **Aco INS-UP 720** (po lewej stronie drzwi, patrząc od wewnątrz — między drzwiami a szafą): **węzeł audio (4 mikrofony + 4 głośniki + lokalny bufor RAM fillerów i dżingli potwierdzających + Edge VAD/AEC + `openWakeWord`)**, ekran sterowania domem oraz **przednia kamera IP z lokalnym rozpoznawaniem twarzy** (identyfikująca każdego domownika i gościa oraz odblokowująca prywatny układ/kalendarz dla patrzącego domownika).
     * *(Planowane — propozycja do zatwierdzenia, [docs/mikrofony.md](docs/mikrofony.md))* Węzły audio Alfreda: mikrofon konferencyjny **Jabra Speak2 40** na stole jadalnym z mini-PC (np. Dell Wyse 5070) pod blatem oraz satelity **Home Assistant Voice** w aneksie kuchennym i na szafce RTV.
     * *(Planowane)* Czujniki mmWave w każdym pomieszczeniu, śledzące jednocześnie wiele osób ze współrzędnymi $(x, y)$ i działające lokalnie, bez chmury (pkt 1.6). Aqara FP2 lokalnie podaje tylko zajętość stref, bez współrzędnych, więc do śledzenia pozycji się nie nadaje. Liczba i rozmieszczenie — do zatwierdzenia (propozycja: 7 czujników).
2. **Schowek (Szafa sterownicza i teletechniczna mieszkania):**
   * **Sterowanie budynkowe:** Ekspander/kontroler **Kincony T16M** (główna logika oświetlenia), sterownik **PLC** (system alarmowy — komunikacja **Modbus RTU / Modbus TCP**, moduły przekaźnikowe do obwodów, moduły wejść binarnych z włączników ściennych, możliwość współsterowania oświetleniem i failover), sterowanie **windą projektora i ekranem**.
   * **Obliczenia lokalne i sieć:** Serwer **QNAP TS-453D** (hostuje **Home Assistant** z serwerem **MCP**, **Jellyfin** oraz rejestrator nagrań z kamer; kopia zapasowa nagrań trafia na Newtona, do VM TrueNAS), mikrokomputer **Gigabyte Brix J3160**, router, switche zarządzalne, Access Point Wi-Fi, rozdzielnia sieciowa z patchpanelem oraz główna rozdzielnia elektryczna (z pomiarem zużycia energii na 3 fazach).
3. **Biuro** (część pomieszczenia *Sypialnia + Biuro* od strony korytarza, bez okna; za szklaną ścianką loftową z podwójnymi drzwiami przesuwnymi jest sypialnia):
   * Podwójne biurko do pracy z dwoma kinkietami **Philips Hue RGB** na ścianie.
   * **Dell Wyse J4105** (w szafce biurowej) — obsługa e-papieru (*Larapaper*), lokalny bufor RAM dla natychmiastowych mikro-fillerów audio i **dżingli potwierdzających (`confirm_chime.wav`)**, odbiornik bezprzewodowego zestawu głośnomówiącego (mikrofony + głośnik) oraz **lokalny filtr brzegowy audio (`Silero VAD` + `AEC` + `openWakeWord`)** wycinający ciszę/szumy tła przed wysłaniem głosu przez VPN.
   * Wyświetlacz **E-ink `E1002`** na półce obok blatu biurka.
   * Czujnik temperatury **Aqara** (osobny od sypialni) i czujka ruchu PIR systemu alarmowego przy drzwiach.
4. **Sypialnia i Pokój dziecka:**
   * **Sypialnia** (za szklaną ścianką loftową, dostępna wyłącznie przez biuro; okno w ścianie zewnętrznej): Drugi głośnik/mikrofon **Amazon Alexa** (poza Alfredem), czujnik temperatury **Aqara** (osobny od biura), *(planowany)* satelita **Home Assistant Voice** przy łóżku — tylko słowo wybudzające. **Brak czujki PIR alarmu:** szkło nie przepuszcza podczerwieni, więc czujka w biurze nie widzi sypialni, gdy drzwi przesuwne są zamknięte — to luka w ochronie alarmowej. Przewodowej czujki nie będzie; ewentualnie bezprzewodowa.
   * **Pokój dziecka** (pokój Romka, 14,4 m², osobne drzwi z korytarza, zamknięte, gdy Romek śpi): Czujnik temperatury **Aqara**, czujka ruchu PIR systemu alarmowego przy drzwiach, kamera **TP-Link Tapo** na blacie biurka w rogu pokoju od strony sypialni (odizolowana sieciowo VLAN, wyłączona z przetwarzania przez Alfreda).

### 2.3. Piwnica (Kotłownia i opomiarowanie budynku)
* **Ogrzewanie i CWU:** Kocioł gazowy **Viessmann**, zasobnik ciepłej wody użytkowej (CWU), rozdzielacz ogrzewania podłogowego z siłownikami/zaworami.
* **Sterowanie i liczniki:** Kontroler **Kincony KC868-A16v3**, odczyt **gazomierza** oraz **wodomierza** zintegrowany z Home Assistant na QNAP-ie.

---

## 3. Zaproponowana Architektura Rozwiązania

### 3.1. Topologia połączeń (Politechnika ↔ mieszkanie)

```
SERWEROWNIA NA POLITECHNICE
  Newton (Supermicro 4U, 2× Xeon E5-2698 v4, 512 GB RAM, Proxmox VE)
  ├── VM-AI-Context
  │   ├── GPU RX 5500 XT 4 GB (Vulkan)
  │   │   ├── whisper.cpp: polecenia (PRIORITY_WAKE) przed transkrypcją rozmów do L1
  │   │   └── mały model klasyfikujący polecenia (ścieżka krytyczna)
  │   ├── CPU, gniazdo 1: percepcja i ścieżka krytyczna
  │   │   ├── tracker osób: YOLO-Pose, twarze, wygląd, ECAPA-TDNN, fuzja z mmWave, tryb mieszkania
  │   │   ├── bramka audio, orkiestrator, router Gemini, filtr na wyjściu (egress_guard), Piper
  │   │   └── Redis (L1 tylko w RAM, stan bieżący), PostgreSQL (L2, L3, rejestr osób, archiwa)
  │   └── CPU, gniazdo 2: model językowy w tle (llama.cpp, MoE ok. 30B/A3B)
  │       └── L2, Wingman, klasyfikacja faktów, streszczenia wiadomości, briefingi,
  │           kontekst gotowy do użycia, tryb awaryjny bez Gemini
  └── VM TrueNAS (ZFS 40 TB): kopia nagrań z kamer (z QNAP-a)
  Athlon II X4 (12 GB RAM)
  └── signal-cli-rest-api, mostki WhatsApp i Messenger (tylko odczyt), harmonogram zadań (cron)
        │
        │  tunel VPN site-to-site (WireGuard / IPsec)
        │  internet: VM-AI-Context tylko Gemini API, ElevenLabs i push; Athlon tylko serwery komunikatorów
        ▼
MIESZKANIE (ul. Boczna): sieci zaufana, IoT bez internetu, kamery bez internetu
  Schowek: QNAP TS-453D (Home Assistant + MCP, rejestrator nagrań, Jellyfin, kopia baz Alfreda),
           Kincony T16M, PLC (alarm, Modbus RTU/TCP), sterowanie windą projektora i ekranem,
           rozdzielnia z pomiarem energii, router, switche, AP, Brix J3160
  Węzły audio (pkt 3.3.C)
  ├── ciągłe: tablet przy wejściu, stół (mikrofon konferencyjny + mini-PC), biuro (Dell Wyse,
  │           który obsługuje też e-papier przez Larapaper)
  └── tylko słowo „Alfred”: aneks kuchenny, szafka RTV, sypialnia (satelity ESPHome)
  Kamery: Reolink Duo 2V (salon), kamera tabletu, Dahua (korytarz kamienicy, poza mieszkaniem),
          Tapo (pokój Romka, poza Alfredem)
  Czujniki: mmWave M1–M7 (propozycja), PIR alarmu (przez PLC), kontaktrony, Aqara, Nuki, domofon Aco
  Wyjścia: głośniki węzłów audio, tablet, E1001, E1002, Ulanzi TC001, Hue, automatyka HA
  Poza Alfredem: Alexa (RTV, sypialnia); robot Xiaomi (Alfred czyta tylko jego stan z HA)
PIWNICA: Viessmann, CWU, podłogówka, Kincony KC868-A16v3, gazomierz, wodomierz
```

### 3.2. Szczegółowy przebieg działania (End-to-End)

Alfred działa na dwóch torach (pkt 1.8). **Tło** pracuje bez przerwy: percepcja, transkrypcja, synteza i przygotowanie kontekstu. **Ścieżka krytyczna** startuje dopiero po wywołaniu Alfreda przez Przemka lub Martę i korzysta z tego, co tło już przygotowało.

```mermaid
flowchart TD
    subgraph TLO["Tło (zawsze)"]
        P["Percepcja: tracker osób, tryb mieszkania"]
        T["Transkrypcja rozmów do L1"]
        S["Model w tle: L2, Wingman, streszczenia"]
        X["Kontekst gotowy do użycia"]
        P --> X
        T --> S --> X
    end
    subgraph KRYT["Ścieżka krytyczna (po wywołaniu)"]
        A["Węzeł audio: słowo „Alfred”"] --> B{"Mówi Przemek lub Marta?"}
        B -- nie --> Z["Brak reakcji"]
        B -- tak --> C["STT z priorytetem (GPU)"]
        C --> D{"Proste polecenie domowe?"}
        D -- tak --> E["Home Assistant lokalnie i dżingiel"]
        D -- nie --> F["Kontekst i pliki brain/ dla kanału odpowiedzi"]
        F --> G["Filtr na wyjściu"]
        G --> H["Gemini: model i poziom według pkt 1.7"]
        H --> I["Mowa: ElevenLabs albo Piper"]
        H --> J["Szczegóły: kanał prywatny"]
    end
    X -.-> F
```

#### Krok 1: Percepcja i śledzenie osób (tło, bez przerwy, CPU — gniazdo 1)
1. **Źródła sygnałów** (wszystkie lokalne, przez VPN do `VM-AI-Context`):
   * czujniki mmWave (pkt 2.2): ślady $(x, y)$ w każdym pomieszczeniu, a z łazienki tylko „zajęta / wolna”;
   * Reolink Duo 2V: obraz salonu (sylwetki, poza, twarze, wygląd);
   * kamera tabletu: twarz osoby przed ekranem;
   * Dahua: twarze wyłącznie przy naszych drzwiach (pkt 1.6);
   * Home Assistant: Nuki (otwarcie drzwi, a jeśli integracja to przekazuje — także czyj odcisk palca lub kod), kontaktrony, czujki PIR alarmu (z PLC), domofon Aco, stan TV i Denona, stan alarmu, stan robota Xiaomi;
   * kamera Tapo w pokoju Romka nie jest przetwarzana.
2. **Fuzja śladów:** ślady mmWave i detekcje z kamery są łączone po pozycji i czasie w jeden obiekt `TrackedEntity`: osobę (`TrackedPerson`, pkt 1.1), zwierzę albo robota.
   * **Kalibracja Reolinka:** obraz Duo 2V jest panoramą sklejoną z dwóch obiektywów, więc jedna macierz homografii nie wystarczy. Mapowanie obrazu na rzut opiera się na siatce punktów kalibracyjnych na podłodze, osobno dla każdej połowy obrazu.
   * **Czujniki mmWave:** pozycje przeliczamy na układ rzutu na podstawie miejsca montażu i kierunku czujnika.
3. **Tożsamość (*sticky identity*):** twarz, głos, sylwetka i wygląd przypisują tożsamość do śladu. Przy przejściu przez drzwi tożsamość przechodzi razem ze śladem. Ponowna identyfikacja według pkt 1.6.
4. **Bilans osób:** nowa osoba może się pojawić tylko w drzwiach wejściowych (kontaktron, Nuki, Dahua, tablet). Przy drzwiach balkonowych wraca tylko ten, kto wcześniej wyszedł na balkon. Ślad, który pojawia się wewnątrz pomieszczenia bez przejścia przez drzwi, nie jest nową osobą: to kot, robot, rozdzielony ślad albo zakłócenie czujnika. Nie zmienia trybu, dopóki kamera lub głos nie potwierdzą człowieka. Po restarcie trackera ślady w pomieszczeniach mają status „nieznany”: tryb jest najbardziej restrykcyjny do czasu identyfikacji, ale bez alarmu `INTRUSION`.
5. **Kot i robot** (pkt 1.6):
   * **Kot:** w polu kamery rozpoznaje go detektor obiektów (klasa „kot”). Poza kamerą wskazuje go bilans osób oraz cechy celu: mały i szybki (o ile czujnik podaje takie dane). Miejsca kota (kuweta, miski, legowisko — do wskazania) dostają strefy o obniżonym zaufaniu.
   * **Robot:** gdy Home Assistant zgłasza sprzątanie, ślady poruszające się w sprzątanym pomieszczeniu są oznaczane jako robot (po pozycji, jeśli integracja ją podaje). Stacja dokująca jest strefą wykluczoną.
   * Kot i robot nie wchodzą do `present_people` i nie zmieniają trybu. Gdy w domu nie ma ludzi (`AWAY`), `INTRUSION` wymaga zdarzenia wejścia (drzwi wejściowe lub balkonowe, alarm z PLC) albo potwierdzenia człowieka przez kamerę.
6. **Tryb mieszkania i nakładki:** silnik trybów wyznacza tryb i nakładki z listy osób (kategorie, `is_child`, pewność tożsamości), według pkt 1.2: zaostrza ≤ 1 s, łagodzi po ok. 2 min spójnych danych. Każdą zmianę publikuje (Redis pub/sub) do wyświetlaczy, `brain_loader`, routera powiadomień i ścieżki krytycznej.
7. **Obciążenie:** gdy w mieszkaniu jest dużo osób (np. ponad 6), analiza obrazu i ponowna identyfikacja działają rzadziej (mniej klatek na sekundę, ponowna identyfikacja co ok. 60 s). Dzięki temu nie zabierają mocy ścieżce krytycznej.
8. **Alarm:**
   * Gdy alarm jest uzbrojony, a M1 wykryje człowieka w sypialni (luka bez czujki PIR, pkt 2.2), Alfred wysyła alert na zegarki Przemka i Marty.
   * Gdy wszyscy wyjdą, Alfred proponuje na zegarku uzbrojenie alarmu. Przy uzbrajaniu podpowiada tryb: nocny, gdy ktoś jest w domu, albo pełny, gdy nikogo nie ma.
   * Rozbrajanie pozostaje zablokowane (pkt 1.4).

#### Krok 2: Węzły audio, transkrypcja i pamięć L1/L2 (tło, bez przerwy)
1. **Rodzaje węzłów audio** (pkt 3.3.C):
   * **ciągłe** (tablet przy wejściu, stół, biuro) wysyłają do Newtona każdą wykrytą mowę, z której powstaje L1;
   * **satelity** (aneks, RTV, sypialnia) niczego nie wysyłają, dopóki nie usłyszą słowa „Alfred”.
2. **Na węźle:**
   * sprzętowe usuwanie echa własnego głośnika (AEC);
   * wycinanie ciszy i szumu (`Silero VAD` na hostach Linux; w satelitach procesor XMOS);
   * wykrywanie słowa „Alfred” własnym modelem (`openWakeWord` na hostach i tablecie, `microWakeWord` w satelitach ESPHome);
   * lokalny bufor wtrąceń i dżingli.
   * W trakcie rozmowy zdalnej węzeł w pomieszczeniu rozmowy działa jak satelita (pkt 1.10).
3. **Bramka audio na Newtonie (`audio_gateway`)** przyjmuje strumienie i rozstrzyga arbitraż (okno 300 ms). Gdy ten sam głos słyszy kilka węzłów, wygrywa węzeł najbliższy mówiącej osobie według trackera. Przy remisie wygrywa wyższy SNR. Twarz przed tabletem liczy się tylko wtedy, gdy należy do mówiącego.
4. **Odrzucanie dźwięków, które nie są wypowiedziami obecnych:**
   * głos samego Alfreda słyszany przez inne węzły — po znaczniku czasu odtwarzania i profilu głosu Alfreda;
   * telewizor i druga strona wideorozmowy — głos, którego nie da się przypisać żadnej śledzonej osobie w zasięgu węzła (pozycja i głos);
   * węzeł RTV nie zapisuje rozmów (tylko polecenia po słowie wybudzającym), więc dialogi z filmów nie trafiają do L1.
5. **Zamiana mowy na tekst (GPU):** `whisper.cpp` ma dwie kolejki: polecenia (`PRIORITY_WAKE`) zawsze przed transkrypcją rozmów. Pod obciążeniem transkrypcja do L1 może się opóźnić o kilka sekund.
6. **Kto mówi:** `ECAPA-TDNN` (CPU), pozycja z trackera i — jeśli węzeł go podaje — kierunek głosu wskazują osobę mówiącą (*Speaker-to-Location Binding*, pkt 1.1).
7. **L1** (`Redis`, osobna instancja bez zapisu na dysk, okno 5 min): `[19:42] Przemek (stół): …`, `[19:43] Gość Tomek (stół): …`. L1 nigdy nie opuszcza Newtona.
8. **L2** (model w tle, CPU — gniazdo 2, co 15–30 s): przyrostowa synteza bieżącej rozmowy (ok. 400 tokenów) — temat, stanowiska rozmówców, ustalenia, otwarte pytania. Przy tej samej okazji model sprawdza wyzwalacze Wingmana (pkt 1.3). Do chmury może trafić tylko L2.

#### Krok 3: Wywołanie Alfreda i bramka tożsamości (początek ścieżki krytycznej)
1. Węzeł wykrywa słowo „Alfred” i oznacza fragment flagą `PRIORITY_WAKE`.
2. **Sygnał „słucham”** (≤ 0,3 s, pkt 1.9) pojawia się tylko wtedy, gdy tracker widzi przy węźle Przemka lub Martę. Jeśli przy węźle są wyłącznie inne osoby, węzeł nie reaguje.
3. **Weryfikacja mówcy:** głos (`ECAPA-TDNN`) na słowie wybudzającym i poleceniu oraz zgodność z pozycją śledzonej osoby:
   * `resident:przemek` lub `resident:marta` z wymaganą pewnością → **AKCEPTUJ**;
   * `resident:romek`, `family:*`, `guest:*`, `stranger:*`, głos nierozpoznany, telewizor, głos Alfreda → **ODRZUĆ** bez żadnej reakcji. Wypowiedź zostaje w L1 jak każda inna.
4. Przemek i Marta mogą rozmawiać z Alfredem jednocześnie, w osobnych sesjach (`alfred:dialogue:<user_id>`).
5. W trybie `CARETAKER` nikt z obecnych nie może wywołać Alfreda głosem. Rodzice wydają polecenia z Signala lub zegarka. Krótka lista poleceń dla zaufanej rodziny (światło, muzyka, minutnik) — do decyzji (sekcja 6).

#### Krok 4: Reakcja lokalna i kontekst
1. **Klasyfikacja polecenia** (GPU: mały model i reguły; cel ok. 100 ms, do zmierzenia):
   * **proste polecenie domowe** (światło, scena, ekran projekcyjny, klimat, minutnik, *„mam rozmowę”*) → wbudowane rozpoznawanie intencji Home Assistant (polskie zdania), tylko dla encji z białej listy Alfreda → wykonanie → dżingiel (≤ 1,0 / 1,8 s, pkt 1.9);
   * **pozostałe** → Gemini, z modelem i poziomem rozumowania według pkt 1.7.
2. **Wtrącenie:** jeśli 1,2 s po końcu wypowiedzi nic nie gra, węzeł odtwarza z bufora krótkie *„Już sprawdzam…”*.
3. **Kontekst** składany jest deterministycznie, bez uruchamiania dużych modeli lokalnych:
   * z kontekstu gotowego do użycia (`context:snapshot`), który tło odświeża przy każdej zmianie i co 30–60 s (pkt 1.8). Zawiera: kto jest obecny (kategorie, strefy, czynności), stan bieżącej rozmowy z L2 i najbliższe wydarzenia;
   * z plików `brain/`, które `brain_loader` wybiera według **kanału odpowiedzi**:
     * kanał publiczny → pliki dozwolone w bieżącym trybie i nakładkach;
     * kanał prywatny → `HOUSEHOLD` i sejf pytającego, nigdy sejf drugiej osoby.
   * Jeśli tryb zmienił się po zbudowaniu `context:snapshot`, obowiązuje bardziej restrykcyjny z dwóch.
4. **Kanał odpowiedzi** ustalany jest przed wysłaniem zapytania do Gemini. Domyślnie jest nim głos w strefie pytającego. Alfred wybiera zegarek lub Signal, gdy:
   * w tym pomieszczeniu trwa rozmowa zdalna (pkt 1.10);
   * pytanie dotyczy danych niedozwolonych na głos w bieżącym trybie. Wtedy Alfred mówi tylko *„Wysłałem Ci to na zegarek”*.

#### Krok 5: Gemini — rozumowanie, narzędzia, mediator
1. **Router Gemini** (pkt 3.3.D) dobiera model i poziom rozumowania według pkt 1.7:
   * po błędzie 429 lub 503 od razu przełącza na model zastępczy;
   * gdy limity wszystkich modeli są wyczerpane, odpowiada model lokalny (gniazdo 2) z zapowiedzią *„Działam w trybie oszczędnym”*.
2. **Co dostaje Gemini:**
   * treść polecenia;
   * kontekst zsyntetyzowany: L2, `context:snapshot` i fakty z L3 dozwolone dla kanału;
   * definicje narzędzi dozwolonych dla kanału i trybu (pkt 4.3).
   * Gemini nigdy nie dostaje L1, surowych wiadomości, pozycji $(x, y)$, biometrii ani kodów.
3. **Filtr na wyjściu** (pkt 3.3.E) sprawdza każde zapytanie przed wysłaniem i zapisuje je w dzienniku wysyłek.
4. **Narzędzia:** wywołania z Gemini przechodzą przez orkiestrator i `SafetyPolicy` (twarde blokady, pkt 1.4 i 4.3). Narzędzia zwracają wyłącznie dane zsyntetyzowane. Wiadomości dostają się do Gemini tylko jako streszczenia przygotowane w tle (`message_digests`), nigdy jako surowa treść.
5. **Ochrona przed wstrzykiwaniem poleceń:** streszczenia wiadomości od osób spoza domowników i wypowiedzi gości trafiają do Gemini jako dane w wydzielonym bloku, nie jako polecenia. Jeśli w danej turze był taki blok, narzędzia zmieniające stan (HA, wysyłka wiadomości) wymagają potwierdzenia głosowego pytającego.
6. **Mediator i fact-checker:** stanowiska stron z L2, weryfikacja faktów (wyszukiwarka, kalendarz, L3 w zakresie kanału), taktowna odpowiedź bez faworyzowania (pkt 1.1).
7. **Potwierdzenia:** proste polecenia obsługuje ścieżka lokalna (krok 4). Jeśli polecenie trafiło do Gemini, ale okazało się pojedynczą akcją bez aktywnego dialogu, Gemini zwraca `[CHIME_CONFIRM]` (dżingiel). W aktywnym dialogu potwierdza krótko słowami.
8. **Dygresja (*Tactful By-the-Way*):** tylko gdy temat dotyczy wszystkich obecnych i nawiązuje do rozmowy (pkt 1.1). Proponowany limit: najwyżej jedna na 10 minut.

#### Krok 6: Odpowiedź
1. **Mowa „od ogółu do szczegółu”:** pierwszy fragment tekstu z `generate_content_stream`, do pierwszego znaku interpunkcyjnego, trafia otwartym WebSocketem do **ElevenLabs Flash v2.5** (TTFS < 0,6 s, pkt 1.1). Głośnik węzła, który wygrał arbitraż, zaczyna mówić, zanim reszta odpowiedzi jest gotowa.
2. **Głos zapasowy:** gdy ElevenLabs nie działa albo skończył się limit, Alfred mówi głosem **Piper** (polski głos, CPU Newtona).
3. **Kontrola tuż przed wypowiedzeniem:** jeśli w trakcie generowania tryb się zaostrzył (np. weszła osoba obca), orkiestrator przerywa mowę i wysyła resztę kanałem prywatnym.
4. **`[CHIME_CONFIRM]`** → dżingiel z lokalnego bufora węzła, bez ElevenLabs.
5. **`---SIGNAL---`** → szczegóły (linki, tabele, zestawienia) bezgłośnie na kanał prywatny pytającego:
   * Przemek — Signal *Note to Self*;
   * Marta — powiadomienie w aplikacji Home Assistant na iPhonie, do czasu decyzji o jej kanale (U21, sekcja 6).
6. **Rozmowa zdalna w pomieszczeniu pytającego:** Alfred nie mówi. Odpowiedź idzie na zegarek lub Signal, a polecenia domowe potwierdza mignięciem światła (pkt 1.10).

### 3.3. Szczegółowy opis pozostałych podsystemów

#### A. Podział zasobów
Ten przydział **zastępuje opis z pkt 2.1**: tam Qwen na GPU robi także L2 i analizę Wingmana, a briefingi i zadania wsadowe są przypisane Athlonowi. Modele językowe do tych zadań działają na CPU Newtona (pkt 1.8), a Athlon tylko uruchamia zadania według harmonogramu.

| Zasób | Zadania | Uwagi |
| :--- | :--- | :--- |
| GPU RX 5500 XT 4 GB (Vulkan) | `whisper.cpp` (polecenia przed transkrypcją L1); mały model klasyfikujący ścieżki krytycznej (ok. 1–2 mld parametrów, Q4) | razem do ok. 3,5 GB VRAM — do zmierzenia. Jeśli się nie zmieszczą, klasyfikator przechodzi na CPU (gniazdo 1) |
| CPU, gniazdo 1 (20 rdzeni) | tracker osób, `ECAPA-TDNN`, bramka audio, orkiestrator, router Gemini, filtr na wyjściu, Redis, PostgreSQL, Piper | ścieżka krytyczna i percepcja mają pierwszeństwo |
| CPU, gniazdo 2 (20 rdzeni, dziś wolne) | model w tle (`llama.cpp`, MoE ok. 30B/A3B, Q4, ok. 6–12 tokenów/s — do zmierzenia): L2, Wingman, klasyfikacja faktów, streszczenia wiadomości, briefingi, `context:snapshot`; tryb awaryjny bez Gemini | proces przypięty do gniazda 2 i jego pamięci (NUMA) |
| RAM 512 GB | model w tle ok. 20–25 GB, bazy, bufory | duży zapas |
| Athlon II X4 | `signal-cli-rest-api`, mostki WhatsApp i Messenger (tylko odczyt), harmonogram zadań (`cron`), który uruchamia zadania na Newtonie | sam nie uruchamia modeli (brak AVX i SSE4.2) |
| QNAP TS-453D | Home Assistant + MCP, rejestrator nagrań z kamer, Jellyfin; kopia zapasowa baz Alfreda (propozycja, pkt 3.3.G) | nagrania mają kopię na Newtonie (VM TrueNAS) |

#### B. Pamięć L1–L3 i baza wiedzy `.md`
* **L1** — `Redis` (osobna instancja bez zapisu na dysk), okno 5 min: surowy przebieg rozmów z mówcą i strefą. Używana tylko lokalnie (synteza L2, analiza Wingmana). Nigdy nie opuszcza Newtona.
* **L2** — `PostgreSQL`: synteza bieżącej rozmowy (ok. 400 tokenów), osobno dla każdej strefy rozmowy (np. stół, biuro). Przechowywana do końca rozmowy i 24 h później. Może trafić do Gemini.
* **L3** — `PostgreSQL`: długoterminowe fakty.
  * **Zakres:** `HOUSEHOLD`, `PRIVATE:przemek` albo `PRIVATE:marta`.
  * **Flagi:** `RELATIVES` (dostępne dla rodziny), `HIDE_FROM_CHILDREN`, `CARETAKER` (potrzebne opiekunowi Romka).
  * Zakres i flagi nadaje model w tle (pkt 1.2, *Fail-Safe Private*); domownik może je zmienić.
* **Wyszukiwanie:**
  * pełnotekstowe: `tsvector` ze słownikiem polskim ispell/hunspell (PostgreSQL nie ma wbudowanego polskiego), ranking BM25 przez rozszerzenie (wybór przy implementacji; sprawdzić obsługę polskiej odmiany);
  * opcjonalnie wektorowe: `pgvector` i wielojęzyczny model osadzeń na CPU.
* **Archiwum wiadomości:** surowe wiadomości zostają lokalnie. Model w tle tworzy z nich streszczenia wątków i dni (`message_digests`), i tylko te streszczenia zwracają narzędzia dla Gemini.
* **Pliki Markdown** (`/opt/alfred/brain/`, wersjonowane w `git`):
  * `00_IDENTITY_AND_VOICE.md` — persona, *Progressive Elaboration*, dżingiel a potwierdzenie słowne, zasady mediatora i dygresji, warianty zachowania dla trybów (ładowana jest sekcja aktywnego trybu);
  * `01_PRIVACY_AND_MODES.md` — `STRICT_LOCAL`, kanały publiczne i prywatne, tryby i nakładki, twarde blokady, zasady Wingmana;
  * `02_HOUSEHOLD_PROFILE.md` — domownicy (Przemek, Marta, Romek), kot, robot, topologia mieszkania i piwnicy. Rejestr osób jest w bazie (pkt 4.2), nie w pliku;
  * `03_RECURRING_AND_SEASONAL.md` — przeglądy, ubezpieczenia, serwis kotła i klimatyzacji;
  * `04_ACTIVE_TASKS.md` — wspólne zadania i listy spraw;
  * `05_PRIVATE_PRZEMEK.md`, `06_PRIVATE_MARTA.md` — sejfy. Ładowane tylko dla kanału prywatnego właściciela albo na kanale publicznym w trybie `SOLO_<właściciel>`;
  * `07_CARE_ROMEK.md` — informacje dla opiekunów Romka (tryb `CARETAKER`), które przygotowują rodzice;
  * cotygodniowa konserwacja (`cron`, niedziela 03:00): archiwizacja odhaczonych zadań i `git commit`.
  * Ochrona sejfu Marty przed administratorem (U14) — otwarte (sekcja 6).

#### C. Węzły audio, wyświetlacze i automatyka
* **Węzły audio** (propozycja sprzętu, uzasadnienie i ceny: [docs/mikrofony.md](docs/mikrofony.md); schemat: [docs/img/schemat_audio.png](docs/img/schemat_audio.png)):

  | Węzeł | Sprzęt | Rodzaj | Uwagi |
  | :--- | :--- | :--- | :--- |
  | `tablet_entrance` | Xiaomi Pad 7 (planowany) | ciągły | kamera przednia rozpoznaje twarz; widok osobisty (pkt 1.2) |
  | `table_dining` | Jabra Speak2 40 + mini-PC pod blatem (propozycja) | ciągły | zbiera głos do 2,3 m; przycisk wyciszenia |
  | `office` | Dell Wyse J4105 + zestaw głośnomówiący | ciągły; w trakcie rozmowy zdalnej satelita | pkt 1.10 |
  | `kitchen` | Home Assistant Voice (propozycja) | satelita | z dala od okapu |
  | `rtv` | Home Assistant Voice (propozycja) | satelita | dialogi z TV nie trafiają do L1 |
  | `bedroom` | Home Assistant Voice (propozycja) | satelita | fizyczny wyłącznik mikrofonu |

  * **Oprogramowanie:**
    * hosty Linux (Wyse, mini-PC przy stole) i tablet: `edge_audio_daemon` (AEC sprzętowe w mikrofonie, `Silero VAD`, `openWakeWord`, bufor wtrąceń i dżingli);
    * satelity ESPHome: własna konfiguracja, która po słowie wybudzającym wysyła dźwięk prosto do bramki audio Alfreda. Zapasowo działają przez Assist w Home Assistant (protokół Wyoming).
  * **Słowo „Alfred”:** własne modele (`openWakeWord` i `microWakeWord`) trenowane na próbkach syntetycznych z polskich głosów i na nagraniach domowników. Test przy włączonym TV: ≤ 1 fałszywe wybudzenie na dobę na urządzenie (pkt 1.9).
  * **Alexy** (RTV, sypialnia) nie są częścią Alfreda, bo dźwięk z nich trafia tylko do chmury Amazona.
* **Tablet przy wejściu** (Xiaomi Pad 7, Fully Kiosk Browser): węzeł audio i widok osobisty (pkt 1.2 pkt 5). Widok osobisty widzi tylko Przemek lub Marta stojący sam przed ekranem; 3 s po odejściu tablet wraca do widoku wspólnego.
* **Wyświetlacze** (kanały publiczne):
  * `E1001` (wejście), `Ulanzi TC001` (salon) i `E1002` (biuro) pokazują treść zgodną z bieżącym trybem i nakładkami; ekrany e-papierowe obsługuje Larapaper na Dell Wyse (pkt 2.2);
  * `E1002` jest neutralny w trakcie wideorozmowy (pkt 1.10);
  * `Ulanzi` pokazuje „Przemek: rozmowa” i opcjonalnie wyciszenie mikrofonu przy stole.
* **Powiadomienia prywatne:** `notify_wingman(user_id, title, body, priority)`:
  * Przemek → Apple Watch (`notify.mobile_app_iphone_przemek`);
  * Marta → Garmin Venu 3S (`notify.mobile_app_iphone_marta`).
* **Automatyka:**
  * oświetlenie (Kincony T16M z PLC, kinkiety Hue);
  * kino (Denon, projektor na windzie, ekran, TV, dekoder, PS5);
  * klimat (Viessmann, podłogówka, AUX);
  * uzbrajanie alarmu (PLC, Modbus) i zamykanie Nuki.
  * Twarde blokady — pkt 1.4 i 4.3.
* **Robot Xiaomi:** Alfred czyta jego stan z Home Assistant na potrzeby trackera (krok 1).
* **Nagrania z kamer:** rejestrator na QNAP z kopią na Newtonie (VM TrueNAS); zasady w pkt 1.9. Alfred korzysta wyłącznie z obrazu na żywo. Nie ma narzędzia do odczytu, wyłączania ani usuwania nagrań.

#### D. Router Gemini i limity (implementacja pkt 1.7)
* **Konfiguracja** (plik YAML w repozytorium):
  * zadanie → model, poziom rozumowania, model zastępczy;
  * limity każdego modelu (zapytania i tokeny na minutę, zapytania na dzień);
  * budżet dzienny i miesięczny.
* **Liczniki** w Redis (`gemini:quota:<model>`), aktualizowane przy każdym wywołaniu:
  * przy ok. 90% limitu router przełącza model zawczasu;
  * model z wyczerpanym limitem dziennym jest wyłączony do odnowienia (ok. 9:00).
* **Rezerwa dla ścieżki krytycznej:** zadania w tle zużywają najwyżej np. 50% limitu każdego modelu. Zadania wsadowe idą przez *Batch API*.
* **Ostatni szczebel:** model lokalny (gniazdo 2), z krótszymi odpowiedziami i zapowiedzią trybu oszczędnego.
* **Wersje modeli:** przypięte w konfiguracji. Przy każdej odpowiedzi zapisywana jest wersja, która faktycznie odpowiedziała (`gemini_usage`). Po zmianie wersji uruchamia się zestaw testów regresji po polsku: persona, mówienie od ogółu do szczegółu, `[CHIME_CONFIRM]`, `---SIGNAL---`, zasady prywatności.
* **Pamięć podręczna** stałej części promptu (persona, zasady, definicje narzędzi).

#### E. Filtr na wyjściu i dziennik wysyłek (implementacja pkt 1.2)
* Każde wywołanie usługi chmurowej (Gemini, ElevenLabs, push) przechodzi przez jeden moduł, `egress_guard`. Pozostałe moduły nie mają bezpośredniego dostępu do internetu (lista dozwolonych adresów w zaporze VM).
* **Filtr blokuje:**
  * dosłowne fragmenty L1 i wiadomości (co najmniej 8 kolejnych słów zgodnych ze źródłem; wyjątek — bieżące polecenie);
  * kody i hasła (wzorce i lista sekretów);
  * współrzędne $(x, y)$ i identyfikatory biometryczne.
* **Dziennik `egress_log`:** czas, cel, model, rozmiar i wynik filtra, bez treści. Przechowywany 90 dni.
* ElevenLabs dostaje tylko tekst odpowiedzi Alfreda.

#### F. Tryb rozmowy zdalnej (implementacja pkt 1.10)
* **`call_detector` łączy sygnały:**
  * zasadę osoby samotnej (tracker i VAD);
  * obcy głos z głośników komputera przy biurku;
  * blok „zajęty” w kalendarzu służbowym Przemka (tylko wskazówka);
  * przycisk na biurku, skrót na zegarku albo polecenie *„Alfred, mam rozmowę”*.
* **Stan** w Redis: `call:active:<user_id>` (pomieszczenie, sygnały, od kiedy) i nakładka `REMOTE_AUDIENCE`.
* **Skutki** (pkt 1.10):
  * węzeł w pomieszczeniu rozmowy działa jak satelita;
  * pozostałe węzły odrzucają wypowiedzi rozmawiającej osoby;
  * Alfred nie mówi w tym pomieszczeniu, a przy biurku także w sypialni.
* **Dwie osoby w biurze:** zasada osoby samotnej nie zadziała. Najpewniejszy jest wtedy fizyczny przycisk na biurku (np. Zigbee).

#### G. Bezpieczeństwo, sieć i kopie zapasowe
* **Sieć:**
  * osobne VLAN-y bez dostępu do internetu: IoT (czujniki mmWave, Aqara, satelity ESPHome, Tapo) i kamery; do tego sieć zaufana;
  * chmura producentów kamer wyłączona;
  * `VM-AI-Context` łączy się z internetem tylko przez `egress_guard`, a Athlon — tylko z serwerami komunikatorów.
* **Szyfrowanie:** dyski Newtona (pkt 1.9), połączenia między usługami (TLS, klucze API ESPHome), sekrety poza repozytorium.
* **Twarde blokady** (pkt 1.4) działają w warstwie narzędzi i na białej liście usług HA, niezależnie od tego, co zwróci model.
* **Wstrzykiwanie poleceń** — krok 5 pkt 5.
* **Kopie zapasowe:**
  * **co:** bazy PostgreSQL (rejestr osób, L3, archiwum wiadomości, kalendarze) i pliki `brain/` — codziennie, szyfrowane;
  * **gdzie** (propozycja): na QNAP w mieszkaniu, czyli krzyżowo — nagrania z QNAP-a trafiają na Newtona, a bazy Alfreda z Newtona na QNAP. Kopia na tym samym serwerze nie chroni przed jego awarią;
  * **rotacja:** np. 30 dni, więc usunięte dane znikają z kopii najpóźniej po tym czasie;
  * L1 (Redis) nie jest kopiowana.

#### H. Kalendarze (implementacja pkt 1.11)
* Dla każdego źródła działa osobny konektor (`calendar_sources`), który synchronizuje kalendarz co 5–15 min (CalDAV, ICS albo API — zależnie od dostawcy).
* Konektor kalendarza służbowego zapisuje tylko `starts_at`, `ends_at` i `status`. Surowe dane z serwera przetwarza w pamięci i od razu odrzuca, bez logowania.
* Zakres i widoczność wpisów — pkt 1.11; dostęp przez narzędzie `get_calendar_events` (pkt 4.3).

---

## 4. Schemat Danych i Kontrakty Narzędziowe (Specyfikacja dla Agenta)

### 4.1. Struktury stanu w `Redis` (stan bieżący, L1, arbitraż)
* `apartment:mode` (`STRING`): `AWAY` | `SOLO_PRZEMEK` | `SOLO_MARTA` | `FAMILY` | `RELATIVES` | `GUESTS` | `STRANGERS` | `CARETAKER` | `INTRUSION`; `apartment:mode:since` (`STRING`, znacznik czasu).
* `apartment:overlays` (`SET`): `CHILDREN_PRESENT`, `REMOTE_AUDIENCE:<pomieszczenie>`.
* `apartment:present_people` (`SET`): tożsamości osób obecnych w mieszkaniu, bez kota i robota (źródło dla dygresji, Wingmana i trybu).
* `apartment:entities` (`HASH` entity_id → JSON `TrackedEntity`):
  * `entity_id`;
  * `kind`: `person` | `pet` | `robot` | `unknown`;
  * `identity`: `resident:przemek` | `resident:marta` | `resident:romek` | `family:<id>:<imię>` | `guest:<id>:<imię>` | `stranger:<nr>` | `pet:kot` | `robot:xiaomi`;
  * `category`: `resident` | `family` | `guest` | `stranger` (puste dla `pet` i `robot`);
  * `is_child`;
  * `identity_confidence` (0–1);
  * `identity_status`: `confirmed` | `uncertain`;
  * `identity_source`: `face` | `voice` | `nuki` | `door_handover` | `manual`;
  * `zone`;
  * `coords_xy` (brak w łazience);
  * `track_sources` (np. `["mmwave:M6", "camera:reolink"]`);
  * `activity`, `is_speaking`, `last_reid_ts`, `last_seen_ts`.
* `memory:l1:stream` (`STREAM` w instancji bez zapisu na dysk, przycinany do 5 min): `{ts, node, zone, speaker_entity_id, speaker_identity, text}`.
* `alfred:dialogue:<user_id>` (`STRING`, TTL 15 s): trwa wymiana zdań z Alfredem (wybór między dżinglem a potwierdzeniem słownym), osobno dla Przemka i Marty.
* `call:active:<user_id>` (`HASH`): `room`, `signals`, `since` (pkt 3.3.F).
* `context:snapshot` (`STRING`, JSON): kontekst gotowy do użycia z polami `built_at` i `mode_at_build`. Każdy element ma zakres widoczności i jest filtrowany przy użyciu.
* `audio:arbitration:<utterance_id>` (`HASH`, TTL 300 ms):
  * kandydaci `{node, snr_db, speaker_entity_id, distance_m, face_is_speaker}`;
  * węzły: `tablet_entrance`, `table_dining`, `office`, `kitchen`, `rtv`, `bedroom`;
  * kolejność rozstrzygania: najbliższy mówiącemu (według trackera) → wyższy SNR → twarz przed tabletem, tylko jeśli należy do mówiącego.
* `gemini:quota:<model>` (`HASH`): liczniki minutowe i dzienne, `exhausted_until`; `gemini:budget:<rrrr-mm>` (`HASH`): koszt narastająco.
* `wingman:cooldown:<user_id>` (`STRING`, TTL 180 s).
* `node:mute:<node>` (`STRING`): fizyczne wyciszenie mikrofonu węzła, jeśli węzeł je zgłasza.

### 4.2. Schemat tabel w `PostgreSQL` (`VM-AI-Context`)
* `persons` — rejestr wszystkich osób: `(person_id PK, identity_key UNIQUE, display_name, category ['resident'|'family'|'guest'|'stranger'], is_child BOOLEAN, can_wake BOOLEAN, relation, notify_service, vault_file, created_by, created_at, last_seen_at, delete_after)`.
  * `can_wake = true` wyłącznie dla Przemka i Marty (ograniczenie w bazie).
  * `delete_after`: Obcy — 24 h od ostatniego widzenia; zarejestrowani goście — 12 miesięcy (pkt 1.9).
* `biometric_profiles`: `(profile_id PK, person_id FK, modality ['face'|'voice'|'body'|'appearance'], embedding VECTOR(n), valid_until, source, updated_at)`.
  * `appearance` (ubiór) jest ważny w obrębie dnia lub wizyty;
  * profil głosu Romka odnawiany co ok. 3 miesiące.
* `memory_l2`: `(session_id PK, zone, started_at, updated_at, participants JSONB, active_topic, positions JSONB, rolling_summary TEXT, expires_at)`.
* `memory_l3`: `(fact_id PK, scope ['HOUSEHOLD'|'PRIVATE:przemek'|'PRIVATE:marta'], flags TEXT[] ['RELATIVES'|'HIDE_FROM_CHILDREN'|'CARETAKER'], owner_id, category, content TEXT, source, confidence, search_tsv TSVECTOR, embedding VECTOR NULL, created_at, expires_at)` — indeks `GIN` na `search_tsv`.
* `messages_archive` (tylko lokalnie, nigdy do narzędzi Gemini): `(msg_id PK, platform ['signal'|'whatsapp'|'messenger'], chat_id, chat_name, is_group BOOLEAN, sender_name, owner_user_id, scope, content TEXT, search_tsv TSVECTOR, sent_at)`.
* `message_digests` (dane zsyntetyzowane dla narzędzi): `(digest_id PK, platform, chat_id, chat_name, owner_user_id, scope, period_from, period_to, summary TEXT, facts JSONB, from_untrusted BOOLEAN, created_at)`.
* `calendar_sources`: `(source_id PK, owner_id, kind ['private'|'household'|'work_busy'], scope, provider, secret_ref, sync_interval)`.
* `calendar_events`: `(event_id PK, source_id FK, starts_at, ends_at, status ['busy'|'tentative'|'free'|'out_of_office'], title, location, notes, attendees JSONB, flags TEXT[])`. Dla źródeł `work_busy` kolumny `title`, `location`, `notes` i `attendees` są zawsze puste: pilnuje tego filtr przy imporcie i ograniczenie w bazie (wyzwalacz).
* `egress_log`: `(id, ts, destination ['gemini'|'elevenlabs'|'push'], model, purpose, bytes, tokens_in, tokens_out, blocked BOOLEAN, block_reason)` — bez treści, 90 dni.
* `gemini_usage`: `(day, model, model_version, purpose, requests, tokens_in, tokens_out, fallbacks, cost_est)`.
* `actions_log` — dziennik akcji zmieniających stan (HA, wiadomości): `(id, ts, requester_person_id, channel, tool, params_redacted JSONB, result, blocked BOOLEAN)`, 90 dni.

### 4.3. Kontrakty narzędziowe dla `Gemini` (`Function Calling`)

Dostępność narzędzi zależy od kanału odpowiedzi (pkt 1.2): na kanale publicznym od trybu i nakładek, na kanale prywatnym od tego, kto pyta. Filtry zakresu są w kodzie narzędzi (zapytania SQL), nie w prompcie.

| Narzędzie | Parametry | Kanał publiczny | Kanał prywatny | Polityka (`SafetyPolicy`) |
| :--- | :--- | :--- | :--- | :--- |
| `ha_mcp_call` | `domain`, `service`, `entity_id`, `data` | każdy tryb, w którym można wywołać Alfreda | tak | biała lista usług i encji; twarde blokady (niżej) |
| `get_presence` | `zone` (opcjonalnie) | wszystkie tryby oprócz `STRANGERS` | tak | tylko strefy i czynności; pozycje $(x, y)$ nigdy nie trafiają do Gemini |
| `search_memory_l3` | `query`, `limit=5` | `SOLO_*`: `HOUSEHOLD` i sejf właściciela; `FAMILY`: `HOUSEHOLD`; `RELATIVES`: flaga `RELATIVES`; `CARETAKER`: flaga `CARETAKER` (i `RELATIVES`, gdy opiekunem jest rodzina); `GUESTS`, `STRANGERS`: niedostępne. Nakładka `CHILDREN_PRESENT` odfiltrowuje `HIDE_FROM_CHILDREN` | `HOUSEHOLD` i sejf pytającego | fakty z L3 to dane zsyntetyzowane |
| `search_message_digests` | `query`, `platform`, `chat_name`, `days_back=7` | `SOLO_*`: streszczenia właściciela; `FAMILY`: tylko `HOUSEHOLD`; pozostałe tryby: niedostępne | streszczenia pytającego i `HOUSEHOLD` | wyłącznie `message_digests`, nigdy surowa treść; streszczenia z `from_untrusted` trafiają do bloku danych niezaufanych (pkt 3.2, krok 5) |
| `get_calendar_events` | `calendar ['household'\|'private'\|'work_busy']`, `owner`, `date_from`, `date_to` | `household`: według trybu (w `GUESTS` tylko wydarzenia wspólne z obecnymi gośćmi, w `STRANGERS` niedostępne); `private`: tylko w `SOLO_<właściciel>`; `work_busy`: `SOLO_*`, `FAMILY` | `household` oraz własne `private` i `work_busy` | `work_busy` zwraca tylko `{starts_at, ends_at, status}` |
| `send_signal_message` | `recipient`, `text`, `confirmed_by_voice` | `SOLO_*`, `FAMILY` | tak | autonomicznie tylko `note_to_self`; do małżonka — po potwierdzeniu głosowym; pozostali odbiorcy zablokowani (*Read-Only*) |
| `manage_person` | `action ['register'\|'update'\|'set_category'\|'forget']`, `entity_id`, `name`, `category`, `is_child`, `relation` | każdy tryb, w którym można wywołać Alfreda | tak | wywołuje tylko Przemek lub Marta; wiąże wektory twarzy, głosu i wyglądu śladu z rejestrem osób; `forget` usuwa biometrię |
| `get_utility_meters` | `meter_type ['power_3phase'\|'gas'\|'water'\|'all']` | `SOLO_*`, `FAMILY` | tak | odczyt liczników z HA |
| wyszukiwarka (wbudowane *grounding* Gemini) | — | wszystkie tryby | tak | zapytanie powstaje z danych zsyntetyzowanych |

**Twarde blokady `ha_mcp_call`** (zawsze `SecurityViolationError`):
* rozbrojenie alarmu (`alarm_control_panel.alarm_disarm`) i każdy zapis do rejestrów alarmu w PLC poza uzbrojeniem;
* otwarcie lub odryglowanie zamka Nuki (`lock.unlock`, `lock.open`);
* **propozycje do potwierdzenia (U19):**
  * otwieranie drzwi przez domofon, jeśli zostanie zintegrowany;
  * wyłączanie linii lub czujek alarmu;
  * wyłączanie kamer, nagrywania i czujników mmWave;
  * temperatura poza zakresem (np. ogrzewanie 16–24 °C, klimatyzacja 18–28 °C);
  * ruch windy projektora, gdy projektor jest włączony albo stygnie.

---

## 5. Plan Wdrożenia (Kolejność prac dla Agenta Budującego)

Testy scenariuszy prywatności powstają od pierwszego modułu i są rozbudowywane w każdym kolejnym (pkt 1.9).

**Etap 0 — fundamenty (bez chmury)**

1. **Moduł 1: Infrastruktura.**
   * `VM-AI-Context`: PostgreSQL; Redis z osobną instancją L1 bez zapisu na dysk; `whisper.cpp` i mały klasyfikator na GPU (Vulkan); model w tle przypięty do gniazda 2.
   * Sieć i bezpieczeństwo: VLAN-y, lista dozwolonych adresów, szyfrowanie dysków, sekrety, kopie zapasowe (krzyżowo QNAP ↔ Newton).
   * Athlon: `signal-cli-rest-api`, mostki WhatsApp i Messenger (tylko odczyt), `cron`.
2. **Moduł 2: Rejestr osób, konfiguracja i polityki.**
   * Tabele `persons` i `biometric_profiles`.
   * Konfiguracja mieszkania: strefy, węzły, czujniki, kot, robot.
   * `SafetyPolicy` (twarde blokady, biała lista HA) oraz `egress_guard` z `egress_log` — gotowe, zanim cokolwiek trafi do chmury.

**Etap 1 — percepcja**

3. **Moduł 3: Tracker osób i tryby.**
   * Kalibracja Reolinka (siatka punktów na podłodze), YOLO-Pose, twarze, wektor wyglądu, ponowna identyfikacja.
   * Dahua tylko przy drzwiach, twarz z tabletu, Nuki jako źródło tożsamości.
   * Bilans osób, kot i robot.
   * Silnik trybów i nakładek; symulator śledzonych osób do testów.
4. **Moduł 4: Czujniki mmWave.**
   * Pilotaż na M1 i M2 (szkło) oraz M4 (g-k): strefy i wykluczenia.
   * Zakup i montaż pozostałych czujników, łączenie śladów z kamerą.
   * Alert z M1 przy uzbrojonym alarmie.

**Etap 2 — dźwięk**

5. **Moduł 5: Węzły audio i bramka.**
   * `edge_audio_daemon` (Wyse, mini-PC przy stole, tablet) i satelity ESPHome (aneks, RTV, sypialnia).
   * Modele słowa „Alfred”, `audio_gateway` i arbitraż, kolejki `whisper.cpp`.
   * `ECAPA-TDNN` powiązane z trackerem; odrzucanie głosu Alfreda i TV; L1.
6. **Moduł 6: Tryb rozmowy zdalnej.** `call_detector`, przycisk na biurku, nakładka `REMOTE_AUDIENCE`. Testy: żaden fragment rozmowy nie trafia do L1, L2 ani L3.

**Etap 3 — ścieżka krytyczna (pierwsza działająca wersja)**

7. **Moduł 7: Bramka tożsamości i szybka ścieżka lokalna.** Weryfikacja mówcy, sygnał „słucham” tylko przy domownikach, klasyfikator na GPU, intencje HA po polsku, dżingiel, wtrącenia.
8. **Moduł 8: Kontekst i Gemini.**
   * `context:snapshot` (tło) i `brain_loader` według kanału.
   * Router Gemini: modele, poziomy, limity, model zastępczy, budżet, przypięte wersje, testy regresji.
   * Pętla narzędziowa z HA MCP, mediator, dygresje, ochrona przed wstrzykiwaniem poleceń.
9. **Moduł 9: Odpowiedź.** Strumieniowanie do ElevenLabs Flash v2.5, Piper jako zapas, `[CHIME_CONFIRM]`, `---SIGNAL---`, kontrola tuż przed wypowiedzeniem, router powiadomień `notify_wingman`.

**Etap 4 — tło i pamięć**

10. **Moduł 10: Model w tle.**
    * L2, wyzwalacze Wingmana, klasyfikacja faktów (zakresy i flagi), L3 z polskim wyszukiwaniem.
    * Streszczenia wiadomości, briefingi.
    * Odpowiedzi po wyczerpaniu limitów Gemini.
11. **Moduł 11: Wiadomości i kalendarze.** Archiwum Signal, WhatsApp i Messenger, `message_digests`, konektory kalendarzy z filtrem kalendarza służbowego.

**Etap 5 — interfejsy**

12. **Moduł 12: Tablet i wyświetlacze.** Widok osobisty na tablecie, treści `E1001`, `E1002` i `Ulanzi` według trybu, propozycje uzbrojenia alarmu, zdarzenia domofonu.

**Etap 6 — odbiór**

13. **Moduł 13: Testy końcowe.**
    * Scenariusze prywatności: tryby, kanały, dzieci, rozmowy zdalne, gość lub TV mówiące „Alfred”, sąsiad na korytarzu, kot sam w domu, robot w trakcie sprzątania, zmiana trybu w trakcie odpowiedzi.
    * Pomiary opóźnień według pkt 1.9 i obciążenie przy 12 osobach.

**Pierwsza wersja (MVP):** moduły 1–9 oraz L2 z modułu 10. Alfred słyszy, wie, kto jest w domu, odpowiada głosem i steruje domem. Wybór dodatkowych funkcji (F1–F17) — sekcja 6.

---

## 6. Otwarte kwestie

| Nr | Temat | Do ustalenia | Gdzie |
| :--- | :--- | :--- | :--- |
| 1 | Mikrofony | gniazdko i kabel sieciowy przy stole; co z Alexami; strona łóżka dla satelity; satelita w kuchni na blacie czy na szafkach | pkt 3.3.C, [docs/mikrofony.md](docs/mikrofony.md) |
| 2 | Czujniki mmWave | zatwierdzenie propozycji (warianty: 4, 5 albo 7 szt.); zasilanie (gniazdka, PoE); położenie wanny lub prysznica (M4) | pkt 2.2, [docs/czujniki-mmwave.md](docs/czujniki-mmwave.md) |
| 3 | Kot i robot | miejsca kota (kuweta, miski, legowisko); stacja dokująca robota; czy integracja HA podaje pozycję robota | pkt 1.6, 3.2 krok 1 |
| 4 | Nagrania z kamer | retencja (propozycja: Reolink 7 dni, Dahua 72 h); czy Tapo też nagrywa na QNAP; maska prywatności Dahua; czy chmura producentów jest wyłączona | pkt 1.9 |
| 5 | Kalendarze | dostawcy (Google, iCloud, Exchange); zakres zajętości służbowej; zgoda na użycie zajętości z kalendarzy prywatnych do wspólnego planowania | pkt 1.11 |
| 6 | Sejf Marty (U14) | jak chronić sejf Marty przed odczytem przez administratora i przed historią gita | pkt 3.3.B |
| 7 | Twarde blokady (U19) | zatwierdzenie listy propozycji | pkt 4.3 |
| 8 | Kanał tekstowy Marty (U21) | Signal (osobne urządzenie połączone albo numer Alfreda) czy powiadomienia w aplikacji HA | pkt 3.2 krok 6 |
| 9 | Goście (U17) | jak informować gości o nasłuchu | pkt 1.1 |
| 10 | Tryb opiekuna | czy zaufana rodzina może wydawać proste polecenia | pkt 3.2 krok 3 |
| 11 | Czujniki dymu, czadu i zalania | zakup i włączenie do pilnych alarmów | — |
| 12 | Domofon Aco | czy i jak go zintegrować (zdarzenia tak, otwieranie nie) | pkt 4.3 |
| 13 | Modele Gemini | które modele i poziomy są dostępne w projekcie (Argon albo Hydrogen, `xhigh`) | pkt 1.7 |
| 14 | GPU | czy `whisper.cpp` i klasyfikator zmieszczą się w 4 GB VRAM; ewentualnie wymiana karty | pkt 3.3.A |
| 15 | Opis w pkt 2.1 | przydział GPU (Qwen do L2 i Wingmana) i rola Athlona; pkt 3.3.A je zastępuje — czy poprawić też 2.1 | pkt 2.1 |
| 16 | Pozycje urządzeń | Alexa w sypialni, `E1001`, Dell Wyse | pkt 2.2 |
| 17 | Funkcje do pierwszej wersji | wybór z F1–F17 (propozycja: F1, F3, F6, F7, F11, F16) | [docs/analiza-sekcji-1.md](docs/analiza-sekcji-1.md) |

---

## 7. Słownik pojęć

* **Newton** — główny serwer w serwerowni na Politechnice (pkt 2.1).
* **Kanał publiczny** — głos w mieszkaniu, `E1001`, `E1002`, `Ulanzi TC001` i tablet bez rozpoznanego domownika. Obowiązują na nim ograniczenia trybu mieszkania. **Kanał prywatny** — zegarek, Signal 1:1 lub *Note to Self* i tablet z rozpoznaną twarzą domownika (pkt 1.2).
* **Tryb mieszkania** — wynika z najmniej zaufanej kategorii wśród obecnych osób. **Nakładka** — dodatkowe ograniczenie trybu (`CHILDREN_PRESENT`, `REMOTE_AUDIENCE`).
* **Kategoria osoby** — Domownicy, Rodzina, Goście albo Obcy. **`is_child`** to cecha, nie kategoria (pkt 1.6).
* **Ślad (`TrackedEntity`)** — śledzony obiekt (osoba, kot, robot) z pozycją i tożsamością.
* ***Sticky identity*** — tożsamość przypisana do śladu, która idzie za nim także tam, gdzie nie ma kamer.
* **Ponowna identyfikacja** — okresowe potwierdzanie tożsamości śladu.
* **Bilans osób** — zasada, że nowa osoba może się pojawić tylko w drzwiach wejściowych (pkt 3.2, krok 1).
* **L1 / L2 / L3** — surowa transkrypcja (5 min, tylko w RAM) / synteza bieżącej rozmowy / długoterminowa pamięć faktów.
* **Dane zsyntetyzowane** — streszczenia, fakty, stanowiska i odpowiedzi przygotowane lokalnie. Tylko one mogą trafić do chmury (pkt 1.2).
* **`STRICT_LOCAL`** — dane, które nigdy nie opuszczają infrastruktury lokalnej (pkt 1.2).
* **Sejf** — prywatne dane jednego dorosłego domownika (`PRIVATE:<user_id>`, pliki `05` i `06`).
* **Ścieżka krytyczna / tło** — przetwarzanie po wywołaniu Alfreda, na którego wynik ktoś czeka / całe pozostałe przetwarzanie (pkt 1.8).
* **Kontekst gotowy do użycia** (`context:snapshot`) — zsyntetyzowany stan domu, który tło przygotowuje dla ścieżki krytycznej.
* **Węzeł ciągły / satelita** — węzeł audio, który wysyła każdą wykrytą mowę / dopiero to, co padnie po słowie „Alfred” (pkt 3.3.C).
* **Model zastępczy** — model Gemini używany po wyczerpaniu limitu modelu domyślnego (pkt 1.7).

---

## 8. Historia zmian

| Wersja | Data | Zmiany |
| :--- | :--- | :--- |
| 2.8 | 2026-12-14 | Pierwsza pełna wersja dokumentu. |
| 2.9 | 2026-12-15 | **Sekcja 1:** Romek jako domownik; kategorie osób (Domownicy, Rodzina, Goście, Obcy) i cecha `is_child`; śledzenie każdej osoby czujnikami mmWave, z tożsamością z kamer i głosu; do chmury trafiają tylko dane zsyntetyzowane, przez filtr na wyjściu; ograniczenia tylko na kanałach publicznych; 9 trybów mieszkania i 2 nakładki; modele Gemini, poziomy rozumowania i model zastępczy; ścieżka krytyczna i tło; wymagania niefunkcjonalne; wideorozmowy; kalendarze (pkt 1.11); kot i robot. **Sekcja 2:** rzut i plany mieszkania, pomieszczenia, ściany i czujniki; Dahua poza mieszkaniem; nazwa „Newton”; nagrania z kamer na QNAP z kopią na Newtonie; planowane węzły audio. **Sekcje 3–5:** przepisane zgodnie z sekcjami 1–2. **Nowe sekcje:** 6 (otwarte kwestie), 7 (słownik pojęć), 8 (historia zmian). Analizy i plany: katalog [docs/](docs/README.md). |
