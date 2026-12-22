# DESIGN DOCUMENT: ALFRED — Hybrydowy, Prywatny Asystent Domowy (Concierge / Majordomus)

**Wersja dokumentu:** 2.85 (pełna specyfikacja: wymagania, sprzęt i topologia, architektura i przebieg end-to-end, dane i kontrakty narzędzi, plan wdrożenia, otwarte kwestie; historia zmian — sekcja 8)  
**Data:** 2026-12-16  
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
  * Biometria Marty (twarz, głos, sylwetka) i jej świadoma zgoda na ciągły nasłuch i zasady sejfów są potrzebne od pierwszego dnia — inaczej HPS uzna ją za Obcą i zaostrzy tryb mieszkania (U1). Pozostałe elementy profilu Marty (sejf, kanał tekstowy, Wingman) mogą dojść później: baza danych, pliki i router powiadomień są sparametryzowane pod `user_id` (`przemek` / `marta`), więc to kwestia konfiguracji, a nie kodu.
* **Kategorie osób:** Alfred rozróżnia **Domowników** (Przemek, Marta, Romek), **Rodzinę**, **Gości** i **Obcych** (np. kurier, fachowiec, każda osoba nierozpoznana). Niezależnie od kategorii osoba może być **Dzieckiem** (Romek, a także dzieci rodziny i gości). Zasady dla kategorii — pkt 1.6.
* **Wyłączność wywoływania głosowego (*Resident-Only Wake Authorization*):**
  * **Głosowo wywołać Alfreda (hasłem *„Alfred...”*) mogą wyłącznie osoby z listy uprawnionych:** Przemek i Marta (dostęp pełny) oraz osoby, które Przemek lub Marta dodadzą z dostępem podstawowym, np. siostra: proste polecenia domowe i pytania z wiedzy ogólnej (pkt 1.6). Dostęp głosowy do pamięci domu (L1–L3) i danych prywatnych mają tylko Przemek i Marta.
  * Każde wykrycie słowa wybudzającego jest natychmiast weryfikowane przez bramkę tożsamości (głos dopasowany w HPS-ie i powiązanie mówcy ze śledzoną osobą `TrackedPerson`, pkt 1.6).
  * Jeśli hasło *„Alfred”* wypowie ktokolwiek spoza listy (Romek lub inne dziecko, członek rodziny, gość, osoba obca) albo padnie ono z telewizora, system **ignoruje wywołanie** (brak reakcji głosowej i brak odtwarzania fillera/dżingla). Dopiero po wywołaniu przez osobę z listy Alfred wchodzi w interakcję i może zwracać się bezpośrednio również do pozostałych obecnych.
  * **Dwa poziomy pewności (U2):** pełne uprawnienia tylko wtedy, gdy zgadzają się głos i pozycja mówcy (kamera, mmWave albo kierunek głosu). Gdy potwierdzony jest tylko głos, Alfred wykonuje proste polecenia domowe, ale nie ujawnia danych z sejfów ani spraw domowych. Chroni to przed odtworzeniem nagrania głosu domownika, np. z głośnika telefonu.
  * Słowo wybudzające obejmuje formy *„Alfred”* i *„Alfredzie”* (wołacz). Profile głosu dostosowują się do zmian, np. chrypki albo przeziębienia.
  * **„Naciśnij i mów” na iPhonie (F23):** zamiast słowa „Alfred” Przemek i Marta mogą użyć skrótu na swoim iPhonie (przycisk czynności, przycisk na ekranie blokady albo widżet) i powiedzieć polecenie do telefonu, w domu i poza nim. Nagranie z bliska jest lepiej rozpoznawane, a odpowiedź przychodzi kanałem prywatnym, na telefon albo zegarek; na głos w pomieszczeniu tylko na prośbę i zgodnie z trybem mieszkania. Telefon jest przypisany do osoby, a głos jest dodatkowo weryfikowany (pkt 3.2, krok 3; szczegóły — pkt 3.3.C).
* **Śledzenie wszystkich osób w mieszkaniu (*Unified Multi-Entity Tracking*):**
  * Śledzeniem i rozpoznawaniem tożsamości zajmuje się **HPS** (*Home Positioning System*) — osobny system, który działa niezależnie od Alfreda (pkt 3.3.L, [DESIGN-hps.md](DESIGN-hps.md)); Alfred korzysta z jego wyników.
  * Każda osoba przebywająca w mieszkaniu — domownicy, rodzina, goście i osoby obce — jest śledzona **na bieżąco** jako obiekt `TrackedPerson`. Czujniki mmWave w każdym pomieszczeniu prowadzą ślad pozycji każdej osoby, a kamery i głos przypisują do tego śladu tożsamość (*sticky identity*). Szczegóły — pkt 1.6. Każdy obiekt zawiera:
    1. **Tożsamość i kategorię (`identity`, `category`):** `resident:przemek`, `resident:marta`, `resident:romek`, `family:<id>:<imię>`, `guest:<id>:<imię>` (z rejestru tożsamości HPS-u) lub `stranger:<nr>` (osoba obca lub nierozpoznana); do tego flaga `is_child` i pewność identyfikacji (`identity_confidence`).
    2. **Lokalizacja (`zone` & `coords_xy`):** Strefa (`wejscie`, `salon`, `rtv`, `kuchnia`, `balkon`, `lazienka`, `schowek`, `pokoj_dziecka`, `biuro`, `sypialnia`) oraz współrzędne $(x, y)$ na rzucie mieszkania (pkt 2.2). Otwarta przestrzeń salonu jest podzielona na obszary: wejście (przy drzwiach), kuchnia (aneks ze stołem), RTV (telewizor i narożnik) i salon (reszta) — te same wartości dostaje Home Assistant ([DESIGN-hps.md](DESIGN-hps.md), rozdz. 4.1). Dokładniejsze miejsce (np. „przy płycie”, „przy stole”) wynika ze współrzędnych i planu mebli. W łazience zapisywana jest tylko strefa, bez pozycji.
    3. **Aktualna czynność (`activity`):** Wyznaczana lokalnie z pozy ciała (`YOLO-Pose`), strefy i stanu urządzeń HA (np. `cooking`, `working_at_desk`, `watching_tv`, `dining_talking`, `entering_exiting`).
    4. **Kto aktualnie mówi (`active_speaker`):** Powiązanie każdej wypowiedzi z osobą mówiącą (**Speaker-to-Location Binding**) poprzez fuzję biometrii głosu (wektor głosu z Alfreda dopasowany w HPS-ie), mikrofonu kierunkowego aktywnego węzła oraz pozycji $(x, y)$.
* **Rola Mediatora i Fact-Checkera w dyskusjach:**
  * Alfred prowadzi ciągły, lokalny nasłuch kontekstowy rozmów (zapisywany wyłącznie lokalnie w buforach L1/L2 na serwerze na Politechnice) w całym salonie z aneksem i przedpokojem, w biurze, w sypialni (D3) i w pokoju Romka (mikrofon kamery Tapo: polecenia i ciągła transkrypcja); łazienka nie ma mikrofonów (pkt 3.3.C). Tryb prywatny (*„Alfred, tryb prywatny”*) wstrzymuje ciągły nasłuch — zostaje tylko wykrywanie słowa wybudzającego; gość, który go chce, prosi o niego domownika (pkt 1.2 pkt 7).
  * Kiedy w trakcie ożywionej dyskusji (między Przemkiem a Martą lub przy stole z gośćmi) Przemek lub Marta wywoła Alfreda (np. *„Alfred, kto ma rację?”*, *„Alfred, co Ty o tym sądzisz?”*, *„Alfred, sprawdź jak to było”*), Alfred:
    1. Wykorzystuje przebieg bieżącej rozmowy: wie, o czym była mowa przez ostatnie minuty i jakie stanowiska zajęli rozmówcy. Stanowiska stron syntetyzuje lokalnie w tle (**L2**); do chmury trafia wyłącznie ta synteza, nigdy surowa transkrypcja z **L1** (pkt 1.2).
    2. Zachowuje się jak **taktowny mediator i bezstronny fact-checker**: weryfikuje fakty (z wyszukiwarki, kalendarza lub — w zakresie dozwolonym na głos w bieżącym trybie mieszkania — z pamięci L3 i archiwum wiadomości), porządkuje argumenty obu stron i udziela zwięzłej, dyplomatycznej odpowiedzi bez faworyzowania żadnego z rozmówców.
    3. **Rozstrzyga fakty, nie relacje (U6):** sprawdza to, co da się sprawdzić (daty, kwoty, definicje), z jednakową dokładnością dla obu stron. Mówi, czego nie jest pewien, a źródła wysyła kanałem prywatnym. Przy sporach emocjonalnych i osobistych (zwłaszcza między małżonkami) oraz przy tematach krępujących dla gości łagodnie odmawia albo uspokaja sytuację.
* **Kontekstowa dygresja proaktywna (*Tactful By-the-Way*):**
  * Po udzieleniu odpowiedzi na wywołanie Przemka lub Marty, Alfred może opcjonalnie dodać na końcu jedno krótkie zdanie proaktywne (np. *„A tak przy okazji, skoro wspominacie o piątku — pamiętajcie o wspólnym wyjściu na kolację o 19:00”*).
  * **Trzy twarde warunki dla dygresji:**
    1. **Warunek wspólnego audytorium (*All-Present Audience Rule*):** Temat dygresji musi dotyczyć i być w pełni jawny dla **wszystkich osób aktualnie obecnych w mieszkaniu** (`present_people`). Jeśli w domu są goście (np. Tomek i Kasia), dygresja może dotyczyć wyłącznie sprawy wspólnej dla domowników **i** tych konkretnych gości (np. wspólnego wyjścia z nimi lub neutralnej sprawy logistycznej).
    2. **Warunek powiązania tematycznego (*Topical Relevance*):** Dygresja musi logicznie nawiązywać do bieżącego wątku rozmowy (brak losowych wtrąceń nie na temat).
    3. **Warunek stosowności (U7):** najwyżej jedna dygresja na 30 minut, nigdy w trakcie emocjonalnej wymiany zdań i nigdy o zdrowiu, finansach ani relacjach konkretnych osób. Domownik może je wyłączyć (*„Alfred, dziś bez dygresji”*).
* **Styl komunikacji, szybkość reakcji i potwierdzenia (*Progressive Elaboration* & *Earcons*):**
  * **Mówienie „od ogółu do szczegółu” (*Progressive Elaboration*):** Każda wypowiedź głosowa jest budowana od krótkiej konkluzji w **Zdaniu 1** (6–10 słów — np. *„Tak, w piątek wieczorem macie wolne.”*), po którym następują **1–2 zdania rozwinięcia** (np. *„Ostatni wpis we wspólnym kalendarzu kończy się o siedemnastej.”*). Dzięki temu pierwszy fragment tekstu trafia do syntezy **ElevenLabs Flash v2.5 WS** natychmiast po pierwszym znaku interpunkcyjnym, skracając czas do pierwszego słowa (**TTFS**, liczony od pierwszego fragmentu tekstu z Gemini) poniżej `0,6 s`. Cele opóźnień dla całej ścieżki — pkt 1.9.
  * **Potwierdzenia prostych poleceń (Dżingiel / Earcon vs Słowo):**
    * **Pojedyncze, proste polecenia wykonawcze (*One-Shot Action* — brak otwartej wymiany zdań):** Gdy Przemek lub Marta wydaje izolowaną komendę automatyki (np. *„Alfred, zgaś światło w kuchni”*, *„Alfred, opuść ekran”*, *„Alfred, zamknij drzwi”*) i w ciągu ostatnich 15 sekund nie toczyła się bezpośrednia rozmowa z Alfredem, Alfred po wykonaniu akcji może odpowiedzieć wyłącznie krótkim, dyskretnym **dźwiękiem potwierdzającym (dżingiel / earcon `confirm_chime.wav`)** z lokalnego bufora RAM — bez zbędnego gadania (chyba że akcja się nie powiodła lub wymaga wyjaśnienia).
    * **Aktywna wymiana zdań z Alfredem (*Active Dialogue Turn*):** Gdy trwa wieloturowa rozmowa/wymiana z Alfredem (np. *„Alfred, przygaś tutaj... a jeszcze wyłącz telewizor”*), Alfred rezygnuje z samego dżingla i potwierdza naturalnym, krótkim zwrotem mówionym (np. *„Zrobione.”*, *„Już wyłączam.”*, *„Załatwione.”*).
  * **Kanał tekstowy (Signal + Smartwatch):** Szczegółowe raporty, porównania, linki, podsumowania wątków grupowych, szkice wiadomości oraz dyskretne podpowiedzi (*Silent Wingman*). Zero czytania linków, tabel ani długich list na głos.
* **Polszczyzna (U8, D2):**
  * Alfred poprawnie odmienia polskie imiona domowników, rodziny i gości (np. *Przemek — Przemka — Przemkowi — z Przemkiem — Przemku*, *Marta — Marty — Marcie — z Martą — Marto*, *Romek — Romka — Romkowi — Romku*) i zna ich rodzaj gramatyczny. Formy przypadków i wołacz są zapisane w rejestrze osób (pkt 4.2). Generuje je lokalnie analizator morfologiczny (np. Morfeusz 2), a domownik może je poprawić.
  * Liczy się efekt: w odpowiedziach Alfreda imiona są odmienione poprawnie i naturalnie, w formach, których używają domownicy (np. *Romek*, nie *Roman*). Dlatego do Gemini trafiają prawdziwe imiona, bez zamiany na pseudonimy — zamiana utrudniałaby naturalną odmianę (D2). Odmianę sprawdzają testy regresji po każdej zmianie modelu (pkt 3.3.D).
  * Dla każdej osoby można ustawić formę zwracania się („ty” albo „Pan/Pani”). Do nierozpoznanych osób Alfred zwraca się formami neutralnymi. Witanie gości po imieniu jest włączane osobno dla każdej osoby, bo rozpoznawanie twarzy bywa dla gości niepokojące.
* **Naturalna rozmowa (U9, po etapie 4):** przerwanie Alfreda w pół zdania (*„Alfred, stop”*), krótkie okno, w którym ta sama zweryfikowana osoba mówi dalej bez słowa wybudzającego, ściszanie Denona, gdy Alfred mówi, i cichszy głos w nocy.

### 1.2. Wymagania prywatności, izolacji i bezpieczeństwa (`STRICT_LOCAL` & `EYES_ONLY`)
1. **Co nigdy nie opuszcza infrastruktury lokalnej / VPN (`STRICT_LOCAL`):**
   * surowy dźwięk z mikrofonów i obraz z kamer, w tym nagrania z dźwiękiem (QVR Pro na QNAP, kopia zapasowa na Newtonie), nagrania z „naciśnij i mów” i notatki głosowe,
   * **surowe transkrypcje rozmów** — bufor L1 i każdy dosłowny zapis wypowiedzi,
   * **surowa treść wiadomości** (Signal, WhatsApp, Facebook Messenger oraz e-maile przekazane Alfredowi — pkt 1.13), także wiadomości głosowe i ich transkrypcje,
   * dane biometryczne i identyfikacyjne wszystkich osób: wektory twarzy, głosu, sylwetki i wyglądu,
   * surowa telemetria śledzenia (pozycje $(x, y)$ z kamer i czujników mmWave),
   * kody dostępu i hasła (alarm, Nuki, konta),
   * zdjęcia, skany i pliki paragonów oraz faktur (pkt 1.13),
   * tytuły, opisy, uczestnicy i linki spotkań z kalendarza służbowego Przemka — Alfred w ogóle ich nie przechowuje (pkt 1.11).
2. **Co może trafić do chmury (Gemini, ElevenLabs, powiadomienia push):**
   * informacje **zsyntetyzowane**: streszczenia, wyciągnięte fakty, stanowiska rozmówców, odpowiedzi;
   * treść polecenia, które Przemek lub Marta skierowali bezpośrednio do Alfreda — także tekst rozpoznany z notatki głosowej i z „naciśnij i mów”.
   * Syntezę surowych danych wykonują lokalne modele na Newtonie, w tle (pkt 1.8); chmura dostaje wyłącznie wynik syntezy.
   * Dane z sejfów mogą trafić do Gemini jako dane zsyntetyzowane, ale tylko w zapytaniach właściciela sejfu: na jego kanale prywatnym albo na kanale publicznym w trybie `SOLO_<właściciel>` (D1).
   * **Kontrola na wyjściu:** każde zapytanie do chmury przechodzi przez deterministyczny filtr, który blokuje dosłowne fragmenty transkrypcji L1 i wiadomości (np. ciągi co najmniej 8 kolejnych słów zgodnych ze źródłem, z wyjątkiem bieżącego polecenia) oraz kody dostępu. Każde wywołanie trafia do dziennika wysyłek (czas, model, cel, rozmiar).
3. **Kanały publiczne i prywatne:**
   * Ograniczenia trybów mieszkania (pkt 4) dotyczą wyłącznie **kanałów publicznych**: głosu w mieszkaniu oraz tabletu, przed którym nie rozpoznano domownika. Status Alfreda publikowany dla innych urządzeń (pkt 3.3.K) jest zawsze neutralny: bez imion i treści.
   * **Kanały prywatne** — zegarek (*Silent Wingman*), rozmowa 1:1 z Alfredem na Signalu (pkt 1.5), odpowiedzi na „naciśnij i mów” na iPhonie (pkt 1.1) i tablet z rozpoznaną twarzą domownika (pkt 5) — zawsze mogą przekazać odbiorcy dane `HOUSEHOLD` i jego własny sejf, niezależnie od trybu mieszkania.
   * Gdy na kanale publicznym nie wolno czegoś powiedzieć, Alfred domyślnie odpowiada kanałem prywatnym (*„Wysłałem Ci na zegarek”*). Pytający domownik może się zgodzić na odpowiedź na głos (*„możesz powiedzieć na głos”*), ale tylko dla danych `HOUSEHOLD` i własnego sejfu, nigdy dla sejfu małżonka i nigdy w trybach `STRANGERS` i `INTRUSION` (U12).
4. **Tryby mieszkania dla kanałów publicznych (`APARTMENT_SOCIAL_MODE`):**
   * Tryb jest wspólny dla całego mieszkania i wynika ze śledzenia osób (pkt 1.6): klasę obecności wyznacza HPS (pkt 3.3.L), a Alfred stosuje do niej zasady z tabeli poniżej i dokłada nakładki. Wyznacza go **najmniej zaufana kategoria wśród obecnych**: Obcy < Goście < Rodzina < Domownicy. Osoba stojąca w otwartych drzwiach wejściowych liczy się jako obecna.
   * Osoba nierozpoznana to **Obcy**. Gdy tożsamość jest niepewna (np. po minięciu się dwóch osób), przyjmowana jest najmniej zaufana z możliwych kategorii — do czasu ponownej identyfikacji.
   * **Szybko zaostrzaj, powoli luzuj:** przejście do trybu bardziej restrykcyjnego następuje natychmiast (≤ 1 s), do mniej restrykcyjnego dopiero po ok. 2 min spójnych danych.

   | Tryb | Kiedy | Co wolno na kanałach publicznych |
   | :--- | :--- | :--- |
   | `AWAY` | nikogo nie ma w mieszkaniu | cisza; tylko alarmy |
   | `SOLO_PRZEMEK` / `SOLO_MARTA` | w mieszkaniu jest wyłącznie ta osoba | L1, L2, L3 i sejf tej osoby (`PRZEMEK_EYES_ONLY` / `MARTA_EYES_ONLY`) |
   | `FAMILY` | wyłącznie domownicy (oboje dorośli albo jedno z nich z Romkiem) | L1, L2 i wspólna pamięć domu L3 (`HOUSEHOLD`); **twarda blokada obu sejfów** |
   | `RELATIVES` | domownicy i rodzina, bez gości i obcych | L1, L2, a z L3 tylko informacje oznaczone jako dostępne dla rodziny; sejfy zablokowane |
   | `GUESTS` | co najmniej jeden gość, brak obcych | bieżąca rozmowa (L1, L2), mapa obecności i aktywności, powitania gości po imieniu, mediator na bazie bieżącej rozmowy i wiedzy ogólnej, dygresje dotyczące wszystkich obecnych, sterowanie oświetleniem/klimatem/kinem. **Zablokowane:** L3 (poza faktami, których `known_to` obejmuje wszystkich obecnych — pkt 6), archiwum wiadomości, sejfy, dane finansowe i prywatne |
   | `STRANGERS` | co najmniej jedna osoba obca (np. kurier w drzwiach, fachowiec) | tylko komunikaty neutralne i potwierdzenia poleceń (dżingiel); bez imion, spraw domowych i treści rozmów |
   | `CARETAKER` | Romek z członkiem rodziny lub gościem, bez dorosłych domowników | jak `RELATIVES` albo `GUESTS` (zależnie od kategorii opiekuna) oraz informacje potrzebne do opieki nad Romkiem, oznaczone przez rodziców |
   | `INTRUSION` | osoba obca lub nierozpoznana, gdy w mieszkaniu nie ma nikogo znanego (domownika, rodziny ani gościa) albo gdy alarm jest uzbrojony | cisza w mieszkaniu; natychmiastowy alert do Przemka i Marty kanałem prywatnym |

   * **Nakładki na tryb:**
     * `CHILDREN_PRESENT` — gdy obecne jest jakiekolwiek dziecko (w tym Romek): na kanałach publicznych bez treści nieodpowiednich dla dzieci i bez tematów ukrywanych przed dziećmi (np. prezenty od Mikołaja).
     * `REMOTE_AUDIENCE` — trwa wideorozmowa lub rozmowa telefoniczna (pkt 1.10): kanały publiczne jak w `GUESTS`, a w pomieszczeniu rozmowy Alfred milczy (przy biurku także w sypialni za szklaną ścianką).
5. **Warunkowy widok osobisty na tablecie przy wejściu (*Face-Gated Tablet UI*):**
   * Niezależnie od trybu mieszkania, **tablet Xiaomi Pad 7 przy drzwiach wejściowych** może wyświetlić wybrane, bezpieczne wizualnie informacje prywatne (np. prywatny kalendarz, spersonalizowany układ panelu sterowania i skrótów stanu domu) **wyłącznie w momencie, gdy przednia kamera tabletu aktywnie rozpoznaje twarz konkretnego dorosłego domownika (`Przemek` lub `Marta`) stojącego bezpośrednio przed ekranem**, a w kadrze za jego plecami nie stoi osoba trzecia (*shoulder-surfing protection*).
   * Gdy domownik odchodzi od tabletu (brak twarzy w kadrze > 3 s) lub obok pojawia się inna osoba, ekran natychmiast wraca do neutralnego widoku wspólnego.
   * Tablet sprawdza, że przed nim stoi żywa osoba (zdjęcie twarzy na ekranie telefonu nie odblokuje widoku). Wpisy z sejfu są zakryte do momentu dotknięcia. Gdy w mieszkaniu są goście lub obcy, widok osobisty pokazuje tylko dane `HOUSEHOLD`, bo kamera tabletu nie widzi osób stojących z boku (U15).
6. **Sejfy osobiste (`PRZEMEK_EYES_ONLY` / `MARTA_EYES_ONLY`) i auto-klasyfikacja:**
   * Alfred **nie może ujawnić na kanale publicznym** tematów poufnych jednego z małżonków (np. zakupu prezentu, niespodzianki, prywatnych spraw finansowych/zawodowych), gdy obecny jest ktokolwiek poza właścicielem sejfu. Na kanałach prywatnych właściciel ma dostęp do swojego sejfu zawsze.
   * Lokalny model językowy (w tle, pkt 1.8) automatycznie klasyfikuje każdą nową informację jako `HOUSEHOLD` lub `PRIVATE:<user_id>` (zasada *Fail-Safe Private*: przy pewności `< 80%` domyślnie utajnia). Dodatkowo oznacza informacje dostępne dla rodziny (`RELATIVES`) i ukrywane przed dziećmi (`HIDE_FROM_CHILDREN`).
   * **Kto zna informację (U13):** fakty mogą mieć listy `known_to` (kto zna) i `hidden_from` (przed kim ukryć). Informacja powiedziana przy Marcie jest znana Marcie, a ustalenia z gośćmi — także tym gościom. Przykład: niespodzianka dla Marty przygotowywana z Tomkiem i Kasią ma `known_to: przemek, tomek, kasia` i `hidden_from: marta`, więc Alfred może o niej rozmawiać przy tej trójce, także w trybie `GUESTS`, jeśli nikt inny nie jest obecny. Polecenie *„zapamiętaj”* zapisuje informację w sejfie mówiącego, a *„zapamiętaj dla nas”* — jako wspólną. Reguły słownikowe i model mogą zakres tylko zawęzić, nigdy poszerzyć.
   * **Przechowywanie sejfów (U14):** sejfy nie są w repozytorium git, tylko w bazie — jako fakty L3 (i wydatki prywatne, pkt 1.13) z zakresem `PRIVATE:<user_id>`. Na razie bez szyfrowania (można je dodać później). Właściciel widzi dziennik dostępów, a usunięcie jest rzeczywiste, bez śladów w historii. Administratorem Newtona jest wyłącznie Przemek, więc równość dostępu do sejfu Marty wynika z umowy — dziennik dostępów czyni ją sprawdzalną.
7. **Goście a nasłuch (U17):** wskaźnik nasłuchu w statusie Alfreda (pkt 3.3.K), który mogą pokazywać inne urządzenia (np. Ulanzi przy RTV), informacja dla gości (na tablecie przy wejściu, a do czasu jego montażu przekazują ją domownicy), tryb prywatny na prośbę gościa (przez domownika, bo gość nie może wywołać Alfreda) lub domownika (*„Alfred, tryb prywatny”* — ciągły nasłuch wstrzymany do odwołania albo do wyjścia gości, zostaje tylko wykrywanie słowa wybudzającego) oraz usunięcie profilu gościa na jego żądanie. Informacja dla gości obejmuje też nagrywanie obrazu i dźwięku przez kamery (QVR Pro), którego tryb prywatny nie wstrzymuje (pkt 1.9).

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
* **Analiza etapami i dostarczanie (U18):** najpierw tanie wykrywanie dat, kwot i nazw własnych (wyrażenia regularne, parser dat, rozpoznawanie nazw), potem sprawdzenie kalendarza zwykłym kodem i wyszukiwanie w L3. Model w tle ocenia tylko kandydatów, którzy przeszli te etapy. Gdy telefon jest w sieci domowej, powiadomienia idą lokalnie przez aplikację Home Assistant. Przyciski „przydatne / nieprzydatne” na iPhonie pozwalają stroić progi.

### 1.4. Bezpieczeństwo fizyczne i twarde ograniczenia sterowania (*Hard Safety Guardrails*)
Alfred steruje automatyką domową przez **Home Assistant MCP**, z następującymi **nieprzekraczalnymi blokadami w kodzie orkiestratora (Hardcoded Policy)**:
* **DOZWOLONE autonomicznie / na polecenie głosowe:**
  * Sterowanie oświetleniem (główna logika na **Kincony T16M** we współpracy ze sterownikiem **PLC** + kinkiety **Philips Hue RGB**).
  * Sterowanie windą projektora oraz ekranem projekcyjnym w salonie.
  * Sterowanie kinem domowym (Denon AVR-X2800H, TV, dekoder Octagon SF8008, PS5).
  * Włączanie i wyłączanie trybu `HOLIDAY` w Home Assistant (obniżona temperatura w mieszkaniu i w zasobniku CWU podczas dłuższych nieobecności) na polecenie Przemka lub Marty, także z Signala. Ogrzewaniem i CWU steruje niezależnie kocioł (pkt 2.3); Alfred nie zmienia nastaw, zaworów ani grzałki w łazience.
  * Sterowanie klimatyzacją AUX w salonie.
  * **Uzbrajanie alarmu** (zapis po Modbus RTU/TCP do sterownika PLC w schowku).
  * **Zamykanie zamka Nuki** w drzwiach wejściowych (`lock`).
* **ZABRONIONE BEZWZGLĘDNIE (Hard Block w warstwie narzędziowej MCP):**
  * **ZAKAZ rozbrajania alarmu** (żadne polecenie głosowe, tekstowe ani reguła AI nie może wywołać komendy rozbrojenia na sterowniku PLC).
  * **ZAKAZ otwierania/odryglowywania zamka Nuki** (`unlock` / `unlatch` zablokowane na poziomie białej listy usług HA).
* **Domyślny zakaz (U19):** wszystko, czego nie ma na liście dozwolonych, jest zablokowane. Bezwzględnie zablokowane są też: otwieranie drzwi klatki lub bramy przez domofon — może to zrobić tylko domownik w aplikacji Home Assistant, z potwierdzeniem ([DESIGN-domofon.md](DESIGN-domofon.md)), wyłączanie wejść alarmowych z dozoru, wyłączanie czujników, kamer, nagrywania, syren i automatyzacji oraz zmiana kodów.
* **Zakresy wartości:** klimatyzacja 18–28 °C, limit liczby zmian w czasie. Temperatury w trybie `HOLIDAY` (z ochroną przed zamarzaniem i okresowym przegrzewaniem CWU przeciw bakteriom Legionella) ustawia Home Assistant, nie Alfred.
* **Blokady kolejności:** winda projektora rusza dopiero po wystygnięciu projektora.
* **Uzbrajanie alarmu:** najpierw sprawdzenie, czy drzwi balkonowe są zamknięte i kto jest w domu (gdy ktoś jest — uzbrojenie częściowe). Z własnej inicjatywy Alfred może uzbrojenie tylko zaproponować i czeka na potwierdzenie.

### 1.5. Wielokanałowa komunikacja tekstowa (Signal + WhatsApp Read-Only + Messenger Read-Only)
* **Signal:**
  * **Osobny numer „Alfred” (U21):** Alfred ma własne konto Signal (osobny numer telefonu), z którym Przemek i Marta rozmawiają 1:1. To kanał prywatny dla obojga, a wiadomości od Alfreda wywołują zwykłe powiadomienia (inaczej niż *Note to Self*).
  * **Archiwizacja:** konto Przemka jest podłączone jako urządzenie połączone (*Linked Device*) wyłącznie do odbioru i lokalnej archiwizacji w `PostgreSQL` (czaty 1-na-1 i grupowe). Konto Marty — tylko jeśli zechce.
  * Z własnego konta Alfred pisze tylko do domowników. Wiadomość do drugiego domownika na prośbę jednego z nich wysyła po potwierdzeniu treści przez proszącego. Z kont domowników nic nie wysyła — tam może najwyżej przygotować szkic.
  * Polecenia wysyłane spoza domu działają według zasad trybu `AWAY` (F13).
  * **Notatki głosowe (F24):** zamiast pisać, Przemek i Marta mogą wysłać Alfredowi nagranie głosowe, np. *„tankowanie Audi, 52 litry, 340 zł, przebieg 182 400”* (F20), *„zapisz: fryzjer 80 zł”* (F18), notatkę albo pytanie. Nagranie jest rozpoznawane lokalnie na Newtonie ze słownikiem domu (pkt 3.3.C) i usuwane po rozpoznaniu, a dalej działa jak wiadomość tekstowa. Gdy rozpoznanie jest niepewne, Alfred odpisuje, co zrozumiał, i prosi o potwierdzenie. Przekazane nagrania innych osób są treścią wiadomości: do Gemini trafia najwyżej ich streszczenie (pkt 1.2).
* **WhatsApp oraz Facebook Messenger (ściśle *Read-Only* — lokalna archiwizacja i podsumowania):**
  * Dostęp **wyłącznie do odczytu** wątków (grupy przedszkolne, szkolne, sąsiedzkie, rodzinne, ekipy).
  * **ZAKAZ wysyłania wiadomości** na WhatsApp oraz Facebook Messenger (brak uprawnień zapisu w konektorach).
  * Mostki są nieoficjalne i mogą skończyć się blokadą konta. Alfred monitoruje, czy działają (F17), a ich awaria nie wyłącza funkcji krytycznych (U22).
* **Wiadomości głosowe w archiwizowanych czatach (F25):** nagrania z czatów Signal, WhatsApp i Messenger (np. z grup przedszkolnych i rodzinnych) mostki pobierają razem z tekstem, a Newton rozpoznaje je lokalnie, zanim powstaną streszczenia i propozycje zadań (F7). Plik dźwiękowy jest usuwany po rozpoznaniu; w archiwum zostaje transkrypcja oznaczona jako wiadomość głosowa (pkt 3.3.B).

### 1.6. Kategorie osób, śledzenie i identyfikacja
1. **Kategorie osób:**

   | Kategoria | Kto | Może wywołać Alfreda | Profil biometryczny | Tryb mieszkania (pkt 1.2) |
   | :--- | :--- | :--- | :--- | :--- |
   | **Domownicy** | Przemek, Marta (dorośli), Romek (dziecko) | Przemek i Marta (dostęp pełny); Romek nie | stały; profil głosu Romka odnawiany co ok. 3 miesiące | `SOLO_*`, `FAMILY` |
   | **Rodzina** | np. dziadkowie, rodzeństwo | tylko osoby dodane do listy uprawnionych (dostęp podstawowy, np. siostra) | stały, w rejestrze tożsamości (HPS) | `RELATIVES` |
   | **Goście** | znajomi (np. Tomek, Kasia), także sąsiedzi, którzy często nas odwiedzają | tylko osoby dodane do listy (dostęp podstawowy) | zarejestrowani: stały; pozostali: tylko na czas wizyty | `GUESTS` |
   | **Obcy** | kurier, fachowiec, sąsiad pod drzwiami, każda osoba nierozpoznana | nie | tylko na czas wizyty, usuwany po 24 h | `STRANGERS`, `INTRUSION` |

   * **Dzieci** to cecha (`is_child`), a nie osobna kategoria: dzieckiem jest Romek (domownik), ale także dziecko rodziny lub gości. Obecność dowolnego dziecka włącza nakładkę `CHILDREN_PRESENT`.
   * Romek nie zostaje w mieszkaniu sam dłużej niż kilka minut, więc nie ma osobnego stanu ani alertów „dziecko bez dorosłego”.
   * Nowa osoba jest **Obcym**, dopóki jej twarz lub głos nie zostaną dopasowane do rejestru albo Przemek lub Marta nie przypiszą jej kategorii (np. *„Alfred, to babcia Ela”* → Rodzina, *„to Tomek, nasz znajomy”* → Gość). Kategorie nadają i zmieniają wyłącznie Przemek i Marta.
   * **Dostęp głosowy** (pole `voice_access` w profilu osoby w Alfredzie; listę zmieniają tylko Przemek i Marta):
     * `full` — Przemek i Marta: wszystkie funkcje zgodnie z trybem mieszkania, także pamięć domu (L1–L3) i własny sejf;
     * `basic` — osoby dodane przez Przemka lub Martę (np. siostra): proste polecenia domowe (światło, sceny, multimedia, klimatyzacja w dozwolonych zakresach) i pytania z wiedzy ogólnej; bez danych domu, L1–L3, wiadomości i kalendarzy, a także bez zamka, alarmu i trybu `HOLIDAY`;
     * `none` — wszyscy pozostali, w tym Romek.
2. **Śledzenie każdej osoby na bieżąco** (realizuje je HPS, także gdy Alfred nie działa — pkt 3.3.L):
   * **Ślad pozycji:** czujniki mmWave w każdym pomieszczeniu prowadzą ciągły ślad $(x, y)$ każdej osoby. W strefie otwartej ślady z mmWave są łączone ze śladami z kamery Reolink. Drzwi wewnętrzne są zwykle uchylone, więc przejścia między pomieszczeniami wykrywają strefy przy drzwiach w czujnikach mmWave; kontaktrony (drzwi wejściowe, łazienkowe i balkonowe) i czujki ruchu PIR systemu alarmowego są sygnałami pomocniczymi. Przy przejściu ślad przechodzi do następnego pomieszczenia razem z tożsamością.
   * **Tożsamość przypisana do śladu (*sticky identity*):** kamery — Dahua na korytarzu kamienicy przed drzwiami wejściowymi, tablet przy drzwiach od wewnątrz, Reolink w salonie i Tapo w pokoju Romka — rozpoznają osobę i przypisują tożsamość do jej śladu. Tożsamość zostaje przy śladzie także w pomieszczeniach bez kamer.
   * **Kamera na korytarzu kamienicy (Dahua):** obejmuje część wspólną budynku, dlatego rozpoznawanie twarzy działa tylko dla osób przy naszych drzwiach (naciśnięcie dzwonka przy drzwiach mieszkania, osoba podchodząca pod drzwi w ciągu kilku minut po wywołaniu z domofonu, otwarcie drzwi, wejście lub wyjście z mieszkania). Osoby, które tylko przechodzą korytarzem (np. sąsiedzi), nie są rozpoznawane ani zapisywane. Rejestrator nagrywa z tej kamery tylko zdarzenia przy naszych drzwiach, z maską prywatności na resztę korytarza (propozycja, pkt 1.9). Sąsiedzi pod naszymi drzwiami są Obcymi — bez powiązania z żadną tożsamością, chyba że domownicy zarejestrują ich jako gości, bo często nas odwiedzają. Dahua nie ma mikrofonu.
   * **Cechy identyfikujące:** twarz, głos (wektor głosu od Alfreda, gdy osoba mówi), sylwetka i sposób poruszania się (wzrost i proporcje z `YOLO-Pose`) oraz wygląd i ubiór (wektor wyglądu ważny w obrębie dnia lub wizyty). Te same mechanizmy dotyczą rodziny, gości i obcych.
   * **Ponowna identyfikacja:** okresowo (np. co ok. 30 s dla każdego śladu widocznego dla kamery) oraz po zdarzeniach grożących zamianą śladów: minięciu się osób blisko siebie (poniżej ok. 0,5–0,8 m), zasłonięciu, wejściu do pomieszczenia lub wyjściu z pola widzenia kamery. Jeśli po takim zdarzeniu tożsamość jest niepewna, ślad dostaje status „niepewna” (pkt 1.2) do czasu potwierdzenia twarzą lub głosem.
   * **Łazienka:** śledzenie tylko na poziomie strefy (obecność, bez zapisu pozycji).
   * **Kot i robot sprzątający:** w mieszkaniu jest kot, a robot Xiaomi jest uruchamiany rzadko. Czujniki mmWave widzą je jak ludzi, dlatego HPS oznacza je jako zwierzę lub robota (pkt 3.2, krok 1). Nie liczą się do obecnych, nie zmieniają trybu mieszkania i nie wywołują `STRANGERS` ani `INTRUSION`.
   * **Dodatkowe sygnały obecności (U10):** obecność telefonów domowników (aplikacja Home Assistant) i otwarcie zamka Nuki (kto otworzył). Osoba, która jest w mieszkaniu, ale nie wiadomo gdzie, ma strefę `unknown_inside` i dalej liczy się jako słuchacz. Gdy czujniki sobie przeczą, obowiązuje tryb bardziej restrykcyjny.
   * **Ograniczenie czujników:** jeden czujnik mmWave śledzi do 3 osób (tyle obsługuje radar śledzący w proponowanym czujniku, pkt 2.2). Przy większej grupie w strefie otwartej podstawą śledzenia jest kamera, a mmWave ją uzupełnia.
   * Ślady, wektory biometryczne i wektory wyglądu to dane `STRICT_LOCAL` (pkt 1.2).

### 1.7. Modele Gemini, poziomy rozumowania i limity
* Alfred korzysta z kilku modeli Gemini (**Argon, Neon, Carbon**) i poziomów rozumowania (**low / medium / high / max**), dobierając kombinację do zadania tak, by nie zużywać tokenów bez potrzeby. Przypisanie zadań do modeli jest konfiguracją, a nie kodem.
  > Do potwierdzenia w konsoli projektu: według dokumentacji z grudnia 2026 Argon jest wycofywany i przekierowywany na Carbon (w cenie Carbona), najlżejszym modelem rodziny jest Hydrogen, a poziom „max” nazywa się w API `xhigh` i jest dostępny tylko w Neonie i Hydrogenie. „Szybki model” w tabeli poniżej to Argon albo — jeśli to się potwierdzi — Hydrogen.
* **Plan:** Google AI Ultra. Według dokumentacji Antigravity limity tego planu (odnawiane co 5 godzin i co tydzień) obejmują aplikacje Antigravity, ale nie wywołania z własnych programów. Alfred potrzebuje więc klucza Gemini API z płatnym rozliczeniem albo projektu Google Cloud; w płatnym poziomie Google nie wykorzystuje przesyłanych danych do ulepszania usług (do sprawdzenia w aktualnych warunkach). Limity opisane niżej dotyczą Gemini API. Do potwierdzenia przy wdrożeniu (sekcja 6 pkt 12).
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
  | porządkowanie pamięci (L2 → L3), graf wiedzy i głęboka przebudowa | tło: co noc, głęboka przebudowa co miesiąc | lokalnie: model nocny (pkt 1.8, 3.3.B) | odłożenie na następną noc |
  | raporty okresowe (z danych zsyntetyzowanych) | tło, wsadowo | Carbon / high | Neon / high albo odłożenie do odnowienia limitu |

* **Limity i przełączanie na model zastępczy:**
  * Limity Gemini są liczone osobno dla każdego modelu (zapytania na minutę, tokeny na minutę, zapytania na dzień); dzienne odnawiają się o północy czasu pacyficznego (ok. 9:00 w Polsce).
  * Po błędzie wyczerpania limitu (HTTP 429) lub przeciążenia (503) ścieżka krytyczna od razu przechodzi na model zastępczy, bez długiego ponawiania. Zadania w tle ponawiają z odczekaniem albo czekają na odnowienie limitu.
  * Model z wyczerpanym limitem dziennym jest wyłączany z użycia do czasu odnowienia.
  * Alfred sam liczy zużycie i przełącza model zawczasu, zanim dostanie błąd.
  * **Rezerwa dla ścieżki krytycznej:** zadania w tle mogą zużyć najwyżej ustaloną część limitu każdego modelu (np. 50%).
* **Oszczędzanie tokenów:** pamięć podręczna stałej części promptu (persona, zasady, definicje narzędzi), tryb wsadowy (*Batch API*) dla zadań w tle, krótkie konteksty zsyntetyzowane lokalnie; dzienny i miesięczny budżet z ostrzeżeniem przy 80% i automatycznym obniżaniem poziomów po jego przekroczeniu.

### 1.8. Ścieżka krytyczna i przetwarzanie w tle
* **Ścieżka krytyczna** — uruchamiana wyłącznie po wywołaniu Alfreda przez Przemka lub Martę; tylko tu ktoś czeka na wynik:
  1. potwierdzenie słowa wybudzającego (albo nagrania z „naciśnij i mów”) i tożsamości mówcy,
  2. zamiana polecenia na tekst z najwyższym priorytetem (`PRIORITY_WAKE`) — Parakeet na zarezerwowanych rdzeniach CPU,
  3. krótkie lokalne rozpoznanie polecenia bez modelu językowego: proste polecenie domowe → wykonanie lokalne i dżingiel, reszta → Gemini,
  4. złożenie kontekstu z danych przygotowanych wcześniej w tle (bez uruchamiania dużych modeli lokalnych),
  5. wywołanie Gemini (pkt 1.7) i strumieniowa synteza mowy.
* **Przetwarzanie w tle** — wszystko inne; nikt nie czeka na wynik:
  * śledzenie osób, ponowną identyfikację i klasę obecności zapewnia HPS — osobny system na własnych rdzeniach (pkt 3.3.L); Alfred na bieżąco dostaje jego stan i na tej podstawie wyznacza tryb mieszkania;
  * transkrypcja rozmów do L1 (na CPU; bez wideorozmów i rozmów telefonicznych — pkt 1.10);
  * na bieżąco — **model ciągły** (propozycja: Bocian S 1.0, sekcja 6 pkt 18): synteza L2, analiza wyzwalaczy Wingmana, klasyfikacja, podsumowania wiadomości, briefingi i kandydaci faktów do L3;
  * co noc — **model nocny** (propozycja: Qwen3.8-27B): porządkowanie L2 → L3 (duplikaty, sprzeczności, nieaktualne fakty; zmiany treści faktów do potwierdzenia jak w pkt 3.3.B), dziennik dnia i aktualizacja grafu wiedzy (encje, relacje, osadzenia); co miesiąc — głęboka przebudowa bazy wiedzy dla lepszego łączenia faktów (na CPU może trwać kilka nocy). Model nocny pracuje na L2, L3 i streszczeniach wiadomości, nie na surowej transkrypcji — L2 powstaje na bieżąco (decyzja z 20.12);
  * do redakcji opcjonalnie Gemini na danych zsyntetyzowanych (tańsze modele, tryb wsadowy);
  * odczyt paragonów i faktur (lokalny model z obsługą obrazu, najniższy priorytet), statystyka zapasów i koszty mediów (pkt 1.13);
  * **przygotowanie kontekstu dla ścieżki krytycznej:** tło na bieżąco utrzymuje zsyntetyzowany „kontekst gotowy do użycia” (kto jest obecny i w jakiej kategorii, co robi, stan bieżącej rozmowy z L2, najbliższe wydarzenia), odświeżany przy każdej zmianie i co ok. 30–60 s.
* **Priorytety:** ścieżka krytyczna > tło. HPS ma własne, przypięte rdzenie, więc analiza obrazu i Alfred nie zabierają sobie mocy. Zadania w tle są dzielone na krótkie kroki i ustępują ścieżce krytycznej rdzeni CPU i limitów Gemini.
* **Podział zasobów Newtona:** jedna maszyna wirtualna na obu gniazdach (decyzja z 20.12): gniazdo 1 CPU — HPS (osobne usługi z własnymi rdzeniami) oraz rozpoznawanie mowy, bramka audio i usługi Alfreda; gniazdo 2 — model ciągły, a nocą także model nocny. Newton nie ma dziś karty graficznej — wszystko liczy się na CPU. Szczegóły przydziału — pkt 3.3.A; zakup karty graficznej jest odłożony do spadku cen i pomiarów.

### 1.9. Wymagania niefunkcjonalne

| Obszar | Wymaganie |
| :--- | :--- |
| Opóźnienia (od końca wypowiedzi; mediana / 95. percentyl) | sygnał wizualny „słucham” ≤ 0,3 s od słowa wybudzającego (dioda węzła i status `session`, pkt 3.3.K); dżingiel po lokalnym poleceniu ≤ 1,0 / 1,8 s; wtrącenie (*„Już sprawdzam…”*), jeśli po 1,2 s nic nie gra; pierwsze słowo odpowiedzi z Gemini (szybki model, poziom low) ≤ 2,0 / 3,5 s; TTFS < 0,6 s (pkt 1.1); podpowiedź Wingmana ≤ 20 s |
| Prywatność | zero wycieków surowej transkrypcji i treści wiadomości (filtr na wyjściu, pkt 1.2); żaden fragment wideorozmowy ani rozmowy telefonicznej w L1, L2 i L3 (pkt 1.10); zero ujawnień niezgodnych z trybem w scenariuszach testowych; zaostrzenie trybu ≤ 1 s, złagodzenie po ok. 2 min |
| Śledzenie i identyfikacja | śledzone wszystkie osoby w mieszkaniu; zamiana tożsamości po minięciu się wykryta i poprawiona w ≤ 10 s (twarz lub głos); słowo wybudzające: ≤ 1 fałszywe wybudzenie na dobę na urządzenie przy włączonym TV i ≤ 5% nierozpoznanych wywołań domowników; weryfikacja mówcy: ≤ 1% osób spoza domowników przyjętych jako domownik |
| Pojemność | co najmniej 12 osób jednocześnie (impreza), 2 równoległe rozmowy z Alfredem (Przemek i Marta), 6 węzłów audio wysyłających dźwięk w sposób ciągły (pkt 3.3.C); przy dużej liczbie osób percepcja zwalnia, żeby nie opóźniać odpowiedzi |
| Przepustowość | łącze w mieszkaniu: 1 Gb/s pobieranie, 300 Mb/s wysyłanie (pkt 2.2); obraz z kamer i dźwięk z węzłów audio do Newtona to łącznie ok. 15–30 Mb/s, więc łącze nie jest ograniczeniem |
| Przechowywanie danych | L1: tylko RAM, 5 min; L2: do końca rozmowy + 24 h; L3: do usunięcia przez właściciela; wektory wyglądu (ubiór): w obrębie dnia lub wizyty; profile obcych: 24 h; zarejestrowani goście: 12 miesięcy od ostatniej wizyty; archiwum wiadomości: np. 24 miesiące; dziennik wysyłek do chmury: 90 dni; dziennik akcji (narzędzia zmieniające stan): 90 dni; dziennik agentów (`agent_runs`, bez treści): 90 dni; kalendarz służbowy: tylko bloki zajętości (pkt 1.11); oryginały paragonów i faktur: propozycja 5 lat, wiadomości w skrzynce Alfreda: do 7 dni po imporcie (pkt 1.13); nagrania z „naciśnij i mów”, notatki i wiadomości głosowe: plik usuwany po rozpoznaniu (transkrypcje wiadomości głosowych — jak archiwum wiadomości); logi aplikacji bez treści rozmów i danych osobowych |
| Nagrania z kamer | QVR Pro na QNAP (Reolink i Tapo z dźwiękiem; Dahua nie ma mikrofonu), kopia zapasowa na Newtonie (VM TrueNAS), bez chmury producentów. To osobny proces, niezależny od Alfreda: tryb prywatny ani polecenie „zapomnij” nie wstrzymują nagrywania, a archiwum nagrań nie trafia do L1–L3 ani do chmury. Retencja — propozycja do potwierdzenia: Reolink i Tapo 7 dni, Dahua 72 h i tylko zdarzenia przy naszych drzwiach, z maską prywatności na resztę korytarza; kopia przechowywana nie dłużej niż oryginał; dostęp mają tylko Przemek i Marta. Alfred i HPS korzystają wyłącznie ze strumieni na żywo: HPS z obrazu, a Alfred z dźwięku Reolinka i Tapo dla węzłów audio (pkt 3.3.C). Jedyny wyjątek: fragmenty nagrań z dźwiękiem, które Przemek ręcznie wybiera do jednorazowego porównania modeli rozpoznawania mowy (sekcja 6 pkt 19) — przetwarzane lokalnie, poza Alfredem i bez chmury, usuwane po testach. Kamera Dahua obejmuje część wspólną budynku, więc jej nagrania nie korzystają z wyłączenia RODO dla celów czysto osobistych (do sprawdzenia: oznaczenie kamery, uzgodnienie z zarządcą) |
| Bezpieczeństwo infrastruktury | dyski maszyny Alfreda (z HPS-em) na razie bez szyfrowania (decyzja Przemka z 20.12; świadome ryzyko — serwerownia nie jest wyłącznie nasza), szyfrowanie z odblokowaniem po restarcie tylko przy połączeniu z mieszkaniem (Clevis/Tang, pkt 3.3.G) można dodać później, przenosząc dane na nowy, zaszyfrowany dysk wirtualny; kopia nagrań na VM TrueNAS — propozycja: szyfrowany zbiór danych TrueNAS; kamery i urządzenia IoT w osobnych sieciach (VLAN) bez dostępu do internetu; maszyna wirtualna Alfreda łączy się z internetem tylko z listą dozwolonych usług (pkt 3.3.E); hasła i klucze poza repozytorium; szyfrowane połączenia między usługami; szyfrowane kopie zapasowe baz (pkt 3.3.G) |
| Koszty | miesięczny budżet na Gemini i ElevenLabs; ostrzeżenie przy 80%; po przekroczeniu niższe poziomy rozumowania i tańsze modele (pkt 1.7) |
| Testowalność | symulator śledzonych osób (także kota i robota) i nagrane wypowiedzi; scenariusze prywatności uruchamiane automatycznie przy każdej zmianie zasad (`brain/`, `safety_policy.py`) i każdej zmianie wersji modelu Gemini (pkt 3.3.D); test negatywny wycieku: próba wysłania fragmentu L1, surowej wiadomości albo faktu z sejfu przez `egress_guard` kończy się blokadą i wpisem w `egress_log` bez treści |

### 1.10. Wideorozmowy i rozmowy telefoniczne
Przemek często prowadzi wideorozmowy przy biurku. Ich treść nie może trafić do transkrypcji, pamięci ani kontekstu Alfreda.
1. **Wykrywanie rozmowy** (wystarczy jeden sygnał). Na komputerze służbowym nie można instalować żadnego oprogramowania, więc Alfred nie dowie się wprost, że mikrofon lub kamera są włączone. Sygnały:
   * **zasada osoby samotnej** (podstawowy mechanizm): domownik, który jest sam w pomieszczeniu i mówi dłużej, nie zwracając się do Alfreda, jest traktowany jak uczestnik rozmowy zdalnej. Biuro i sypialnia liczą się tu jako osobne pomieszczenia. Dotyczy to także rozmów telefonicznych w dowolnym pomieszczeniu;
   * przy biurku słychać głos, który nie należy do żadnej śledzonej osoby (druga strona rozmowy z głośników komputera);
   * w kalendarzu służbowym Przemka trwa blok „zajęty” — to tylko wskazówka, bo Alfred widzi wyłącznie zajętość, bez tytułów i linków (pkt 1.11), a zajętość nie zawsze oznacza rozmowę;
   * domownik włącza tryb ręcznie: przyciskiem na biurku, skrótem na zegarku lub telefonie albo poleceniem *„Alfred, mam rozmowę”* wypowiedzianym przed dołączeniem do rozmowy.
2. **W trakcie rozmowy:**
   * węzeł audio w biurze (Wyse) nie wysyła dźwięku do Newtona — lokalnie działa tylko wykrywanie słowa „Alfred”, więc nic z rozmowy nie trafia do L1, L2 ani L3;
   * po wykryciu rozmowy Alfred usuwa z L1 i L2 wypowiedzi rozmawiającej osoby z czasu, zanim wykrywanie zadziałało (ok. 60 s wstecz);
   * drzwi są zwykle uchylone, więc wypowiedzi rozmawiającej osoby wychwycone przez inne mikrofony są odrzucane na podstawie głosu i pozycji śledzonej osoby;
   * głos drugiej strony z głośników komputera nie należy do żadnej śledzonej osoby, więc również jest odrzucany;
   * Alfred nie mówi w biurze ani w sypialni za szklaną ścianką; na wywołanie odpowiada na zegarek lub Signal, a polecenia domowe potwierdza bez dźwięku (np. krótkim mignięciem światła);
   * status Alfreda pokazuje nasłuch w biurze jako `call` (pkt 3.3.K), więc urządzenia w salonie mogą wyświetlić „rozmowa w biurze” (bez imienia) — pozostali wiedzą, że trzeba być ciszej;
   * pilne sprawy (domofon, wiadomość z przedszkola) trafiają tylko na zegarek;
   * opcjonalnie: scena oświetlenia do kamery z kinkietów Hue.
3. **Koniec rozmowy:** tryb wyłącza się ok. 1 minuty po zgaśnięciu wszystkich sygnałów (koniec mówienia, cisza po drugiej stronie, koniec bloku zajętości w kalendarzu, ręczne wyłączenie).
4. Te same zasady obowiązują Martę (np. rozmowy telefoniczne w dowolnym pomieszczeniu). Poza biurem węzeł dalej wysyła dźwięk, ale wypowiedzi rozmawiającej osoby nie są transkrybowane — służą tylko do wykrywania słowa „Alfred”.

### 1.11. Kalendarze

| Kalendarz | Zakres | Co Alfred przechowuje | Gdzie może to pokazać |
| :--- | :--- | :--- | :--- |
| prywatny Przemka | sejf `PRIVATE:przemek` | pełne wpisy | kanały prywatne Przemka; kanały publiczne tylko w trybie `SOLO_PRZEMEK` |
| prywatny Marty | sejf `PRIVATE:marta` | pełne wpisy | kanały prywatne Marty; kanały publiczne tylko w trybie `SOLO_MARTA` |
| wspólny | `HOUSEHOLD` | pełne wpisy | kanały prywatne obojga; kanały publiczne według trybu (pkt 1.2), w `GUESTS` tylko wydarzenia wspólne z obecnymi gośćmi |
| służbowy Przemka | zajętość | tylko przedziały zajętości (początek i koniec) | jak `HOUSEHOLD` (propozycja, do potwierdzenia) |

* **Źródła:** wszystkie kalendarze są w Google Calendar. Alfred czyta je przez Google Calendar API, wyłącznie do odczytu: prywatne i wspólny z uprawnieniem `calendar.readonly` (zgoda każdej osoby na jej konto, w tym Marty), służbowy — tylko zapytaniem o zajętość (`freebusy.query`, uprawnienie `calendar.freebusy`).
* **Kalendarz służbowy:** zapytanie o zajętość z założenia zwraca wyłącznie przedziały zajętości, bez tytułów, opisów, uczestników i linków — nawet jeśli kalendarz udostępnia więcej. Drugim zabezpieczeniem jest filtr przy imporcie: z każdego wpisu zostają tylko początek i koniec, a baza odrzuca wpisy służbowe z wypełnionymi polami opisowymi (pkt 3.3.H i 4.2). Szczegóły spotkań nie trafiają więc do bazy, logów, L3 ani do Gemini.
* **Konflikty terminów (Wingman, pkt 1.3):** Alfred sprawdza wszystkie kalendarze, ale podpowiedź o konflikcie w kalendarzu prywatnym dostaje tylko jego właściciel.
* **Wspólne planowanie** (np. *„Alfred, czy w piątek oboje mamy wolne?”*): propozycja — Alfred może użyć zajętości z obu kalendarzy prywatnych, bez tytułów wpisów. Wymaga zgody Przemka i Marty.

### 1.12. Funkcje dodatkowe i etapy (D4)

Funkcje z analizy sekcji 1 ([docs/analiza-sekcji-1.md](docs/analiza-sekcji-1.md), rozdz. 4) przypisane do etapów z sekcji 5. Funkcje F18–F22 (wydatki, zakupy i prezenty) opisuje pkt 1.13, a F23–F26 (głos poza słowem „Alfred”: „naciśnij i mów”, notatki i wiadomości głosowe, słownik domu) — pkt 1.1, 1.5 i 3.3.C. Uwagi U1–U22 są wpisane bezpośrednio w punktach 1.1–1.10 (z identyfikatorem w nawiasie).

| Funkcja | Co robi | Etap |
| :--- | :--- | :--- |
| **F1** Pilne alarmy | dym (czujnik obok klimatyzatora), zalanie (pod pralką i zmywarką), docelowo czad i gaz w kotłowni: komunikat we wszystkich pomieszczeniach, powiadomienia krytyczne na iPhonie, miganie lamp. Działają w każdym trybie; Alfred nie może ich wyciszyć ani wyłączyć | 0 (HA), 2 (komunikaty głosowe) |
| **F17** Samokontrola systemu | VPN, mostki komunikatorów, połączenie Signala, kamery, czujniki, pamięć, kolejki GPU, koszty API; codzienny raport | 0 (monitoring), 4 (raport) |
| **F5** Zaufani opiekunowie | proste polecenia dla opiekunów: dostęp podstawowy (`voice_access = basic`, pkt 1.6), nadawany przez rodziców osobno dla każdej osoby | 2 (dostęp podstawowy) |
| **F4** Sen Romka i ciche godziny | niższa głośność przy pokoju Romka, bez dżingli, odpowiedzi na zegarek; włączane poleceniem albo automatycznie (Romek w łóżku według M3, wieczór) | 2 |
| **F11** Komunikaty w pomieszczeniu adresata | minutniki i prośby typu *„powiedz Marcie, że obiad gotowy”* trafiają tam, gdzie jest adresat; Alfred sprawdza, kto jeszcze usłyszy | 2 |
| **F23** „Naciśnij i mów” na iPhonie | polecenie nagrane skrótem na telefonie zamiast słowa „Alfred”, odpowiedź kanałem prywatnym (pkt 1.1, 3.3.C) | 2 (polecenia HA i wiedza ogólna), 4 (pełny kanał prywatny) |
| **F26** Słownik domu i autopoprawki | imiona z formami, nazwy urządzeń i pomieszczeń, produkty i słowa domowników poprawiają rozpoznawanie mowy; autopoprawki mówiącego w poleceniach (*„zgaś… nie, przyciemnij”*, *„nie, w sypialni”*) (pkt 3.3.C) | 2 (polecenia), 3–4 (rozmowy, produkty) |
| **F16** Panel prywatności | *„zapomnij ostatnie 5 minut”*, *„tego nie zapisuj”*, *„tryb prywatny”* (etap 3); *„co o mnie wiesz?”*, *„skąd to wiesz?”* i cotygodniowy raport wysyłek do chmury (etap 4) | 3 i 4 |
| **F3** Dziennik zdrowia Romka | leki, gorączka, szczepienia, drzemki; przypomnienia o dawkach wpisanych przez rodziców, bez doradzania | 4 |
| **F6** Poranny briefing | kalendarze, sprawy z przedszkola, pogoda, jakość powietrza, MPK, wywóz śmieci; przygotowany w nocy lokalnie | 4 |
| **F7** Grupy przedszkolne i rodzinne | sprawy do załatwienia z wiadomości jako propozycje zadań i wpisów do zatwierdzenia | 4 |
| **F8** Pamięć ustaleń | przypomnienie ustaleń z gośćmi przed ich następną wizytą (U13, U16) | 4 |
| **F13** Rozmowa tekstowa | pytania i polecenia na Signalu (tekstem albo notatką głosową, F24), także spoza domu (zasady trybu `AWAY`) | 4 |
| **F24** Notatki głosowe na Signalu | nagranie zamiast wiadomości tekstowej: polecenia, pytania, notatki, wydatki, tankowania; rozpoznawane lokalnie i usuwane po rozpoznaniu (pkt 1.5) | 4 |
| **F25** Wiadomości głosowe w czatach | nagrania z grup i rozmów w archiwum Signal, WhatsApp i Messenger rozpoznawane lokalnie przed streszczeniem (pkt 1.5, 3.3.B) | 4 |
| **F18** Rejestr wydatków | paragony i faktury: zdjęcia i pliki na Signalu, e-paragony z aplikacji (Moja Biedronka — JSON; Lidl Plus — import automatyczny z obu kont na końcu etapu 4), faktury, rozliczenia wspólnoty i zamówienia (Allegro, Amazon) z e-maila, wpisy głosowe; kategorie i zakres (prezenty w sejfie kupującego, bez śladów), potwierdzenia na Signalu, terminy płatności: zestawienia przelewów dla płacącego i ostrzeżenia przed fałszywymi fakturami, ostrzeżenia o kosztach wyższych niż zwykle, raport miesięczny (pkt 1.13) | 4 |
| **F19** Koszty mediów | prąd (Tauron G13 — zużycie w strefach, rozliczenie dwa razy w roku), gaz (myORLEN), woda (wodomierz — po integracji z HA) i opłaty dla wspólnoty: liczniki z HA i stawki z faktur (z opłatami stałymi); prognoza do końca okresu i rozliczeń (dopłata albo zwrot), porównanie z dokumentem, przypomnienie o samoodczycie gazomierza (pkt 1.13) | 4 |
| **F21** Lista zakupów i zapasy | wspólna lista w HA, dopisywanie głosem; sugestie i ostrzeżenia, że coś się kończy, na podstawie historii paragonów (pkt 1.13) | 4 |
| **F2** Nietypowe zużycie | przepływ wody w nocy (po integracji wodomierza), nietypowe zużycie gazu (z uwzględnieniem temperatury na zewnątrz), wzrost stałego poboru prądu, pozostawiony piekarnik, kody błędów kotła; liczniki i stawki wspólne z F19 | 4 |
| **F9** Przypomnienia zależne od sytuacji | *„gdy Marta wróci”*, *„gdy wyjdę”*; przy wyjściu tablet albo głos przy drzwiach przypomina o parasolu czy paczce | 4 (rozszerzenie w etapie 6) |
| **F12** Dzwonek, domofon i goście | przycisk dzwonka przy drzwiach mieszkania (już w HA): co ma robić — decyzja odłożona (propozycja w [DESIGN-domofon.md](DESIGN-domofon.md)); powiadomienia ze zdjęciem z Dahua (telefon pobiera je z HA, poza domem przez VPN); wywołanie z domofonu i zdalne otwieranie drzwi klatki przez domownika z aplikacji HA (moduł ESPHome w unifonie); Alfred nigdy nie otwiera drzwi | 4 (dzwonek — po decyzji) |
| **F20** Auta | Audi A6 C7 Avant i Opel Astra H, bez integracji z HA: przebieg głosem, na Signalu (tekstem albo notatką głosową) albo ze zdjęcia licznika; tankowania, spalanie i koszt na kilometr dla każdego auta, serwisy, terminy OC i przeglądów (pkt 1.13) | 4 |
| **F22** Pomysły na prezenty | z rozmów w domu (pod nieobecność kupującego — za zgodą obojga, bez cytatu i źródła), z komunikatorów kupującego i z wpisów ręcznych; w sejfie kupującego (dla Romka — wspólne, ukryte przed dziećmi); zestawienie przed okazją z historią prezentów (pkt 1.13) | 4 (po zgodzie Marty) |
| **F15** Tryb pracy i spotkania | już w pkt 1.10 | — |
| **F10** Archiwum dokumentów | gwarancje, faktury, instrukcje; OCR i indeksowanie w nocy; korzysta z magazynu i odczytu dokumentów z F18 (paragony za sprzęt jako dowód zakupu) | po etapie 4 |
| **F14** Szept Alfreda | lokalny, cichszy głos Piper dla treści z sejfu | po etapie 4 |

### 1.13. Wydatki, media i zakupy (szczegóły: [DESIGN-wydatki.md](DESIGN-wydatki.md))

* **Rejestr wydatków (F18):** Przemek i Marta wysyłają Alfredowi na Signalu zdjęcia lub skany paragonów i faktur oraz e-paragony z aplikacji sklepów (Moja Biedronka: plik JSON). E-paragony z Lidl Plus Alfred pobiera sam z obu kont (Przemka i Marty), przez nieoficjalne API, które może przestać działać. Faktury (Tauron, myORLEN, internet), naliczenia i rozliczenia wspólnoty oraz zamówienia z Allegro i Amazona przychodzą e-mailem: reguły w Waszych skrzynkach przekazują wybrane wiadomości do osobnej skrzynki Alfreda, więc Alfred nie ma dostępu do Waszej poczty. Rachunki płaci Przemek, zwykle kilkoma przelewami naraz, więc tylko on dostaje przed swoim dniem płatności zestawienie przelewów (z kodami QR). Alfred ostrzega, gdy numer konta różni się od poprzednich (fałszywa faktura), a zamiast budżetów — gdy wydatki są wyższe niż zwykle (ostrzeżenia o wydatkach wspólnych dostaje tylko Przemek). Wydatki bez paragonu domownik podaje głosem, tekstem albo notatką głosową na Signalu (*„zapisz: fryzjer 80 zł”*, F24). Każda pozycja dostaje kategorię. Alfred potwierdza zapis na Signalu, a poprawki domowników stają się regułami.
* **Zakres:** wydatki wspólne (jedzenie, chemia, Romek, kot, media, auto, dom) są `HOUSEHOLD`, pozostałe (np. zdrowie, prezenty) trafiają do sejfu osoby, która przysłała paragon: zakres `PRIVATE:<user_id>` w rejestrze wydatków, a każdy odczyt trafia do dziennika dostępów sejfu (U14). Przy niepewności obowiązuje *Fail-Safe Private* (pkt 1.2 pkt 6).
* **Prezenty i inne wydatki w sejfie:** prezent dla małżonka jest w sejfie kupującego — druga osoba nie dowie się od Alfreda, czy, kiedy, gdzie i za ile go kupiono. Prezenty dla Romka od rodziców są wspólne, z flagą `HIDE_FROM_CHILDREN`. Zabezpieczenia ([DESIGN-wydatki.md](DESIGN-wydatki.md), rozdz. 4.1):
  * oznaczenie przy wysyłaniu (*„prezent dla Marty”*) albo w odpowiedzi na potwierdzenie;
  * **okno na poprawkę:** nowy paragon przez 12 h (do ustawienia) widzi tylko wysyłający, chyba że wcześniej go potwierdzi;
  * **okresy prezentowe:** przed urodzinami, imieninami, rocznicą i świętami pozycje typowe dla prezentów nie stają się wspólne same — Alfred pyta kupującego;
  * **bez śladów:** z paragonu mieszanego druga osoba widzi tylko pozycje wspólne i ich sumę (bez sumy paragonu i oryginału); sumy, budżety, statystyki, listy sklepów i historia cen powstają tylko z wpisów widocznych dla pytającego; Alfred nie wspomina o istnieniu wpisów w sejfie;
  * **pomysły na prezenty (F22):** Alfred zbiera je z rozmów w domu, z komunikatorów kupującego i z wpisów ręcznych, trzyma w sejfie kupującego i podsuwa przed okazją. Z rozmów pod nieobecność kupującego — za zgodą obojga (domyślnie wyłączone do zgody Marty, sekcja 6 pkt 8), w obie strony: wtedy sam pomysł, bez cytatu, źródła i daty. Nigdy z wpisów w sejfie obdarowywanej osoby, z tematów wrażliwych, z wypowiedzi z prośbą o dyskrecję ani z planów prezentów dla samego kupującego;
  * poza Alfredem prezent mogą zdradzić wspólne konto bankowe, wspólne konto w aplikacji sklepu czy powiadomienia o paczkach — tego Alfred nie ukryje.
* **Koszty mediów (F19):** prąd (Tauron, taryfa G13 — zużycie rozdzielone na strefy według godzin), gaz (myORLEN, dawniej PGNiG), woda i ścieki oraz stałe opłaty dla wspólnoty (części wspólne, fundusz remontowy, śmieci) — z liczników w Home Assistant (pomiar 3 faz w rozdzielni, gazomierz; wodomierz po integracji) i stawek z faktur i naliczeń, łącznie z opłatami stałymi. Prognoza do końca okresu i rozliczeń (prąd jest rozliczany dwa razy w roku — Alfred zapowiada kwotę z wyprzedzeniem; dopłata albo zwrot), porównanie z dokumentem, przypomnienie o samoodczycie gazomierza z gotowym stanem z HA.
* **Auta (F20):** Audi A6 C7 Avant i Opel Astra H, bez integracji z Home Assistant i bez łączności z producentem — przebieg głosem, na Signalu (tekstem albo notatką głosową, np. *„tankowanie Audi, 52 litry, 340 zł, przebieg 182 400”*) albo ze zdjęcia licznika; tankowania, spalanie i koszt na kilometr dla każdego auta, serwisy, terminy OC i przeglądów technicznych.
* **Lista zakupów i zapasy (F21):** wspólna lista w Home Assistant. Na podstawie historii paragonów spożywczych Alfred szacuje, co się kończy, dopisuje sugestie i przypomina o nich (briefing, wejście do sklepu). To statystyka bez modelu językowego. Pozycje prywatne (np. prezent) nie trafiają do listy w HA, tylko do sejfu właściciela.
* **Prywatność:**
  * zdjęcia, skany i pliki paragonów i faktur są `STRICT_LOCAL` (pkt 1.2); odczytuje je lokalny model w tle na Newtonie;
  * do Gemini mogą trafić pozycje, sumy i zestawienia jako dane zsyntetyzowane;
  * na kanałach publicznych zestawienia wspólne są dostępne tylko w trybach `SOLO_*` i `FAMILY`, wydatki prywatne — tylko w `SOLO_<właściciel>`, a lista zakupów — w `SOLO_*`, `FAMILY` i `RELATIVES`.

---

## 2. Dostępny Sprzęt i Topologia Infrastruktury

### 2.1. Serwerownia na Politechnice Wrocławskiej (Zdalne centrum obliczeniowe AI — VPN)
* **Serwer główny „Newton” (Supermicro 4U):**
  * Procesory: **2x Intel Xeon E5-2698 v4** (40 rdzeni / 80 wątków), **512 GB RAM ECC** — DDR4-2400 LRDIMM; na każdy procesor 256 GB we wszystkich 4 kanałach, po 64 GB na kanał (1× 64 GB w kanałach A, B, E, F; 2× 32 GB w kanałach C, D, G, H). Pamięć przeplata się więc na 4 kanały: teoretycznie 76,8 GB/s na gniazdo; zmierzony odczyt na węźle 1 (20 wątków, `sysbench`): ok. 64,7 GB/s; w maszynie Alfreda (VM 107): 61,7 GB/s na części modeli (węzeł 1, 14 wątków), 62,1 GB/s na części HPS-u i usług (węzeł 0), 30,2 GB/s z pamięci drugiego węzła.
  * Płyta główna: **Supermicro X10DRi-T4+** — gniazda PCIe 3.0: 2× x16 i 3× x8 (oraz 1× PCIe 2.0 x4), grafika z kontrolera BMC (ASPEED AST2400), 4× 10GBase-T (Intel X540). Dysk NVMe (Netac 1 TB — jedyny dysk puli ZFS `rpool` z systemem Proxmoksa i dyskami maszyn, bez lustra, z kopią całej puli na TrueNAS; dyski maszyn cienko przydzielane; 20.12 zajęte 333 z 928 GB; zużycie 49% przy 73,6 TB zapisanych; przy długim zapisie tylko ok. 33 MB/s, a zapisy synchroniczne czekały w kolejce do 51 s — dysk domowy, bez przegrzewania, 43°C) jest w przejściówce PCIe, obecnie w jednym z gniazd x16.
  * Zasilacz: standardowy zasilacz komputerowy **be quiet! Straight Power 11 1200 W** — pozwala na wymianę karty graficznej (propozycja w pkt 3.3.A); karty graficzne mogą pobierać łącznie nawet do ok. 700 W. Prądu w serwerowni Przemek nie opłaca, więc pobór energii nie jest kryterium wyboru sprzętu.
  * Zasilanie awaryjne: **UPS** w serwerowni.
  * Obudowa: duża obudowa 4U; kartę graficzną można w razie potrzeby zamontować poziomo nad płytą główną na przedłużce PCIe (riser).
  * Dostęp fizyczny i administracyjny ma wyłącznie Przemek.
  * Hypervisor: **Proxmox VE 9.3** (bez kontenerów LXC) — hostuje maszynę wirtualną **`VM-AI-Context`** (główny orkiestrator Alfreda, `PostgreSQL`, `Redis`, `whisper.cpp`, `llama.cpp`, silnik śledzenia wieloobiektowego, baza wektorów biometrycznych) oraz VM **TrueNAS** (pula ZFS 40 TB w RAIDZ1 udostępniana w trybie `read-only`; przekazany kontroler SATA płyty głównej — 6 portów, urządzenie `00:1f`; 80 GB RAM, 12 vCPU). VM TrueNAS przechowuje też kopię zapasową nagrań z kamer z QNAP-a w mieszkaniu.
  * Pozostałe maszyny wirtualne (stan 20.12): `opnsense` (16 GB, 12 vCPU), `windows-server` (32 GB, 12 vCPU), `debian-kruchy` (32 GB, 16 vCPU), `ingress` (8 GB, 4 vCPU), `docker` (32 GB, 16 vCPU), `webtop` (32 GB, 16 vCPU — zmniejszenie z 24, decyzja z 20.12); maszyny z 64 GB zmniejszone do 32 GB 20.12. Od 20.12 TrueNAS, OPNsense i ingress działają na węźle 0 (rdzenie 14–19 i 54–59), a pozostałe maszyny na węźle 1 (20–25 i 60–65) — pule docelowe ustawione 20.12 po utworzeniu maszyny Alfreda ([docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 6). Maszyna Alfreda z HPS-em: VM 107 `alfred` (utworzona 20.12; 48 vCPU, 160 GB, przypięcie każdego vCPU sprawdzone). Pamięć podręczna ZFS hosta (ARC): limit zmniejszony z 64 do 32 GiB (decyzja z 20.12, pkt 3.3.A).
  * Sieć: most `vmbr0` (port eno1) — zarządzanie hostem, `vmbr1` (ens2f0) — WAN maszyny OPNsense, `vmbr2` (eno4) — sieć maszyn wirtualnych za OPNsense; bez VLAN-ów. **VPN site-to-site z mieszkaniem kończy się na OPNsense.** Kopie zapasowe maszyn: udział CIFS `newton-backups` (4,6 TB) na VM TrueNAS, bez automatycznego usuwania starych kopii (retencja magazynu `keep-all`); zadanie kopii co tydzień (niedziela 01:00) obejmuje maszyny 100–102 i zachowuje 30 ostatnich kopii; cała pula `rpool` ma też kopię na TrueNAS.
  * GPU: **brak** (stan 20.12; `lspci` pokazuje tylko grafikę kontrolera BMC) — wszystko liczy się na CPU; ewentualna karta graficzna później (pkt 3.3.A).
* **Serwer pomocniczy „Galileo” (Athlon II X4, 12 GB RAM):**
  * Drugi serwer fizyczny w serwerowni na Politechnice (12 GB RAM), na **Proxmox VE z kontenerami LXC** — dedykowany jako izolowany host dla mostków komunikacyjnych i kolektorów danych w trybie *Read-Only* (`signal-cli-rest-api`, kontenery bridge dla **WhatsApp** i **Facebook Messenger**, harmonogramy porannych briefingów i zadania wsadowe).

### 2.2. Mieszkanie (~94 m², Wrocław, ul. Boczna) — Rozkład stref i węzły sprzętowe

**Rzut mieszkania** (źródło: [plan z oznaczeniami](docs/plan/zrodla/Mieszkanie_z_oznaczeniami.pdf) — str. 1: wymiary i przeznaczenie pomieszczeń, str. 2: układ mebli i pozycja kamery; plan oryginalny: [PDF](docs/plan/zrodla/Mieszkanie_oryginalny.pdf), [DWG](docs/plan/zrodla/Mieszkanie.dwg); stan na 2026-12-15). Określenia „góra / dół / lewo / prawo” odnoszą się do rzutu (góra = ściana z drzwiami wejściowymi), a nie do stron świata.

![Plan mieszkania — umeblowanie](docs/img/plan_mieszkania.png)

![Plan mieszkania — urządzenia i czujniki](docs/img/plan_urzadzenia.png)

Plany powyżej są przerysowane z PDF (ok. 1,7 cm/px); generuje je skrypt [docs/plan/generate_plans.py](docs/plan/generate_plans.py). Wymiary w cm z planu PDF pokazuje [plan wymiarów](docs/img/plan_wymiary.png), punkty świetlne — [plan oświetlenia](docs/img/plan_oswietlenie.png), pętle podłogówki i grzejnik — [schemat ogrzewania](docs/img/schemat_ogrzewanie.png); ich dane (wymiary, światła, pętle, rozkład łazienki) są w [docs/plan/layers.json](docs/plan/layers.json). **Interaktywny plan z warstwami** (urządzenia, czujniki, wymiary, oświetlenie, ogrzewanie, propozycje mmWave i audio, instalacje, prywatność, obszary HPS w salonie; wyszukiwarka, linijka, eksport): [docs/plan/interactive/index.html](docs/plan/interactive/index.html) — otwórz lokalnie w przeglądarce. Propozycja rozmieszczenia czujników mmWave: [docs/czujniki-mmwave.md](docs/czujniki-mmwave.md). Propozycja mikrofonów i głośników Alfreda: [docs/mikrofony.md](docs/mikrofony.md).

| Pomieszczenie | Pow. | Wejście | Okna | Umeblowanie / strefy aktywności |
| :--- | :--- | :--- | :--- | :--- |
| **Salon** (open space z aneksem kuchennym i przedpokojem) | 46,5 m² | drzwi wejściowe w górnej ścianie, między szafą przy wejściu a łazienką; otwierane na zewnątrz (na korytarz kamienicy) | dwa okna w dolnej ścianie; drzwi balkonowe obok jadalni | przedpokój: szafa 135×66 tuż przy drzwiach wejściowych; strefa RTV: szafka RTV przy ścianie wspólnej z biurem, narożnik (240 + 170) zwrócony do RTV, między szafką RTV a narożnikiem mały okrągły stolik; jadalnia: stół 200×105 z 6 krzesłami; aneks: lodówka przy ścianie łazienki, zabudowa kuchenna wzdłuż prawej ściany aż do drzwi balkonowych (zlew w części bliżej lodówki, płyta indukcyjna w części bliżej balkonu, zmywarka w zabudowie) |
| **Pokój dziecka** | 14,4 m² | drzwi z korytarza obok schowka | okno w lewej ścianie | łóżko 140×70, szafa 150×65, biureczko z szufladami 310×45 pod oknem |
| **Sypialnia + Biuro** — jedno pomieszczenie podzielone szklaną ścianką loftową z podwójnymi drzwiami przesuwnymi | 20 m² | biuro: drzwi w skośnej ścianie od korytarza; sypialnia: **wyłącznie przez biuro** | okno tylko w części sypialnianej; biuro bez okna | sypialnia (270 cm od ściany z oknem do ścianki): łóżko 180×200 z zagłówkiem z wbudowanymi półeczkami, komoda 85×50; biuro: biurko 245×70 na dwa stanowiska przy ścianie zewnętrznej, regały 120×30 i 70×50, szafa 150×60 |
| **Łazienka** | 6,9 m² | drzwi z przedpokoju | na rzucie bez okna | stelaż podtynkowy z WC i dwie szafki przy górnej ścianie, umywalka przy ścianie od strony przedpokoju (obok drzwi), prysznic walk-in ze szklaną ścianką w prawej części, grzejnik na obiegu CO z grzałką elektryczną |
| **Schowek** (szafa sterownicza, pkt 2) | 3,1 m² | drzwi z korytarza | — | szafa sterownicza; pralka w lewym rogu, tuż za drzwiami |
| **Balkon** | 2,9 m² | drzwi balkonowe z salonu | — | — |

**Ściany działowe:** między pokojem dziecka a sypialnią/biurem — cegła dziurawka na sztorc; między łazienką a salonem — zabudowa z płyt g-k; między sypialnią a biurem — szklana ścianka loftowa z podwójnymi drzwiami przesuwnymi.

**Czujniki i drzwi w całym mieszkaniu:**
* czujniki temperatury i wilgotności **Aqara** w każdym pomieszczeniu: w salonie na małym okrągłym stoliku między RTV a narożnikiem, w biurze na środku biurka, w sypialni na komodzie, w pokoju Romka na boku szafy od strony drzwi (w łazience i schowku — położenie do uzupełnienia);
* czujniki zalania **pod pralką** (schowek) i **pod zmywarką** (aneks), czujnik dymu **Aqara** obok klimatyzatora — wszystkie w Home Assistant, jak pozostałe urządzenia Aqara; czujników czadu i gazu nie ma (kocioł gazowy stoi w piwnicy; może później);
* czujki ruchu **PIR** systemu alarmowego (PLC) pod sufitem w każdym pokoju, z pokryciem ok. 110–120° — w salonie obok kamery Reolink, w pozostałych pokojach przy drzwiach (w biurze od strony szafy); w podzielonym pokoju czujka jest tylko w biurze, a sypialnia za szklaną ścianką nie ma własnej (szczegóły w pkt 4);
* kontaktrony na drzwiach wejściowych, łazienkowych i balkonowych;
* drzwi wewnętrzne (pokoje, schowek, łazienka) są prawe i otwierają się na stronę salonu; drzwi wejściowe otwierają się na zewnątrz, na korytarz kamienicy;
* drzwi wewnętrzne są zwykle lekko uchylone; drzwi do pokoju Romka są zamknięte, gdy Romek śpi;
* **sufit podwieszany z płyt g-k w całym mieszkaniu.** Oświetlenie: 42 oczka fi60 (salon z aneksem 24, pokój Romka 6, łazienka 5, sypialnia 3, biuro 3, schowek 1), 3 lampy wiszące (pokój Romka, sypialnia, nad stołem w salonie) i 2 kinkiety Philips Hue w biurze — [plan oświetlenia](docs/img/plan_oswietlenie.png), położenie punktów orientacyjne;
* **ogrzewanie:** podłogówka w 8 pętlach z rozdzielacza w kotłowni (pkt 2.3). Pętle A–E to podłogówka tradycyjna, z rurami w jastrychu ok. 7 cm pod posadzką (A — łazienka, B — przedpokój i korytarz, C — strefa RTV, D — jadalnia, E — aneks kuchenny). Pętle F–H to podłogówka frezowana w wylewce samopoziomującej, ok. 2 cm pod posadzką (F — pokój Romka, G — sypialnia, H — biuro): **w tych pokojach nie wolno wiercić w podłodze**. W łazience jest też grzejnik na obiegu CO z grzałką elektryczną, którą włącza gniazdko Aqara (sterowanie z Home Assistant, poza Alfredem). Szczegóły: [schemat ogrzewania](docs/img/schemat_ogrzewanie.png);
* w mieszkaniu jest **kot**; robot sprzątający **Xiaomi** jest uruchamiany rzadko (położenie stacji dokującej oraz miejsc kota — kuwety, misek, legowiska — do uzupełnienia).

1. **Strefa otwarta (Open Space: Salon 46,5 m² łącznie z aneksem kuchennym i przedpokojem):**
   * **Wejście:** Drzwi wejściowe (otwierane na zewnątrz) z zamkiem **Nuki** (odcisk palca / klawiatura) i kontaktronem, drzwi balkonowe (kontaktrony Aqara) oraz **słuchawka domofonu Aco INS-UP 720** przy wejściu: wariant **INS-UP720B** z jednym przyciskiem otwierania, dzwoni tylko przy wywołaniu z kasety przy wejściu do budynku; cyfrowy unifon ACO, niepodłączony do Home Assistant (propozycja integracji: [DESIGN-domofon.md](DESIGN-domofon.md)). Przy drzwiach mieszkania, od strony korytarza (po prawej stronie drzwi, patrząc z korytarza), jest osobny **przycisk dzwonka** — jest w Home Assistant, ale dziś nic nie uruchamia, więc w mieszkaniu nic nie dzwoni. Przed drzwiami, **poza mieszkaniem**, na suficie korytarza kamienicy wisi kamera **Dahua** (bez mikrofonu): patrzy na drzwi wejściowe pod kątem ok. 30° od ich osi i widzi osoby przychodzące oraz wychodzące (wychodzące od przodu); służy do detekcji i rozpoznawania twarzy domowników i gości przy wejściu.
   * **Kino domowe i multimedia (szafka RTV w salonie):** Amplituner **Denon AVR-X2800H**, kolumny **Polk Audio**, telewizor, **projektor na windzie sufitowej**, **ekran projekcyjny** (sterowane z szafy w schowku), dekoder **Octagon SF8008**, konsola **PS5**.
   * **Klimat i sensory:** Klimatyzator **AUX** (jednostka wewnętrzna pod sufitem, na środku ściany pod kamerą Reolink, nad narożnikiem stołu jadalnego), czujniki temperatury/wilgotności **Aqara** (w każdym pomieszczeniu), kamera szerokokątna **Reolink Duo 2V** (180°; mapowanie 2D $(x, y)$, śledzenie trajektorii i rozpoznawanie aktywności/pozy `YOLO-Pose` wszystkich osób), czujka ruchu PIR systemu alarmowego (pod sufitem, obok kamery Reolink).
   * **Montaż i pole widzenia Reolinka:** narożnik ściany przy stole jadalnym, obok drzwi balkonowych, pod sufitem na wysokości 280 cm; kamera patrzy po przekątnej salonu na wprost na szafę przy drzwiach wejściowych. Według rzutu (do sprawdzenia na obrazie z kamery) w kadrze są: przedpokój z drzwiami wejściowymi, dojścia do łazienki, schowka, pokoju dziecka i biura, strefa RTV z narożnikiem (siedzący widoczni z boku lub od tyłu), lewa strona i szczyt stołu jadalnego (twarze od przodu lub z ukosa) oraz cała zabudowa kuchenna z lodówką, zlewem i płytą indukcyjną (płytę widać — potwierdzone). Poza kadrem lub na jego krawędzi: wnętrza pokoi, łazienki i schowka, drzwi balkonowe i balkon oraz prawa strona stołu tuż przy kamerze.
   * **Głos i wyświetlacze w Open Space:**
     * Głośnik **Amazon Echo** (Alexa) na szafce RTV — dla Alfreda co najwyżej głośnik, bez dostępu do mikrofonu (pkt 3.3.C).
     * Matryca LED **Ulanzi TC001** na szafce RTV — pokazuje status Alfreda (wykrywanie mowy, tryb prywatny, tryb mieszkania, mówiący Alfred) z webhooków lub MQTT (pkt 3.3.K); sama matryca nie należy do projektu Alfreda.
     * Wyświetlacz **E-ink `E1001`** na półce ściennej przy drzwiach wejściowych, po prawej stronie drzwi (patrząc od mieszkania). Pokazuje pogodę i agendę z kalendarza Google, odświeża się co 15 minut; nie należy do projektu Alfreda — wydarzenia, które Alfred doda do kalendarza, pojawią się na nim same.
     * *(Planowane)* Tablet ścienny **Xiaomi Pad 7** (Kiosk Mode / *Fully Kiosk Browser* + *HA Assist Satellite*) przy drzwiach wejściowych obok domofonu **Aco INS-UP 720** (po lewej stronie drzwi, patrząc od wewnątrz — między drzwiami a szafą): **węzeł audio (4 mikrofony + 4 głośniki + lokalny bufor RAM fillerów i dżingli potwierdzających; wykrywanie mowy i słowa „Alfred” na Newtonie — pkt 3.3.C)**, ekran sterowania domem oraz **przednia kamera IP z lokalnym rozpoznawaniem twarzy** (identyfikująca każdego domownika i gościa oraz odblokowująca prywatny układ/kalendarz dla patrzącego domownika).
     * *(Planowane — propozycja do zatwierdzenia, [docs/mikrofony.md](docs/mikrofony.md))* Węzły audio Alfreda z ciągłym nasłuchem: mikrofon konferencyjny **Jabra Speak2 40** na stole jadalnym (z Raspberry Pi Zero 2 W pod blatem), satelita **Home Assistant Voice** w aneksie kuchennym oraz macierz mikrofonów **ReSpeaker XVF3800** na szafce RTV z sygnałem wzorcowym z Denona (host: Brix).
     * *(Planowane)* Czujniki mmWave w każdym pomieszczeniu, śledzące jednocześnie wiele osób ze współrzędnymi $(x, y)$ i działające lokalnie, bez chmury (pkt 1.6). Aqara FP2 lokalnie podaje tylko zajętość stref, bez współrzędnych, więc do śledzenia pozycji się nie nadaje. Pokrycie całego mieszkania: 7 czujników (M1–M7); propozycja modelu — **Everything Presence Pro**, w łazience prostszy czujnik obecności ([docs/czujniki-mmwave.md](docs/czujniki-mmwave.md)).
2. **Schowek (Szafa sterownicza i teletechniczna mieszkania):**
   * **Sterowanie budynkowe:** Ekspander/kontroler **Kincony T16M** (główna logika oświetlenia), sterownik **PLC** (system alarmowy — komunikacja **Modbus RTU / Modbus TCP**, moduły przekaźnikowe do obwodów, moduły wejść binarnych z włączników ściennych, możliwość współsterowania oświetleniem i failover), sterowanie **windą projektora i ekranem**.
   * **Obliczenia lokalne i sieć:** Serwer **QNAP TS-453D** (hostuje **Home Assistant** z serwerem **MCP**, **Jellyfin** oraz rejestrator nagrań z kamer **QVR Pro** — Reolink i Tapo z dźwiękiem; kopia zapasowa nagrań trafia na Newtona, do VM TrueNAS), mikrokomputer **Gigabyte Brix J3160** (obecnie bez roli; 2 porty USB, cichy; propozycja — host węzła audio przy RTV, pkt 3.3.C), router (łącze internetowe 1 Gb/s pobieranie, 300 Mb/s wysyłanie), switche zarządzalne, Access Point Wi-Fi, rozdzielnia sieciowa z patchpanelem oraz główna rozdzielnia elektryczna (z pomiarem zużycia energii na 3 fazach). QNAP i sieć w mieszkaniu są zasilane przez **UPS**.
3. **Biuro** (część pomieszczenia *Sypialnia + Biuro* od strony korytarza, bez okna; za szklaną ścianką loftową z podwójnymi drzwiami przesuwnymi jest sypialnia):
   * Podwójne biurko do pracy z dwoma kinkietami **Philips Hue RGB** na ścianie.
   * **Dell Wyse J4105** na półce przy biurku (obok `E1002`) — obsługa e-papieru (*Larapaper*, poza projektem Alfreda); planowany host węzła audio biura z mikrofonem na biurku (pkt 3.3.C). Zestawu głośnomówiącego w biurze nie ma. Wyse można przenieść do schowka, ale przy mikrofonie podłączonym przez USB powinien zostać przy biurku.
   * Wyświetlacz **E-ink `E1002`** na półce przy biurku — pogoda i agenda z kalendarza, odświeżanie co 15 minut; poza projektem Alfreda.
   * Czujnik temperatury **Aqara** na środku biurka (osobny od sypialni) i czujka ruchu PIR systemu alarmowego przy drzwiach (od strony szafy).
4. **Sypialnia i Pokój dziecka:**
   * **Sypialnia** (za szklaną ścianką loftową, dostępna wyłącznie przez biuro; okno w ścianie zewnętrznej): Drugi głośnik **Amazon Echo** na półeczce w zagłówku łóżka (dla Alfreda co najwyżej głośnik), czujnik temperatury **Aqara** na komodzie (osobny od biura), *(planowany)* węzeł audio **Home Assistant Voice** na półeczce w zagłówku (ciągły nasłuch, fizyczny wyłącznik mikrofonu). **Brak czujki PIR alarmu:** szkło nie przepuszcza podczerwieni, więc czujka w biurze nie widzi sypialni, gdy drzwi przesuwne są zamknięte — to luka w ochronie alarmowej. Przewodowej czujki nie będzie; ewentualnie bezprzewodowa.
   * **Pokój dziecka** (pokój Romka, 14,4 m², osobne drzwi z korytarza, zamknięte, gdy Romek śpi): Czujnik temperatury **Aqara** na boku szafy od strony drzwi, czujka ruchu PIR systemu alarmowego przy drzwiach, kamera **TP-Link Tapo** na blacie biurka w rogu pokoju od strony sypialni (odizolowana sieciowo VLAN; nagrania z dźwiękiem w QVR Pro; Alfred bierze z niej pojedyncze klatki do identyfikacji osób oraz dźwięk do poleceń i transkrypcji — pkt 1.6 i 3.3.C).

### 2.3. Piwnica (Kotłownia i opomiarowanie budynku)
* **Ogrzewanie i CWU:** Kocioł gazowy **Viessmann**, zasobnik ciepłej wody użytkowej (CWU), rozdzielacz ogrzewania podłogowego z siłownikami/zaworami (8 pętli w mieszkaniu, A–H — pkt 2.2). Grzejnik w łazience jest na obiegu CO. Kocioł pracuje w trybie pogodowym i utrzymuje w mieszkaniu stałą temperaturę niezależnie od temperatury na zewnątrz; sterowanie ogrzewaniem jest niezależne od Alfreda.
* **Sterowanie i liczniki:** Kontroler **Kincony KC868-A16v3**, odczyt **gazomierza** zintegrowany z Home Assistant na QNAP-ie. **Wodomierz** (ze zdalnym odczytem, rozliczany przez wspólnotę) nie jest jeszcze w Home Assistant — integracja planowana (propozycja: [DESIGN-wydatki.md](DESIGN-wydatki.md), rozdz. 5).
* **Rozliczenia mediów:** prąd — Tauron, taryfa G13; gaz — myORLEN (dawniej PGNiG); woda i ścieki — wspólnota mieszkaniowa przez zarządcę (zaliczki i rozliczenie według wodomierza ze zdalnym odczytem), razem z opłatami za części wspólne, śmieci i fundusz remontowy.

---

## 3. Zaproponowana Architektura Rozwiązania

### 3.1. Topologia połączeń (Politechnika ↔ mieszkanie)

```
SERWEROWNIA NA POLITECHNICE
  Newton (Supermicro 4U, 2× Xeon E5-2698 v4, 512 GB RAM, zasilacz 1200 W, Proxmox VE, bez GPU)
  ├── VM-AI-Context (VM 107 alfred: jedna maszyna na obu gniazdach — HPS i Alfred, pkt 3.3.A)
  │   ├── HPS — CPU, gniazdo 1, własne rdzenie; niezależny od Alfreda (pkt 3.3.L, DESIGN-hps.md)
  │   │   ├── fuzja mmWave i kamer, analiza obrazu z klatek kluczowych, tożsamość (sticky identity)
  │   │   ├── rejestr tożsamości i biometria (PostgreSQL), stan bieżący (Redis), klasa obecności, alerty
  │   │   └── strumień stanu dla Alfreda, MQTT dla Home Assistant, podgląd na planie mieszkania
  │   ├── Alfred — CPU, gniazdo 1 (pozostałe rdzenie): ścieżka krytyczna i dźwięk
  │   │   ├── rozpoznawanie mowy (Parakeet TDT 0.6B v3, drugie przejście Canary-1B-v2; sherpa-onnx)
  │   │   ├── wektor głosu, bramka audio (VAD, Smart Turn, słowo „Alfred”, arbitraż), orkiestrator,
  │   │   │   router Gemini, filtr na wyjściu (egress_guard), Piper, osadzenia i reranker
  │   │   └── Redis (L1 tylko w RAM, stan bieżący), PostgreSQL (L2, L3, profile osób, sejfy, archiwa)
  │   └── Alfred — CPU, gniazdo 2: model językowy w tle (llama.cpp, MoE z ok. 3 mld aktywnych parametrów)
  │       └── L2, Wingman, klasyfikacja faktów, streszczenia wiadomości, briefingi,
  │           kontekst gotowy do użycia, tryb awaryjny bez Gemini; nocą model nocny
  ├── VM OPNsense: brama maszyn wirtualnych i koniec tunelu VPN do mieszkania
  └── VM TrueNAS (ZFS 40 TB): kopia nagrań z kamer (z QNAP-a)
  Galileo (Athlon II X4, 12 GB RAM, Proxmox VE z kontenerami LXC)
  └── signal-cli-rest-api (konto Alfreda; konto Przemka tylko do archiwizacji),
      mostki WhatsApp i Messenger (tylko odczyt), harmonogram zadań (cron)
        │
        │  tunel VPN site-to-site (OPNsense na Newtonie ↔ mieszkanie)
        │  internet: VM-AI-Context tylko Gemini API, ElevenLabs, Google Calendar API (odczyt) i push;
        │  Galileo tylko serwery komunikatorów; HPS bez internetu
        ▼
MIESZKANIE (ul. Boczna, łącze 1 Gb/s / 300 Mb/s): sieci zaufana, IoT bez internetu, kamery bez internetu
  Schowek: QNAP TS-453D (Home Assistant + MCP, rejestrator nagrań, Jellyfin, kopia baz Alfreda,
           serwer Tang — propozycja), Kincony T16M, PLC (alarm, Modbus RTU/TCP), sterowanie windą
           projektora i ekranem, rozdzielnia z pomiarem energii, router, switche, AP
  Węzły audio z ciągłym nasłuchem (pkt 3.3.C):
  ├── salon: tablet przy wejściu, stół (Jabra + Raspberry Pi Zero 2 W), aneks (HA Voice),
  │          szafka RTV (ReSpeaker XVF3800 + Brix, sygnał wzorcowy z Denona)
  ├── biuro: Jabra + Dell Wyse (który obsługuje też e-papier przez Larapaper — poza Alfredem)
  └── sypialnia: HA Voice w zagłówku łóżka; pokój Romka: mikrofon Tapo; łazienka bez mikrofonów
  Kamery: Reolink Duo 2V (salon), kamera tabletu, Dahua (korytarz kamienicy, poza mieszkaniem),
          Tapo (pokój Romka: klatki do identyfikacji i mikrofon)
  Czujniki: mmWave M1–M7 (propozycja: Everything Presence Pro), PIR alarmu (przez PLC), kontaktrony,
            Aqara (temperatura, dym, zalanie), Nuki, przycisk dzwonka, domofon Aco (pkt 3.3.I)
  Wyjścia: głośniki węzłów audio, tablet, Hue, automatyka HA; obecność i alerty HPS-u w MQTT i HA;
           status Alfreda w MQTT, HA i webhookach
           (pkt 3.3.K), który pokazuje np. Ulanzi TC001
  Echo (RTV, sypialnia): co najwyżej głośnik; robot Xiaomi: HPS czyta tylko jego stan z HA
PIWNICA: Viessmann, CWU, podłogówka, Kincony KC868-A16v3, gazomierz, wodomierz
```

### 3.2. Szczegółowy przebieg działania (End-to-End)

Obok Alfreda działa niezależny **HPS** (krok 1), który dostarcza wiedzy o tym, kto i gdzie jest w mieszkaniu. Alfred działa na dwóch torach (pkt 1.8). **Tło** pracuje bez przerwy: transkrypcja, synteza i przygotowanie kontekstu. **Ścieżka krytyczna** startuje dopiero po wywołaniu Alfreda przez Przemka lub Martę i korzysta z tego, co tło już przygotowało.

```mermaid
flowchart TD
    subgraph TLO["Tło (zawsze)"]
        P["HPS (osobny system): osoby, tożsamość, klasa obecności"]
        T["Transkrypcja rozmów do L1"]
        S["Model w tle: L2, Wingman, streszczenia"]
        X["Kontekst gotowy do użycia"]
        P --> X
        T --> S --> X
    end
    subgraph KRYT["Ścieżka krytyczna (po wywołaniu)"]
        A["Bramka audio: słowo „Alfred”"] --> B{"Mówi Przemek lub Marta?"}
        B -- nie --> Z["Brak reakcji"]
        B -- tak --> C["Rozpoznanie mowy z priorytetem (CPU)"]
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

#### Krok 1: Śledzenie osób i tożsamość — HPS (niezależny od Alfreda)
Śledzeniem i rozpoznawaniem tożsamości zajmuje się **HPS** — osobny system (własne usługi, rdzenie i baza w maszynie Alfreda), który działa także wtedy, gdy usługi Alfreda są wyłączone (pkt 3.3.L, [DESIGN-hps.md](DESIGN-hps.md)). Alfred, Home Assistant i podgląd na planie mieszkania są jego odbiorcami. Punkty poniżej opisują pracę HPS-u; zasady — pkt 1.6.

1. **Źródła sygnałów** (wszystkie lokalne, przez VPN do HPS-u na Newtonie):
   * czujniki mmWave (pkt 2.2): ślady $(x, y)$ w każdym pomieszczeniu, a z łazienki tylko „zajęta / wolna”;
   * Reolink Duo 2V: obraz salonu (sylwetki, poza, twarze, wygląd);
   * kamera tabletu: twarz osoby przed ekranem;
   * Dahua: twarze wyłącznie przy naszych drzwiach (pkt 1.6);
   * Home Assistant: Nuki (otwarcie drzwi, a jeśli integracja to przekazuje — także czyj odcisk palca lub kod), kontaktrony, czujki PIR alarmu (z PLC), obecność telefonów domowników, przycisk dzwonka przy drzwiach mieszkania, domofon Aco (pkt 3.3.I), stan TV i Denona, stan alarmu, stan robota Xiaomi;
   * z kamery Tapo w pokoju Romka HPS bierze pojedyncze klatki do identyfikacji osób (dźwięk z niej trafia do Alfreda, pkt 3.3.C);
   * Alfred (opcjonalnie): wektory głosu z wypowiedzi, bez dźwięku — do dopasowania tożsamości mówcy (krok 2 pkt 7).
2. **Fuzja śladów:** ślady mmWave i detekcje z kamery są łączone po pozycji i czasie w jeden obiekt `TrackedEntity`: osobę (`TrackedPerson`, pkt 1.1), zwierzę albo robota.
   * **Kalibracja Reolinka:** obraz Duo 2V jest panoramą sklejoną z dwóch obiektywów, więc jedna macierz homografii nie wystarczy. Mapowanie obrazu na rzut opiera się na siatce punktów kalibracyjnych na podłodze, osobno dla każdej połowy obrazu.
   * **Czujniki mmWave:** pozycje przeliczamy na układ rzutu na podstawie miejsca montażu i kierunku czujnika.
3. **Tożsamość (*sticky identity*):** twarz, głos, sylwetka i wygląd przypisują tożsamość do śladu. Przy przejściu przez drzwi tożsamość przechodzi razem ze śladem. Ponowna identyfikacja według pkt 1.6.
4. **Bilans osób:** nowa osoba może się pojawić tylko w drzwiach wejściowych (kontaktron, Nuki, Dahua, tablet). Przy drzwiach balkonowych wraca tylko ten, kto wcześniej wyszedł na balkon. Ślad, który pojawia się wewnątrz pomieszczenia bez przejścia przez drzwi, nie jest nową osobą: to kot, robot, rozdzielony ślad albo zakłócenie czujnika. Nie zmienia trybu, dopóki kamera lub głos nie potwierdzą człowieka. Po restarcie HPS-u ślady w pomieszczeniach mają status „nieznany”: tryb jest najbardziej restrykcyjny do czasu identyfikacji, ale bez alarmu `INTRUSION`.
5. **Kot i robot** (pkt 1.6):
   * **Kot:** w polu kamery rozpoznaje go detektor obiektów (klasa „kot”). Poza kamerą wskazuje go bilans osób oraz cechy celu: mały i szybki (o ile czujnik podaje takie dane). Miejsca kota (kuweta, miski, legowisko — do wskazania) dostają strefy o obniżonym zaufaniu.
   * **Robot:** gdy Home Assistant zgłasza sprzątanie, ślady poruszające się w sprzątanym pomieszczeniu są oznaczane jako robot (po pozycji, jeśli integracja ją podaje). Stacja dokująca jest strefą wykluczoną.
   * Kot i robot nie wchodzą do `present_people` i nie zmieniają trybu. Gdy w domu nie ma ludzi (`AWAY`), `INTRUSION` wymaga zdarzenia wejścia (drzwi wejściowe lub balkonowe, alarm z PLC) albo potwierdzenia człowieka przez kamerę.
6. **Klasa obecności i tryb mieszkania:** HPS wyznacza klasę obecności z listy osób (kategorie, `is_child`, pewność tożsamości) — wartości jak tryby z pkt 1.2; zaostrza ≤ 1 s, łagodzi po ok. 2 min spójnych danych — i publikuje ją Alfredowi oraz Home Assistant. Silnik trybów Alfreda przyjmuje ją jako tryb mieszkania, dokłada nakładki (`REMOTE_AUDIENCE`, tryb prywatny) i każdą zmianę publikuje (Redis pub/sub) do `brain_loader`, routera powiadomień, ścieżki krytycznej i statusu Alfreda (pkt 3.3.K).
7. **Obciążenie:** gdy w mieszkaniu jest dużo osób (np. ponad 6), analiza obrazu i ponowna identyfikacja działają rzadziej (mniej klatek na sekundę, ponowna identyfikacja co ok. 60 s). HPS ma własne rdzenie, więc nawet pod pełnym obciążeniem nie zabiera mocy Alfredowi.
8. **Alarm:**
   * Gdy alarm jest uzbrojony, a M1 wykryje człowieka w sypialni (luka bez czujki PIR, pkt 2.2), HPS zgłasza zdarzenie, a automatyzacja w Home Assistant wysyła alert na telefony i zegarki Przemka i Marty — także wtedy, gdy Alfred nie działa. Tak samo działa alert `INTRUSION`.
   * Gdy wszyscy wyjdą, Alfred proponuje na zegarku uzbrojenie alarmu, według zasad z pkt 1.4.
   * Rozbrajanie pozostaje zablokowane (pkt 1.4).

#### Krok 2: Węzły audio, transkrypcja i pamięć L1/L2 (tło, bez przerwy)
1. **Węzły audio** (pkt 3.3.C) wysyłają dźwięk do bramki audio na Newtonie **w sposób ciągły**: ok. 256 kb/s na węzeł (16 kHz), czyli przy łączu 300 Mb/s bez znaczenia. Ciągły nasłuch obejmuje salon, biuro i sypialnię (D3).
2. **Na węźle:**
   * sprzętowe usuwanie echa własnego głośnika (AEC) i tłumienie szumu;
   * lokalny bufor wtrąceń i dżingli, dioda „słucham”, fizyczne wyciszenie mikrofonu;
   * węzeł przy RTV dostaje dodatkowo sygnał wzorcowy z Denona, więc usuwa też dźwięk telewizora i kina domowego.
3. **Na Newtonie (`audio_gateway`)**, osobno dla każdego strumienia:
   * wykrywanie mowy (`Silero VAD`);
   * wykrywanie słowa „Alfred” (`openWakeWord`, własny model obejmujący formy „Alfred” i „Alfredzie”) — jeden model i jedna konfiguracja dla wszystkich węzłów;
   * arbitraż (okno 300 ms): gdy ten sam głos słyszy kilka węzłów, wygrywa węzeł najbliższy mówiącej osobie według HPS-u; przy remisie — wyższy SNR; twarz przed tabletem liczy się tylko wtedy, gdy należy do mówiącego.
4. **Wyjątki:**
   * **rozmowa zdalna w biurze:** węzeł biura wstrzymuje wysyłanie, a słowo „Alfred” wykrywa lokalnie Dell Wyse (pkt 1.10);
   * **tryb prywatny** (pkt 1.2 pkt 7): bramka nie transkrybuje rozmów, działa tylko wykrywanie słowa „Alfred”;
   * **fizyczne wyciszenie** mikrofonu: węzeł niczego nie wysyła.
5. **Odrzucanie dźwięków, które nie są wypowiedziami obecnych:**
   * głos samego Alfreda słyszany przez inne węzły — po znaczniku czasu odtwarzania i profilu głosu Alfreda;
   * telewizor i druga strona wideorozmowy — głos, którego nie da się przypisać żadnej śledzonej osobie w zasięgu węzła (pozycja i głos);
   * gdy gra Denon albo projektor, węzły bez sygnału wzorcowego (stół, aneks, tablet) mają wyższy próg słowa wybudzającego (U5).
6. **Zamiana mowy na tekst** (szczegóły i porównanie modeli: [docs/transkrypcja.md](docs/transkrypcja.md)):
   * jeden model do wszystkiego — **Parakeet TDT 0.6B v3** w `sherpa-onnx` (INT8, CPU): polecenia (`PRIORITY_WAKE`, na zarezerwowanych rdzeniach), rozmowy do L1, „naciśnij i mów”, notatki i wiadomości głosowe;
   * **drugie przejście — Canary-1B-v2** dla fragmentów, przy których Parakeet jest niepewny, poleceń bez pasującej encji i nagrań z kwotami; wygrywa wynik z wyższą pewnością i lepszym dopasowaniem do słownika domu;
   * pocięcie wypowiedzi: Silero VAD i Smart Turn (wykrywanie końca wypowiedzi), z marginesem 0,2–0,3 s;
   * słownik domu (F26, pkt 3.3.C): dopasowanie przybliżone po rozpoznaniu, a w dekoderze — podbijanie słów kluczowych, jeśli środowisko uruchomieniowe na to pozwala; liczby i kwoty — parser polskich liczebników;
   * whisper zostaje tylko do porównania w pomiarach (sekcja 6 pkt 19); pod obciążeniem transkrypcja do L1 może się opóźnić o kilka sekund.
7. **Kto mówi:** Alfred wylicza wektor głosu z wypowiedzi (CAM++ albo ECAPA-TDNN — do porównania) i wysyła go do HPS-u razem z węzłem, czasem i — jeśli węzeł go podaje — kierunkiem głosu. HPS dopasowuje go do profili głosu i do pozycji śladów i zwraca osobę mówiącą (*Speaker-to-Location Binding*, pkt 1.1). Biometria głosu jest przechowywana tylko w HPS-ie.
8. **L1** (`Redis`, osobna instancja bez zapisu na dysk, okno 5 min): `[19:42] Przemek (stół): …`, `[19:43] Gość Tomek (stół): …`. L1 nigdy nie opuszcza Newtona.
9. **L2** (model ciągły, CPU — gniazdo 2, później GPU; co 15–30 s): przyrostowa synteza bieżącej rozmowy (ok. 400 tokenów) — temat, stanowiska rozmówców, ustalenia, otwarte pytania. Ten sam przebieg zasila wyzwalacze Wingmana (pkt 1.3). Do chmury może trafić tylko L2. Nocą model nocny scala L2 z całego dnia i przenosi ustalenia do L3 (pkt 1.8).

#### Krok 3: Wywołanie Alfreda i bramka tożsamości (początek ścieżki krytycznej)
1. Bramka audio wykrywa słowo „Alfred” i oznacza fragment flagą `PRIORITY_WAKE`.
2. **Sygnał „słucham”** (≤ 0,3 s, pkt 1.9) pojawia się tylko wtedy, gdy HPS widzi przy węźle osobę z listy uprawnionych (pkt 1.6). Jeśli przy węźle są wyłącznie inne osoby, węzeł nie reaguje.
3. **Weryfikacja mówcy** — głos na słowie wybudzającym i poleceniu oraz pozycja śledzonej osoby (dopasowanie w HPS-ie, krok 2 pkt 7). Gdy HPS nie działa, Alfred nie przyjmuje poleceń głosowych z węzłów, a „naciśnij i mów” i Signal działają z tożsamością z telefonu:
   * `resident:przemek` lub `resident:marta`, gdy zgadzają się głos i pozycja → **pełne uprawnienia**;
   * jeden z nich, ale potwierdzony tylko głos → **tylko proste polecenia domowe**, bez danych z sejfów i spraw domowych (U2);
   * osoba z dostępem podstawowym (`voice_access = basic`, pkt 1.6) → **proste polecenia domowe i wiedza ogólna**, bez danych domu;
   * osoby spoza listy (`resident:romek`, `family:*`, `guest:*` i inni bez dostępu głosowego, `stranger:*`), głos nierozpoznany, telewizor, głos Alfreda → **ODRZUĆ** bez żadnej reakcji. Wypowiedź zostaje w L1 jak każda inna.
4. Przemek i Marta mogą rozmawiać z Alfredem jednocześnie, w osobnych sesjach (`alfred:dialogue:<user_id>`).
5. W trybie `CARETAKER` głosem mogą wywołać Alfreda tylko osoby z listy — opiekun z dostępem podstawowym wydaje proste polecenia (to realizuje funkcję F5). Rodzice wydają pozostałe polecenia z Signala lub zegarka.
6. **„Naciśnij i mów” (F23):** nagranie z iPhone'a omija wykrywanie słowa „Alfred”. Tożsamość wynika z telefonu przypisanego do osoby i jest potwierdzana głosem: głos właściciela daje uprawnienia jego kanału prywatnego, inny głos — tylko proste polecenia domowe. Polecenia spoza domu działają według zasad trybu `AWAY` (F13).

#### Krok 4: Reakcja lokalna i kontekst
1. **Rozpoznanie polecenia bez modelu językowego** (CPU: gramatyki zdań HA z lematyzacją, dopasowanie nazw urządzeń i pomieszczeń, router na osadzeniach; cel ok. 20 ms, do zmierzenia), poprzedzone autopoprawkami mówiącego (F26, pkt 3.3.C); gdy router nie jest pewny — Gemini szybki:
   * **proste polecenie domowe** (światło, scena, ekran projekcyjny, klimat, minutnik, dopisanie do listy zakupów, *„mam rozmowę”*, *„tryb prywatny”*, *„zapomnij ostatnie 5 minut”*, *„tego nie zapisuj”*) → wbudowane rozpoznawanie intencji Home Assistant (polskie zdania) albo lokalna obsługa w orkiestratorze, tylko dla encji z białej listy Alfreda → wykonanie → dżingiel (≤ 1,0 / 1,8 s, pkt 1.9);
   * **pozostałe** → Gemini, z modelem i poziomem rozumowania według pkt 1.7.
2. **Wtrącenie:** jeśli 1,2 s po końcu wypowiedzi nic nie gra, węzeł odtwarza z bufora krótkie *„Już sprawdzam…”*.
3. **Kontekst** składany jest deterministycznie, bez uruchamiania dużych modeli lokalnych:
   * z kontekstu gotowego do użycia (`context:snapshot`), który tło odświeża przy każdej zmianie i co 30–60 s (pkt 1.8). Zawiera: kto jest obecny (kategorie, strefy, czynności), stan bieżącej rozmowy z L2 i najbliższe wydarzenia;
   * z plików `brain/` i sejfu, które `brain_loader` wybiera według **kanału odpowiedzi**:
     * kanał publiczny → pliki dozwolone w bieżącym trybie i nakładkach;
     * kanał prywatny → `HOUSEHOLD` i sejf pytającego, nigdy sejf drugiej osoby.
   * Jeśli tryb zmienił się po zbudowaniu `context:snapshot`, obowiązuje bardziej restrykcyjny z dwóch.
4. **Kanał odpowiedzi** ustalany jest przed wysłaniem zapytania do Gemini. Domyślnie jest nim głos w strefie pytającego. Alfred wybiera zegarek lub Signal, gdy:
   * w tym pomieszczeniu trwa rozmowa zdalna (pkt 1.10);
   * pytanie dotyczy danych niedozwolonych na głos w bieżącym trybie. Wtedy Alfred mówi tylko *„Wysłałem Ci to na zegarek”*, chyba że pytający pozwoli powiedzieć na głos (pkt 1.2 pkt 3, U12).

#### Krok 5: Gemini — rozumowanie, narzędzia, mediator
1. **Router Gemini** (pkt 3.3.D) dobiera model i poziom rozumowania według pkt 1.7:
   * po błędzie 429 lub 503 od razu przełącza na model zastępczy;
   * gdy limity wszystkich modeli są wyczerpane, odpowiada model lokalny z zapowiedzią *„Działam w trybie oszczędnym”*.
2. **Co dostaje Gemini:**
   * treść polecenia;
   * kontekst zsyntetyzowany: L2, `context:snapshot` i fakty dozwolone dla kanału (dane z sejfu tylko w zapytaniu właściciela — pkt 1.2, D1);
   * prawdziwe imiona osób, żeby odpowiedź była poprawnie odmieniona (pkt 1.1, D2);
   * definicje narzędzi dozwolonych dla kanału i trybu (pkt 4.3).
   * Gemini nigdy nie dostaje L1, surowych wiadomości, pozycji $(x, y)$, biometrii ani kodów.
3. **Filtr na wyjściu** (pkt 3.3.E) sprawdza każde zapytanie przed wysłaniem i zapisuje je w dzienniku wysyłek.
4. **Narzędzia:** wywołania z Gemini przechodzą przez orkiestrator i `SafetyPolicy` (pkt 1.4 i 4.3). Narzędzia zwracają wyłącznie dane zsyntetyzowane. Wiadomości dostają się do Gemini tylko jako streszczenia przygotowane w tle (`message_digests`), nigdy jako surowa treść.
5. **Ochrona przed wstrzykiwaniem poleceń (U20):** streszczenia wiadomości od osób spoza domowników, zaproszenia w kalendarzu, wyniki wyszukiwania i wypowiedzi gości trafiają do Gemini jako dane w wydzielonym bloku, nie jako polecenia. Jeśli w danej turze był taki blok, wszystko poza światłem i multimediami wymaga potwierdzenia głosowego pytającego.
6. **Mediator i fact-checker:** stanowiska stron z L2 i weryfikacja faktów (wyszukiwarka, kalendarz, L3 w zakresie kanału), według zasad z pkt 1.1 (U6).
7. **Potwierdzenia:** proste polecenia obsługuje ścieżka lokalna (krok 4). Jeśli polecenie trafiło do Gemini, ale okazało się pojedynczą akcją bez aktywnego dialogu, Gemini zwraca `[CHIME_CONFIRM]` (dżingiel). W aktywnym dialogu potwierdza krótko słowami.
8. **Dygresja (*Tactful By-the-Way*):** tylko według trzech warunków z pkt 1.1, w tym najwyżej jedna na 30 minut (U7).

#### Krok 6: Odpowiedź
1. **Mowa „od ogółu do szczegółu”:** pierwszy fragment tekstu z `generate_content_stream`, do pierwszego znaku interpunkcyjnego, trafia otwartym WebSocketem do **ElevenLabs Flash v2.5** (TTFS < 0,6 s, pkt 1.1). Odpowiedź gra głośnik węzła, który wygrał arbitraż. Zaczyna mówić, zanim reszta odpowiedzi jest gotowa.
2. **Głos zapasowy:** gdy ElevenLabs nie działa albo skończył się limit, Alfred mówi głosem **Piper** (polski głos, CPU Newtona).
3. **Kontrola tuż przed wypowiedzeniem:** jeśli w trakcie generowania tryb się zaostrzył (np. weszła osoba obca), orkiestrator przerywa mowę i wysyła resztę kanałem prywatnym.
4. **`[CHIME_CONFIRM]`** → dżingiel z lokalnego bufora węzła, bez ElevenLabs.
5. **`---SIGNAL---`** → szczegóły (linki, tabele, zestawienia) bezgłośnie w rozmowie 1:1 pytającego z Alfredem na Signalu (osobny numer Alfreda, pkt 1.5).
6. **Rozmowa zdalna w pomieszczeniu pytającego:** Alfred nie mówi. Odpowiedź idzie na zegarek lub Signal, a polecenia domowe potwierdza mignięciem światła (pkt 1.10).

### 3.3. Szczegółowy opis pozostałych podsystemów

#### A. Podział zasobów
Ten przydział **zastępuje opis z pkt 2.1** tam, gdzie się różni: briefingi i zadania wsadowe nie działają na Galileo — modele językowe do tych zadań działają na Newtonie (pkt 1.8), a Galileo tylko uruchamia zadania według harmonogramu; zamiast `whisper.cpp` mowę na tekst zamienia Parakeet w `sherpa-onnx` (pkt 1.8). Śledzenie i biometria są w HPS-ie — osobnych usługach z własnymi rdzeniami, bazą i dyskiem w tej samej maszynie co Alfred (pkt 3.3.L). **Zasada (20.12): wszystko liczy się na CPU, z przypisaniem procesów i pamięci do węzłów NUMA; Newton nie ma dziś karty graficznej, a karta jest opcjonalnym przyspieszeniem, kupowanym dopiero wtedy, gdy pomiary pokażą wąskie gardło** (przydział NUMA, pomiary i kryteria: [docs/cpu-numa.md](docs/cpu-numa.md)).

| Zasób | Zadania | Uwagi |
| :--- | :--- | :--- |
| GPU — **brak** (20.12) | — | wszystko liczy się na CPU: osadzenia i reranker w części usług, modele językowe w części modeli |
| GPU — później albo stopniowo (propozycja: używana **GeForce RTX 3060 12 GB**, później druga taka sama; alternatywa: używana **RTX 3090 24 GB**) | szybki model lokalny do trybu awaryjnego i zadań w tle oraz osadzenia i reranker. Przy jednej 3060 część ekspertów głównego modelu liczy CPU (gniazdo 2) albo w całości działa mniejszy model (np. Bielik 11B); przy 24 GB (dwie 3060 albo 3090) cały główny model MoE ok. 30B działa na GPU; nocą modele mogą się zamieniać (model nocny na GPU, model ciągły na CPU). Rozpoznawanie mowy na CUDA (Canary jako pierwsze przejście), jeśli zostanie miejsce w pamięci. Karty trafiają do maszyny Alfreda (żadna z rozważanych kart nie dzieli się między maszyny wirtualne) | kryterium: szybkość dla Alfreda na złotówkę, prąd bez znaczenia. Najlepszy stosunek dają tanie karty z dużą pamięcią: dwie 3060 (ok. 2600 zł) mieszczą cały model, a 3090 (ok. 6000 zł) jest ok. 1,8 razy szybsza, ale droższa w przeliczeniu na szybkość (szacunki w rozdz. 0h, do potwierdzenia pomiarem). Pierwsza karta w gnieździe x16 przy CPU2 (tam działa proces modelu), druga w drugim gnieździe x16 — wcześniej trzeba przenieść dysk NVMe z przejściówki do gniazda PCIe 3.0 x8 (wystarczą mu 4 linie). Titan Z pomógłby niewiele (architektura z 2014 r., tylko stary sterownik). Porównania kart: [docs/gpu.md](docs/gpu.md), rozdz. 0b–0h |
| CPU, gniazdo 1 — HPS w maszynie Alfreda (rdzenie 2–6 i ich drugie wątki, 10 vCPU) | fuzja mmWave i kamer, analiza obrazu z klatek kluczowych, rozpoznawanie twarzy, sylwetki i wyglądu, dopasowanie głosu, rejestr tożsamości i biometria, klasa obecności, alerty, podgląd na planie | niezależny od Alfreda (pkt 3.3.L): osobne usługi, rdzenie i baza; bez internetu; obciążenie do zmierzenia |
| CPU, gniazdo 1 — maszyna Alfreda, część usług (rdzenie 7–13 i ich drugie wątki, 14 vCPU) | rozpoznawanie mowy (Parakeet TDT 0.6B v3 i drugie przejście Canary-1B-v2 w `sherpa-onnx`, INT8; polecenia na zarezerwowanych rdzeniach), wektor głosu (CAM++ albo ECAPA-TDNN), bramka audio (VAD, Smart Turn, słowo wybudzające), orkiestrator, router Gemini, filtr na wyjściu, osadzenia i reranker, Redis, PostgreSQL, Piper | ścieżka krytyczna ma pierwszeństwo; obciążenie do zmierzenia — w razie potrzeby część transkrypcji na gnieździe 2 |
| CPU, gniazdo 2 — maszyna Alfreda, część modeli (rdzenie 26–39, 14 vCPU; drugie wątki 66–75 jako 10 zapasowych vCPU) | **model ciągły** (`llama.cpp`, MoE z ok. 3 mld aktywnych parametrów; zmierzone 20.12 dla Bociana S na 14 rdzeniach: generowanie 9,2–9,5 tokena/s, wczytywanie promptu 45 tokenów/s — wolniej od szacunku 10–20, ogranicza moc obliczeń (drugie wątki rdzeni i dekodowanie spekulatywne MTP spowalniają, a osadzenia czytane z dysku na żądanie nic nie kosztują; w Q4_K_M przepakowanym z IQ3_S (21.12): 12,4 i 52 tokeny/s przy tej samej jakości); propozycja: **Bocian S 1.0**, sekcja 6 pkt 18): L2, Wingman, klasyfikacja faktów, streszczenia wiadomości, briefingi, `context:snapshot`; odczyt zdjęć paragonów i faktur z najniższym priorytetem (pkt 3.3.J); tryb awaryjny bez Gemini, dopóki nie ma szybszego modelu na GPU. **Nocą model nocny** (propozycja: **Qwen3.8-27B**, model gęsty, Q5–Q8; zmierzone 20.12 na 14 rdzeniach gniazda 2: generowanie 1,96 tokena/s w Q8_0 i 2,89 w Q4_K_M, wczytywanie promptu tylko ok. 9 i 12 tokenów/s): porządkowanie L2 → L3, dziennik dnia, graf wiedzy; co miesiąc głęboka przebudowa (na CPU może trwać kilka nocy) | proces przypięty do gniazda 2 i jego pamięci (NUMA); maszyna wirtualna Alfreda bez swapu, z dużymi stronami pamięci (*HugePages*, do pomiaru). Bocian S 1.0 to polska adaptacja Qwen4-35B-A3B (Apache 2.0), dostrojona do procedur, wywoływania narzędzi i odmiany imion; obsługę obrazu dziedziczy po modelu bazowym (do sprawdzenia na paragonach). Repozytorium GGUF (20.12) ma wersję 1.01 w dwóch plikach, które razem tworzą jeden model: wagi w IQ3_S (18,4 GB) i osadzenia warstwowe (*per-layer embeddings*) `ple-Q4_0` (11,5 GB, bez tokenizera) — razem ok. 30 GB. Według karty modelu osadzenia ładuje się opcją `--ple` (w `llama.cpp` jest też `--lazy-mode`, które czyta je z dysku na żądanie, więc nie muszą w całości zajmować RAM), a `llama.cpp` wymaga dołączonej do modelu poprawki `nvfp4_act_sat.patch`: Bocian był trenowany z kwantyzacją aktywacji i bez niej pisze zepsuty tekst. Poprawkę i skrypt uruchomieniowy trzeba przejrzeć przed użyciem — ten kod przetwarza surowe transkrypcje. Architektura `qwen4exp` (opis w pliku GGUF): 3 z 4 warstw rekurencyjne (SSM), co czwarta z pełną uwagą i rzadkim indeksem, więc pamięć podręczna KV jest mała także przy długim kontekście; 256 ekspertów, 8 aktywnych; głowica MTP do dekodowania spekulatywnego (`--spec-type draft-mtp`, do zmierzenia). Myślenie jest domyślnie włączone (poziom high) — model ciągły pracuje z wyłączonym (`BOCIAN_THINK=off` albo `reasoning_effort: off` w zapytaniu). Poprawka pasuje tylko do wersji `llama.cpp` wskazanej przez autorów (`c873d177`) i dodaje 115 linii obliczeń w czterech plikach (bez sieci i uruchamiania poleceń; przegląd z 20.12), a skrypt uruchamia `llama-server` tylko na 127.0.0.1. Potrzebne są więc dwie kompilacje `llama.cpp`: przypięta z poprawką dla Bociana i bieżąca dla pozostałych modeli. Aktualizacje `llama.cpp` dla Bociana (także poprawki bezpieczeństwa) zależą od autorów poprawki — to ryzyko utrzymania do obserwowania. Repozytorium nie ma też pliku `mmproj`, więc w `llama.cpp` Bocian nie odczyta obrazu; paragony może wtedy czytać model nocny (Qwen3.8-27B ma `mmproj`). Stały początek promptu w pamięci podręcznej `llama-server`, żeby nie wczytywać go od nowa (układ promptu i zasady — niżej, „Kontekst modelu lokalnego”). Model ciągły i model nocny to dwa procesy `llama.cpp` — na tych samych rdzeniach nie działają jednocześnie (aktywnie czekające wątki przeszkadzają sobie): w czasie nocnego przebiegu zadania modelu ciągłego czekają, a pilne idą przez model ciągły na rdzeniach usług (vCPU 10–16), które nocą mają mało pracy. Model ciągły bez trybu rozumowania (*thinking*), który na CPU kosztuje setki tokenów; model nocny może go używać oszczędnie, a długi kontekst (256K) wykorzystuje partiami — wczytanie tak długiego wejścia na CPU trwałoby godzinami. Ocena propozycji: [docs/propozycja-v5.md](docs/propozycja-v5.md) |
| RAM 512 GB | maszyna Alfreda 160 GB: 80 GB z węzła 0 (HPS oraz usługi, bazy i bufory Alfreda) i 80 GB z węzła 1 (model ciągły ok. 19–20 GB (Bocian S: wagi 18,4 GB; osadzenia warstwowe 11,5 GB czytane z dysku na żądanie bez straty szybkości — w RAM tylko używane wiersze), model nocny ok. 17–29 GB, pamięć podręczna KV) | zapas liczony dla każdego węzła osobno — na węźle 1 szac. ok. 20 GiB w najgorszym przypadku ([docs/newton-przygotowanie.md](docs/newton-przygotowanie.md), rozdz. 4) |
| Dyski | maszyna Alfreda: jeden dysk 256 GB na NVMe (`rpool`, cienko przydzielany) — system, aktywne modele, bazy Alfreda i HPS-u; na TrueNAS (NFS, ZFS RAIDZ1 40 TB) duże, rzadko używane dane: archiwum modeli, nagrania do porównań rozpoznawania mowy, eksporty | dysku maszyny nie ma na TrueNAS: dyski HDD mają opóźnienia rzędu milisekund, a Alfred i HPS zależeliby od działania innej maszyny; kopia całego `rpool` i tak jest na TrueNAS ([docs/newton-przygotowanie.md](docs/newton-przygotowanie.md), rozdz. 3) |
| Galileo (Athlon II X4, Proxmox VE, LXC) | `signal-cli-rest-api`, mostki WhatsApp i Messenger (tylko odczyt), konektory Lidl Plus i poczty (pkt 3.3.J), harmonogram zadań (`cron`), który uruchamia zadania na Newtonie | sam nie uruchamia modeli (brak AVX i SSE4.2); obrazy kontenerów muszą działać na podstawowym x86-64 |
| QNAP TS-453D | Home Assistant + MCP, rejestrator nagrań z kamer, Jellyfin; propozycje: kopia zapasowa baz Alfreda i serwer Tang (pkt 3.3.G) | nagrania mają kopię na Newtonie (VM TrueNAS) |
| Gigabyte Brix J3160 | propozycja: host węzła audio przy RTV (pkt 3.3.C) | dziś bez roli; 2 porty USB (macierz i karta dźwiękowa), cichy |

**Przydział NUMA** (każdy węzeł: 20 rdzeni i 256 GB pamięci w 4 kanałach; szczegóły, pule rdzeni i ustawienia: [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 2 i 6):
* **Jedna maszyna na obu węzłach — Alfred i HPS** (decyzje z 20.12, sekcja 6 pkt 23; VM 107 `alfred`, w tym dokumencie `VM-AI-Context`): gość widzi dwa węzły NUMA (2 gniazda po 24 vCPU). Na węźle 0 hosta: 80 GB oraz 10 vCPU dla HPS-u i 14 vCPU dla usług Alfreda; na węźle 1: 80 GB, 14 vCPU dla modeli i 10 zapasowych vCPU na drugich wątkach ich rdzeni (oba gniazda gościa muszą mieć tyle samo vCPU). Pamięć przypinają wpisy `numa0` i `numa1` (`hostnodes`, `policy=bind`), a każdy vCPU osobno — skrypt Proxmoksa (*hookscript*), bo `affinity` przypina tylko cały proces maszyny. W gościu HPS, usługi Alfreda i modele działają w kontenerach Docker Compose (decyzja z 20.12; [deploy/alfred-vm](deploy/alfred-vm/README.md)) z własnymi vCPU (`cpuset`), pamięcią i sieciami: HPS i usługi na węźle 0, `llama.cpp` na węźle 1 (`numactl --membind=1` w kontenerze); HPS i modele bez internetu (pkt 3.3.G). Pozostałe maszyny leżą na jednym węźle (`numa0: hostnodes=…,policy=bind` i `affinity` z ich puli). Konfiguracja i polecenia: [docs/newton-przygotowanie.md](docs/newton-przygotowanie.md);
* węzeł 0 (gniazdo 1, rdzenie 0–19 i ich drugie wątki 40–59): host (rdzenie 0–1; także wątki wejścia-wyjścia maszyny Alfreda), HPS (2–6), usługi Alfreda (7–13: rozpoznawanie mowy z rdzeniami zarezerwowanymi dla poleceń, bramka audio, orkiestrator, bazy), pula 14–19 (12 wątków) dla TrueNAS, OPNsense i ingress;
* węzeł 1 (gniazdo 2, rdzenie 20–39 i wątki 60–79): modele (26–39, 14 rdzeni) — model ciągły, a nocą model nocny; wątki `llama.cpp` na rdzeniach fizycznych, wagi i pamięć podręczna KV z pamięci węzła 1 (wagi w pamięci procesu, `--load-mode none`); drugie wątki 66–75 to 10 zapasowych vCPU maszyny Alfreda (domyślnie nieużywane). Pula 20–25 (12 wątków) dla pozostałych maszyn (windows-server 12 vCPU, webtop 16 vCPU — decyzja z 20.12, debian-kruchy i docker po 16 vCPU, docelowo najwyżej 12). Tu trafi też ewentualna karta graficzna (gniazdo x16 przy CPU2);
* bez swapu w maszynie Alfreda — zawartość pamięci (m.in. L1 i bieżące nagrania) nie może trafić na dysk, a z nim do kopii maszyny i repliki na TrueNAS; modele i tak zostają w RAM (wagi w pamięci procesu, `--load-mode none`, a bez swapu nie mogą trafić na dysk; osadzenia Bociana też w RAM, `--lazy-mode off`, żeby przy generowaniu nie czekać na wspólny dysk), a przed brakiem pamięci chronią limity pamięci kontenerów i samokontrola (gdyby było trzeba — zram, czyli skompresowany swap w RAM, bez zapisu na dysk); przezroczyste duże strony pamięci (THP) już działają, więc stałe strony 1 GB tylko wtedy, gdy pomiar pokaże zysk; maszyna Alfreda bez scalania stron pamięci (`allow-ksm: 0`); pamięć podręczna ZFS hosta (ARC) ograniczona do 32 GiB (było 64 GiB; decyzja z 20.12). Gdyby zabrakło pamięci — np. przy starcie maszyny z całą pamięcią zablokowaną (przekazane urządzenie PCI, w przyszłości karta graficzna) — można zejść niżej (np. do 16 GiB), bo dyski maszyn mają własne pamięci podręczne, a TrueNAS własny ARC;
* maszyna TrueNAS (kopia nagrań) — na węźle 0, bo ma przekazany kontroler SATA z chipsetu, który jest przy CPU1 (przeniesiona 20.12): pamięć przypięta do węzła 0, 12 vCPU w puli 14–19 (od 20.12; wcześniej przejściowo rdzenie 2–19) z niższą wagą (`cpuunits`), żeby scrub i kopie nie zabierały mocy HPS-owi i rozpoznawaniu mowy.

**Kontekst modelu lokalnego** (ustalenia z 22.12). Prompt wczytuje się na CPU z prędkością ok. 50 tokenów/s (3 tys. tokenów kontekstu to ok. 60 s), więc przy każdym pytaniu wczytywana jest tylko jego zmienna końcówka:
* **Układ promptu**, od części najstabilniejszej do najbardziej zmiennej: (1) prompt systemowy i opis narzędzi; (2) fakty dozwolone w każdym trybie (adres, domownicy, urządzenia, stałe zasady) — części 1–2 to wiadomość systemowa; (3) poprzednie wymiany rozmowy jako osobne wiadomości czatu (pytanie i odpowiedź, bez faktów dobranych wtedy do pytania); (4) fakty dobrane do bieżącego pytania z grafu wiedzy, przefiltrowane przez kod według trybu i kanału odpowiedzi (`brain_loader`, sekcja 3 krok 4); (5) kto mówi, data i godzina, kto jest w domu, tryb domu i sekcja aktywnego trybu z `00_IDENTITY_AND_VOICE.md`; (6) pytanie — części 4–6 to ostatnia wiadomość użytkownika ([prompts/fragments/turn-context.md](prompts/fragments/turn-context.md)). Historia stoi przed faktami do pytania, bo fakty zmieniają się przy każdym pytaniu, a historia tylko przyrasta. Przy pytaniu wczytywana jest tylko ostatnia wiadomość (i poprzednia odpowiedź): szac. 300–700 tokenów, czyli ok. 6–14 s, i 3–5 s odpowiedzi (najwyżej trzy zdania).
* **Pamięć podręczna `llama-server`** (wersja Bociana): stan po wczytaniu promptu w RAM (`--cache-ram`, domyślnie do 8 GiB), punkty kontrolne stanu dla modeli hybrydowych (`--ctx-checkpoints`), dobór slotu według podobieństwa promptu i zapis slotów do plików (`--slot-save-path`). Bocian ma 3 z 4 warstw rekurencyjnych, więc zapamiętany stan wykorzystuje się tylko wtedy, gdy nowy prompt dokładnie przedłuża zapamiętany początek. Serwer robi punkty kontrolne stanu na początku każdej wiadomości użytkownika (kod `llama-server`, sprawdzone 22.12), więc wystarczy wiadomość systemowa identyczna co do znaku i historia jako osobne wiadomości czatu; orkiestrator rozgrzewa początek po każdej jego zmianie, gdy model jest wolny — po nocnej przebudowie wiedzy i rano po pracy modelu nocnego, bo restart kontenera i noc kasują pamięć podręczną. Test: `deploy/alfred-vm/tools/cache-test.sh` (ile tokenów serwer przetworzył, a ile wziął z pamięci, także po zajęciu obu slotów przez inne zapytania).
* **Zamiast sesji tematycznych** z przygotowanym kontekstem (propozycja z 22.12) — jeden wspólny początek i fakty dobierane do pytania: sesje tematyczne mylą się przy pytaniach przekrojowych (kalendarz, rodzina i dojazd naraz), mnożą warianty (temat × obecne osoby × wersja wiedzy), starzeją się po każdej zmianie wiedzy (przebudowa zabiera CPU odpowiedziom na żywo) i trzymają historię z poprzedniego trybu.
* **Prywatność:** pamięć podręczna nie jest pamięcią modelu — model widzi tylko tokeny bieżącego promptu, a zapamiętany stan jest używany tylko przy identycznym początku. W prompcie nie ma informacji z poleceniem „nie mów”: stały początek zawiera tylko fakty dozwolone w każdym trybie, a fakty zależne od trybu (sejfy, `hidden_from`, dzieci, goście) trafiają tylko do części 3. Każda wymiana w historii ma znacznik trybu, w którym się odbyła; po przejściu na bardziej restrykcyjny tryb wymiany z luźniejszego wypadają z promptu (przy zmianie składu osób — nowa rozmowa). Przed mową orkiestrator sprawdza tryb ponownie (ktoś mógł wejść w trakcie generowania): jeśli w prompcie był fakt niedozwolony dla osób obecnych teraz, odpowiedź idzie kanałem prywatnym (sekcja 3 krok 4). Tajemnic nie pilnuje model (test z 21.12: niespodzianki nie ukrył żaden model, Bocian raz na dwie serie).
* **Tryby domu i polecenia sterowania** — przez narzędzia (np. `set_house_mode` z zamkniętą listą trybów opisanych w definicji narzędzia), nie przez znaczniki w tekście. Kod sprawdza uprawnienia i blokady (pkt 1.4) i wykonuje polecenie w Home Assistant; potem orkiestrator kończy turę dżinglem albo krótkim zwrotem (pkt 1.1) bez drugiego przebiegu modelu (szac. 5–10 s mniej na CPU), a przy błędzie mówi krótki komunikat. Stałe polecenia („tryb nocny”, „dobranoc”, „wychodzimy”) rozpoznaje orkiestrator bez modelu (pkt 1.8, krok 3). Co robi dany tryb — sceny i skrypty w Home Assistant; bieżący tryb domu jest w części 5. Tryby prywatności (pkt 1.2) ustawia orkiestrator na podstawie obecności, nie głosem.
* **Prompt systemowy** — [prompts/system/local-voice.md](prompts/system/local-voice.md) (propozycja Przemka z 22.12 z poprawkami: pierwsze zdanie jako krótka odpowiedź jak w pkt 1.1, blok danych z zewnątrz jak w U20; tylko dla modelu lokalnego — zawiera adres i imiona, nie trafia do chmury). Stały, bez daty i godziny; znacznik `[MORE]` orkiestrator usuwa i zamienia na pytanie „Powiedzieć więcej?”; limit trzech zdań sprawdza też kod. Prompty pozostałych zadań (L2, fakty, streszczenia, Wingman, briefing, paragony, nocne porządkowanie wiedzy) są umiejętnościami w [prompts/](prompts/README.md), z formatem wyniku wymuszanym gramatyką serwera.

#### B. Pamięć L1–L3, sejfy i baza wiedzy `.md`
* **L1** — `Redis` (osobna instancja bez zapisu na dysk), okno 5 min: surowy przebieg rozmów z mówcą i strefą. Używana tylko lokalnie (synteza L2, analiza Wingmana). Nigdy nie opuszcza Newtona.
* **L2** — `PostgreSQL`: synteza bieżącej rozmowy (ok. 400 tokenów), osobno dla każdej strefy rozmowy (np. stół, biuro). Przechowywana do końca rozmowy i 24 h później. Może trafić do Gemini.
* **L3** — `PostgreSQL`: długoterminowe fakty.
  * **Zakres:** `HOUSEHOLD`, `PRIVATE:przemek` albo `PRIVATE:marta`.
  * **Flagi:** `RELATIVES` (dostępne dla rodziny), `HIDE_FROM_CHILDREN`, `CARETAKER` (potrzebne opiekunowi Romka).
  * **Listy osób:** `known_to` i `hidden_from` (pkt 1.2 pkt 6, U13).
  * Zakres, flagi i listy nadaje model w tle (*Fail-Safe Private*); domownik może je zmienić.
* **Z L2 do L3 (U16):** po rozmowie model ciągły wyciąga ustalenia i pyta o nie w rozmowie na Signalu, np. *„Zapisać: wyjazd w Bieszczady z Tomkiem i Kasią 15.03?”*. Do L3 trafiają dopiero po potwierdzeniu. Polecenie *„zapamiętaj”* zapisuje od razu. Nocą model nocny porządkuje L3: łączy duplikaty, wskazuje sprzeczne i nieaktualne fakty, odświeża osadzenia i powiązania; zmiany treści faktów proponuje do potwierdzenia tak samo.
* **Sejfy (U14):** sejf to fakty L3 z zakresem `PRIVATE:<user_id>` (tabela `memory_l3`), poza repozytorium git. Na razie bez szyfrowania; gdyby wróciło, fakty z zakresem `PRIVATE` przejdą do osobnej, szyfrowanej tabeli. Każdy odczyt faktu z sejfu trafia do dziennika (`vault_access_log`), który widzi właściciel. Usunięcie jest rzeczywiste.
* **Wyszukiwanie:**
  * pełnotekstowe: `tsvector` ze słownikiem polskim ispell/hunspell (PostgreSQL nie ma wbudowanego polskiego), ranking BM25 przez rozszerzenie (wybór przy implementacji; sprawdzić obsługę polskiej odmiany);
  * wektorowe: `pgvector` i wielojęzyczny model osadzeń (także dla grafu wiedzy).
* **Graf wiedzy (GraphRAG w PostgreSQL, decyzja z 20.12):** encje (osoby, miejsca, wydarzenia, przedmioty, organizacje, tematy) i relacje między nimi, powiązane z faktami L3 (tabele w pkt 4.2). Osobna baza grafowa nie jest potrzebna — przy skali jednego domu wystarczą PostgreSQL, `pgvector` i zapytania rekurencyjne; do rozszerzenia Apache AGE (zapytania openCypher) można wrócić, gdyby zapytania o powiązania okazały się trudne.
  * **Wyszukiwanie dla pytania:** encje startowe (pełnotekstowo, wektorowo i według słownika domu) → ich sąsiedztwo w grafie, 1–2 kroki (`WITH RECURSIVE`) → powiązane fakty L3, a przy pytaniach ogólnych streszczenia grup encji → reranker → model ciągły składa z tego zwięzły kontekst. Do Gemini trafia tylko ten kontekst (dane zsyntetyzowane). Proste pytania nadal obsługuje samo wyszukiwanie hybrydowe.
  * **Uprawnienia:** każda encja i relacja ma zakres, flagi oraz listy `known_to` i `hidden_from`; relacja dziedziczy najwęższy zakres z faktów źródłowych (np. encja „Marta” jest wspólna, ale relacja „prezent dla Marty” jest w sejfie kupującego). Filtr działa na każdym kroku przechodzenia po grafie, w kodzie zapytań; propozycja: dodatkowo zasady dostępu do wierszy (*Row-Level Security*) w PostgreSQL.
  * **Co noc (model nocny):** kandydaci faktów z L2 dnia, o które model ciągły nie zapytał po rozmowie (U16, zbiorczo na Signalu); encje i relacje z nowych potwierdzonych faktów (niepewne połączenia osób — do potwierdzenia); duplikaty, sprzeczności i fakty nieaktualne wśród nowych faktów; osadzenia; dziennik dnia (zsyntetyzowany, z zakresami jak fakty).
  * **Co miesiąc — głęboka przebudowa:** pełne przejście po L3 i grafie partiami, jako zadanie wznawiane od miejsca przerwania (`kb_jobs`; na CPU może trwać kilka nocy): łączenie encji występujących pod różnymi nazwami, sprzeczności i nieaktualne fakty w całej bazie, nowe powiązania między odległymi faktami, streszczenia grup encji (osobno dla każdego zakresu), ponowne osadzenia po zmianie modelu osadzeń. Zmiany treści faktów i łączenie osób są proponowane do potwierdzenia, a raport zmian trafia na Signal.
* **Archiwum wiadomości:** surowe wiadomości zostają lokalnie. Model w tle tworzy z nich streszczenia wątków i dni (`message_digests`), i tylko te streszczenia zwracają narzędzia dla Gemini. Wiadomości głosowe są najpierw rozpoznawane lokalnie (F25): plik dźwiękowy jest usuwany po rozpoznaniu, a w archiwum zostaje transkrypcja z oznaczeniem `voice` i pewnością rozpoznania.
* **Pliki Markdown** (`/opt/alfred/brain/`, wersjonowane w `git`, bez danych z sejfów) — wiedza i zasady domu, które trafiają do kontekstu; polecenia dla modeli (prompty systemowe i umiejętności z formatem wyniku) są w repozytorium w [prompts/](prompts/README.md):
  * `00_IDENTITY_AND_VOICE.md` — persona, *Progressive Elaboration*, dżingiel a potwierdzenie słowne, zasady mediatora i dygresji, polszczyzna, warianty zachowania dla trybów (ładowana jest sekcja aktywnego trybu);
  * `01_PRIVACY_AND_MODES.md` — `STRICT_LOCAL`, kanały publiczne i prywatne, tryby i nakładki, twarde blokady, zasady Wingmana;
  * `02_HOUSEHOLD_PROFILE.md` — domownicy (Przemek, Marta, Romek), kot, robot, topologia mieszkania i piwnicy. Rejestr osób jest w bazie HPS-u (rejestr tożsamości) i Alfreda (profile osób, pkt 4.2), nie w pliku;
  * `03_RECURRING_AND_SEASONAL.md` — przeglądy, ubezpieczenia, serwis kotła i klimatyzacji;
  * `04_ACTIVE_TASKS.md` — wspólne zadania i listy spraw;
  * `07_CARE_ROMEK.md` — informacje dla opiekunów Romka (tryb `CARETAKER`), które przygotowują rodzice;
  * cotygodniowa konserwacja (`cron`, niedziela 03:00): archiwizacja odhaczonych zadań i `git commit`.
  * Dawne pliki `05_PRIVATE_PRZEMEK.md` i `06_PRIVATE_MARTA.md` zastępują sejfy w bazie.

#### C. Węzły audio, tablet i automatyka
* **Węzły audio** — ciągły nasłuch w salonie, biurze i sypialni (D3). Propozycja sprzętu, uzasadnienie i ceny: [docs/mikrofony.md](docs/mikrofony.md); schemat: [docs/img/schemat_audio.png](docs/img/schemat_audio.png).

  | Węzeł | Sprzęt | Uwagi |
  | :--- | :--- | :--- |
  | `tablet_entrance` | Xiaomi Pad 7 (planowany) | klatki z przedniej kamery trafiają do HPS-u (rozpoznanie twarzy); widok osobisty (pkt 1.2) |
  | `table_dining` | Jabra Speak2 40 + Raspberry Pi Zero 2 W pod blatem | zbiera głos do 2,3 m; przycisk wyciszenia |
  | `kitchen` | Home Assistant Voice | z dala od okapu |
  | `rtv` | ReSpeaker XVF3800 (USB) + Brix + karta dźwiękowa USB z wejściem liniowym | sygnał wzorcowy z Denona: konwerter z izolacją transformatorową, podłączony równolegle do zacisków kanału centralnego — bezpieczny dla wzmacniacza i bez wpływu na dźwięk z kolumn ([docs/mikrofony.md](docs/mikrofony.md)); głośnik Alfreda: mały głośnik przy macierzy |
  | `office` | Jabra Speak2 40 na biurku + Dell Wyse na półce | w trakcie rozmowy zdalnej słowo „Alfred” wykrywa lokalnie Wyse (pkt 1.10) |
  | `bedroom` | Home Assistant Voice na półeczce w zagłówku | fizyczny wyłącznik mikrofonu |

  * **Mikrofony kamer** (strumień dźwięku RTSP z kamery, równolegle z nagrywaniem w QVR Pro):
    * Reolink (salon) — źródło pomocnicze: słowo „Alfred” i polecenia, przy stole i drzwiach balkonowych także transkrypcja (od etapu 3);
    * Tapo (pokój Romka) — słowo „Alfred”, polecenia (np. *„Alfred, zgaś światło”*) i ciągła transkrypcja (od etapu 3);
    * ograniczenia do sprawdzenia w etapie 2: pasmo 8–16 kHz, opóźnienie strumienia RTSP, brak usuwania echa i odpowiedzi głosowej z kamery — odpowiedź idzie wtedy na najbliższy głośnik Alfreda albo na zegarek.
  * **Bez mikrofonów:** łazienka.
  * **Oprogramowanie:**
    * hosty Linux (Raspberry Pi przy stole, Brix przy RTV, Wyse w biurze): `edge_audio_streamer` — przechwytywanie i odtwarzanie dźwięku, bufor wtrąceń i dżingli, stan przycisku wyciszenia (USB HID), szyfrowany strumień do bramki audio; na Wyse dodatkowo lokalne `openWakeWord` na czas rozmów zdalnych;
    * satelity ESPHome (Home Assistant Voice): natywne API ESPHome w trybie wykrywania słowa po stronie serwera, czyli z ciągłym strumieniem 16 kHz. Alfred łączy się z nimi bezpośrednio (`aioesphomeapi`); zapasowo przez Assist w Home Assistant (protokół Wyoming);
    * tablet: aplikacja z ciągłym strumieniem do bramki (do wyboru przy implementacji).
  * **Słowo „Alfred”:** własny model `openWakeWord` (formy „Alfred” i „Alfredzie”), trenowany na próbkach syntetycznych z polskich głosów i na nagraniach domowników. Test przy włączonym TV: ≤ 1 fałszywe wybudzenie na dobę na węzeł (pkt 1.9).
  * **Amazon Echo** (RTV, sypialnia): dla Alfreda co najwyżej głośnik. Tylko lokalny dźwięk — przez Bluetooth z pobliskiego hosta albo wejściem liniowym, jeśli model Echo je ma. Nigdy przez komunikaty Alexy, bo wtedy tekst odpowiedzi trafiałby do Amazona.
* **Tablet przy wejściu** (Xiaomi Pad 7, Fully Kiosk Browser): węzeł audio i widok osobisty (pkt 1.2 pkt 5, U15).
* **Słownik domu i autopoprawki (F26):**
  * **Słownik** (`household_lexicon`, pkt 4.2): imiona z formami (rejestr tożsamości HPS-u i profile osób, także goście), aliasy encji i nazwy pomieszczeń z Home Assistant, produkty z paragonów, nazwy miejsc z kalendarza oraz słowa dopisane przez domowników (*„Alfred, zapamiętaj słowo…”* albo na Signalu). Wpisy mają zakres jak fakty L3: rozpoznawanie mowy korzysta ze wszystkich, ale każdy domownik widzi i poprawia tylko wspólne i swoje.
  * **Rozpoznawanie mowy:** wynik przechodzi przez dopasowanie przybliżone do słownika, także po uproszczonej wymowie (np. „rom ku” → „Romku”), z progiem, żeby nie poprawiać na siłę. W samym dekoderze słowa najbardziej prawdopodobne w danej chwili (imiona obecnych osób, urządzenia w pomieszczeniu) są podbijane, jeśli środowisko uruchomieniowe na to pozwala. Poprawki rozpoznania zgłaszane przez domowników trafiają do słownika.
  * **Autopoprawki mówiącego** (reguły, bez modelu językowego): z *„zgaś… nie, przyciemnij światło w kuchni”* zostaje *„przyciemnij światło w kuchni”*, a z *„o drugiej, a nie, o trzeciej”* — godzina trzecia (zwroty „nie”, „a nie”, „znaczy”, „czekaj”, „albo nie”). Krótkie *„nie, w sypialni”* do ok. 15 s po poleceniu poprawia ostatnie polecenie tej samej osoby (`alfred:last_command`, pkt 4.1).
  * **Tekst dla ludzi** (notatki, wiadomości do drugiego domownika) jest porządkowany jak w aplikacjach do dyktowania: bez wypełniaczy, z interpunkcją i z uwzględnieniem poprawek mówiącego.
* **„Naciśnij i mów” na iPhonie (F23):**
  * skrót iOS (przycisk czynności, przycisk na ekranie blokady albo widżet) nagrywa polecenie i wysyła je szyfrowanym połączeniem do bramki audio — w sieci domowej bezpośrednio, poza domem przez VPN. Każdy telefon ma własny klucz (`ptt_devices`, pkt 4.2), który po zgubieniu telefonu można odwołać;
  * bramka pomija wykrywanie słowa „Alfred”; dalej jak przy poleceniu głosowym: rozpoznanie mowy ze słownikiem domu, weryfikacja głosu właściciela telefonu (pkt 3.2, krok 3), klasyfikacja i `SafetyPolicy`;
  * odpowiedź: tekst (opcjonalnie także dźwięk) w powiadomieniu na telefonie albo na zegarku; na głos przez węzeł w pomieszczeniu tylko na prośbę (*„powiedz na głos”*) i zgodnie z trybem mieszkania;
  * nagranie jest usuwane po rozpoznaniu i nie trafia do L1;
  * to najprostsze wejście głosowe — może działać, zanim powstaną węzły audio (moduł 8).
* **Notatki i wiadomości głosowe (F24, F25):** Galileo (`signal-cli` i mostki) pobiera nagrania i przekazuje je na Newtona. Tam są dekodowane (`ffmpeg`) i rozpoznawane (Parakeet ze słownikiem domu), a plik jest usuwany. Notatki do Alfreda mają pierwszeństwo przed wiadomościami z czatów, bo ktoś czeka na odpowiedź. Minuta nagrania to kilka sekund pracy CPU.
* **Status dla innych urządzeń** (np. Ulanzi przy RTV) — pkt 3.3.K. Wyświetlacze e-ink `E1001` i `E1002` nie należą do projektu: pokazują pogodę i kalendarz (pkt 2.2).
* **Powiadomienia prywatne:** `notify_wingman(user_id, title, body, priority)`:
  * Przemek → Apple Watch (`notify.mobile_app_iphone_przemek`);
  * Marta → Garmin Venu 3S (`notify.mobile_app_iphone_marta`);
  * gdy telefon jest w sieci domowej, powiadomienia idą lokalnie (U18).
* **Pilne alarmy (F1):** czujnik dymu i czujniki zalania (docelowo także czad i gaz w kotłowni) uruchamiają automatyzację w Home Assistant, która działa niezależnie od Alfreda. Alfred dodaje komunikat we wszystkich pomieszczeniach, powiadomienia krytyczne na iPhonach i miganie lamp. Nie może ich wyciszyć ani wyłączyć.
* **Automatyka:**
  * oświetlenie (Kincony T16M z PLC, kinkiety Hue);
  * kino (Denon, projektor na windzie, ekran, TV, dekoder, PS5);
  * klimatyzacja AUX; ogrzewanie i CWU — tylko tryb `HOLIDAY` w HA (włącz / wyłącz) i odczyt temperatur oraz stanu kotła;
  * uzbrajanie alarmu (PLC, Modbus) i zamykanie Nuki.
  * Twarde blokady i zakresy wartości — pkt 1.4 i 4.3.
* **Robot Xiaomi:** jego stan z Home Assistant czyta HPS (krok 1).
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
* **Ostatni szczebel:** model lokalny, z krótszymi odpowiedziami i zapowiedzią trybu oszczędnego.
* **Wersje modeli:** przypięte w konfiguracji. Przy każdej odpowiedzi zapisywana jest wersja, która faktycznie odpowiedziała (`gemini_usage`). Po zmianie wersji uruchamia się zestaw testów regresji po polsku: persona, mówienie od ogółu do szczegółu, odmiana imion, `[CHIME_CONFIRM]`, `---SIGNAL---`, zasady prywatności.
* **Pamięć podręczna** stałej części promptu (persona, zasady, definicje narzędzi).

#### E. Filtr na wyjściu i dziennik wysyłek (implementacja pkt 1.2)
* Każde wywołanie usługi chmurowej przechodzi przez jeden moduł, `egress_guard`. Pozostałe moduły nie mają bezpośredniego dostępu do internetu. Lista dozwolonych adresów w zaporze VM: Gemini API, ElevenLabs, usługi push oraz Google Calendar API (tylko odczyt, pkt 3.3.H).
* **Filtr blokuje:**
  * dosłowne fragmenty L1 i wiadomości (co najmniej 8 kolejnych słów zgodnych ze źródłem; wyjątek — bieżące polecenie);
  * kody i hasła (wzorce i lista sekretów);
  * współrzędne $(x, y)$ i identyfikatory biometryczne.
* **Dziennik `egress_log`:** czas, cel, model, rozmiar i wynik filtra, bez treści. Przechowywany 90 dni.
* ElevenLabs dostaje tylko tekst odpowiedzi Alfreda.

#### F. Tryb rozmowy zdalnej (implementacja pkt 1.10)
* **`call_detector` łączy sygnały:**
  * zasadę osoby samotnej (HPS i VAD);
  * obcy głos z głośników komputera przy biurku;
  * blok „zajęty” w kalendarzu służbowym Przemka (tylko wskazówka);
  * przycisk na biurku, skrót na zegarku albo polecenie *„Alfred, mam rozmowę”*.
* **Stan** w Redis: `call:active:<user_id>` (pomieszczenie, sygnały, od kiedy) i nakładka `REMOTE_AUDIENCE`.
* **Skutki** (pkt 1.10):
  * węzeł biura wstrzymuje wysyłanie dźwięku, a słowo „Alfred” wykrywa lokalnie Wyse; w innych pomieszczeniach wypowiedzi rozmawiającej osoby nie są transkrybowane;
  * z L1 i L2 znikają wypowiedzi rozmawiającej osoby z ok. 60 s przed wykryciem rozmowy;
  * Alfred nie mówi w tym pomieszczeniu, a przy biurku także w sypialni.
* **Dwie osoby w biurze:** zasada osoby samotnej nie zadziała. Najpewniejszy jest wtedy fizyczny przycisk na biurku (np. Zigbee).

#### G. Bezpieczeństwo, sieć i kopie zapasowe
* **Sieć:**
  * osobne VLAN-y bez dostępu do internetu: IoT (czujniki mmWave, Aqara, satelity ESPHome, Tapo) i kamery; do tego sieć zaufana;
  * chmura producentów kamer wyłączona;
  * `VM-AI-Context` łączy się z internetem tylko przez `egress_guard`, Galileo — tylko z serwerami komunikatorów, Lidl Plus i serwerem poczty Alfreda (pkt 3.3.J), a usługi HPS-u nie mają dostępu do internetu. Maszyna Alfreda (z HPS-em) jest w sieci `vmbr2` za OPNsense, na którym kończy się VPN do mieszkania (pkt 2.1). Zapora OPNsense dla jej adresu: sieci mieszkania przez VPN, internet bez ograniczeń tylko na czas instalacji — zanim trafią tam dane z mieszkania — a potem tylko lista dozwolonych adresów. OPNsense widzi jeden adres, więc usługi rozróżniają sieci Dockera i reguły w maszynie: modele są w sieci wewnętrznej bez wyjścia (`internal`), HPS łączy się tylko z sieciami mieszkania (reguły w łańcuchu `DOCKER-USER`), a do internetu wychodzi tylko `egress_guard` (i `apt` oraz budowa obrazów przy aktualizacjach) ([docs/newton-przygotowanie.md](docs/newton-przygotowanie.md), rozdz. 3.2).
* **Szyfrowanie:**
  * dyski maszyny Alfreda (z HPS-em) — **na razie bez szyfrowania** (decyzja z 20.12, pkt 1.9; `rpool` też nie jest szyfrowany). Później można dodać LUKS bez ponownej instalacji (nowy, zaszyfrowany dysk wirtualny, przeniesienie danych z `/srv`, podmiana) z odblokowaniem po restarcie przez Clevis/Tang i serwerem Tang w mieszkaniu (kontener na QNAP). Maszyny odblokują się wtedy same tylko przy połączeniu z mieszkaniem przez VPN, więc wyniesione z serwerowni nie odszyfrują dysków;
  * połączenia między usługami (TLS, klucze API ESPHome), sekrety poza repozytorium.
* **Twarde blokady** (pkt 1.4) działają w warstwie narzędzi i na białej liście usług HA, niezależnie od tego, co zwróci model.
* **Wstrzykiwanie poleceń** — krok 5 pkt 5.
* **Samokontrola (F17):** monitorowanie VPN, mostków komunikatorów (U22), połączenia Signala, kamer, czujników, pamięci (także liczników błędów ECC z EDAC — komunikat przy każdym wzroście), dziennika zdarzeń BMC Newtona (pamięć, temperatury, wentylatory, zasilanie — `ipmitool sel`) i kolejek GPU oraz kosztów API; komunikat, gdy coś przestaje działać. Stan sprzętu Newtona zbiera mały skrypt na hoście Proxmox (np. `cron`) i przekazuje go samokontroli; maszyny wirtualne nie mają dostępu do BMC.
* **Kopie zapasowe:**
  * **co:** bazy PostgreSQL (profile osób, L3, sejfy, archiwum wiadomości, kalendarze, rejestr wydatków) i baza HPS-u (rejestr tożsamości i biometria), oryginały paragonów i faktur oraz pliki `brain/` — codziennie, szyfrowane;
  * **gdzie** (propozycja): na QNAP w mieszkaniu, czyli krzyżowo — nagrania z QNAP-a trafiają na Newtona, a bazy Alfreda z Newtona na QNAP. Kopia na tym samym serwerze nie chroni przed jego awarią. Kopie całych maszyn Proxmox trafiają na udział CIFS `newton-backups` na VM TrueNAS, a cała pula `rpool` (jeden dysk NVMe bez lustra) ma też kopię na TrueNAS — awaria dysku NVMe oznacza odtworzenie, a nie utratę danych. TrueNAS działa jednak na tym samym serwerze, dlatego bazy idą dodatkowo na QNAP. Kopie maszyny Alfreda zawierają bazy z biometrią oraz L2 i L3, więc udział i replika `rpool` mają być dostępne tylko dla konta Proxmoksa. Magazyn `newton-backups` nie usuwa dziś starych kopii (`keep-all`), a obecne zadanie (maszyny 100–102) zachowuje 30 kopii, dlatego maszyna Alfreda dostaje osobne zadanie: co tydzień, 4 ostatnie kopie (najstarsza ma najwyżej ok. 28 dni), z kopią przez obraz tymczasowy na NVMe (*fleecing*), żeby wolny udział na dyskach HDD nie spowalniał zapisów maszyny;
  * **rotacja:** np. 30 dni, więc usunięte dane znikają z kopii najpóźniej po tym czasie — dotyczy też kopii całej maszyny Alfreda na `newton-backups` i repliki `rpool` na TrueNAS;
  * L1 (Redis) nie jest kopiowana.

#### H. Kalendarze (implementacja pkt 1.11)
* **Google Calendar API**, tylko odczyt. Każda osoba udziela zgody (OAuth) na swoje konto: Przemek na prywatny, wspólny i służbowy, Marta na swój prywatny.
* **Uprawnienia:** `calendar.readonly` dla kalendarzy prywatnych i wspólnego; dla służbowego wyłącznie `calendar.freebusy` i zapytania `freebusy.query`, które zwracają same przedziały zajętości.
* **Aplikacja OAuth** w Google Cloud ma stan „In production”. W stanie „Testing” tokeny odświeżania wygasają po 7 dniach. Tokeny są sekretami poza repozytorium.
* **Synchronizacja:** co 5–15 min. Filtr przy imporcie i ograniczenie w bazie dla kalendarza służbowego — pkt 1.11 i 4.2. Surowe odpowiedzi API nie są logowane.
* Dostęp dla Gemini — przez narzędzie `get_calendar_events` (pkt 4.3).

#### I. Domofon (szczegóły: [DESIGN-domofon.md](DESIGN-domofon.md))
* Unifon **ACO INS-UP720B** (jeden przycisk otwierania; Wasz, więc zmiany w nim są możliwe) pracuje na cyfrowej magistrali dwużyłowej ACO, dzwoni tylko przy wywołaniu z kasety przy wejściu do budynku i nie jest połączony z Home Assistant.
* **Docelowo:** moduł ESPHome w unifonie — wykrywanie wywołania przez transoptor i przekaźnik półprzewodnikowy równolegle do przycisku otwierania. Drzwi klatki otwiera domownik w aplikacji Home Assistant, z potwierdzeniem (także spoza domu, przez VPN). Alfred nie może ich otworzyć (pkt 1.4).
* **Szybki start (opcjonalnie):** do czasu montażu modułu wywołanie można rozpoznawać po dźwięku dzwonka unifonu (strumień z tabletu albo z małego satelity przy unifonie).
* **Przycisk dzwonka przy drzwiach mieszkania** jest już w Home Assistant, ale dziś nic nie uruchamia. Co ma robić — decyzja odłożona (propozycja w dokumencie domofonu).
* **Alfred** odróżnia dzwonek przy drzwiach (osoba stoi pod drzwiami i widzi ją Dahua) od wywołania z domofonu (osoba jest na dole). Ogłasza zdarzenie zgodnie z trybem mieszkania, pokazuje obraz z Dahua na tablecie i wysyła powiadomienie na telefony i zegarki — ze zdjęciem z Dahua, które telefon pobiera bezpośrednio z Home Assistant.

#### J. Wydatki i zakupy (implementacja pkt 1.13, szczegóły: [DESIGN-wydatki.md](DESIGN-wydatki.md))
* **Przyjęcie dokumentów:** załączniki z rozmowy 1:1 z Alfredem na Signalu, wiadomości ze skrzynki Alfreda i pliki z konektorów trafiają do kolejki dokumentów i lokalnego magazynu. Oryginały zostają lokalnie; duplikaty (ten sam paragon ze zdjęcia i z aplikacji) są scalane. Pliki są otwierane w izolowanym kontenerze bez dostępu do sieci.
* **Odczyt:** JSON z aplikacji — parser; PDF z warstwą tekstu — wyciągnięcie tekstu i model w tle; zdjęcia i skany — model w tle z obsługą obrazu (pkt 3.3.A), zapasowo OCR. Kontrola sum, NIP-u i stawek VAT; przy niepewności Alfred pyta na Signalu.
* **Konektor Lidl Plus:** kontener LXC na Galileo (biblioteka `lidl-plus`, tokeny odświeżania obu kont jako sekrety). Łączy się z internetem tylko z serwerami Lidla; jego działanie monitoruje samokontrola (F17).
* **Konektor poczty:** kontener LXC na Galileo pobiera przez IMAP (TLS) wiadomości wyłącznie z osobnej skrzynki Alfreda, do której reguły w skrzynkach Przemka i Marty przekazują wybrane wiadomości (właściciel — po adresie z plusem). Przetwarza tylko nadawców z listy, z poprawnym podpisem domeny (DKIM/ARC); po imporcie usuwa wiadomości ze skrzynki. Alfred nie wysyła e-maili. Szczegóły i powód, dla którego Gemini nie dostaje dostępu do skrzynek: [DESIGN-wydatki.md](DESIGN-wydatki.md), rozdz. 2.1.
* **Rachunki i przelewy:** zestawienie przelewów (odbiorcy, numery kont sprawdzone z historią, kwoty, tytuły, kody QR w standardzie ZBP) powstaje lokalnie i idzie prosto na Signal Przemka — bez Gemini.
* **Ostrzeżenia o nietypowych kosztach** to statystyka w bazie; **pomysły na prezenty** oznacza model w tle przy klasyfikacji faktów (moduł 11) — pomysł jest zapisywany osobno, bez reszty rozmowy.
* **Home Assistant:** lista zakupów `todo.lista_zakupow` (dopisywanie z szybkiej ścieżki lokalnej, sugestie Alfreda), czujniki kosztów mediów wystawiane przez Alfreda do wykresów, strefy sklepów (lokalizacja telefonów) do przypomnień.
* **Obliczenia:** statystyka zapasów, koszty mediów i raporty to zapytania SQL i zwykły kod — bez modeli i bez GPU.

#### K. Status Alfreda dla innych urządzeń (MQTT, webhooki, Home Assistant)
* **Cel:** Alfred publikuje bieżący stan swojej pracy, a inne urządzenia i automatyzacje mogą go pokazywać albo na niego reagować — np. matryca Ulanzi przy RTV pokazuje wykrywanie mowy, tryb prywatny, tryb mieszkania i to, że Alfred mówi. Te urządzenia nie należą do projektu: Alfred tylko publikuje status i niczego od nich nie odczytuje.
* **Kanały (wszystkie tylko w sieci domowej):**
  * **MQTT** — broker w mieszkaniu (np. Mosquitto obok Home Assistant na QNAP-ie), z uwierzytelnianiem i TLS. Tematy `alfred/…` z flagą `retain`, więc nowy odbiorca od razu dostaje bieżący stan. Publikować w `alfred/#` może tylko Alfred.
  * **Home Assistant** — encje tworzone automatycznie przez MQTT Discovery, np. `sensor.alfred_tryb_mieszkania`, `binary_sensor.alfred_tryb_prywatny`, `binary_sensor.alfred_mowi`, `binary_sensor.alfred_online`. Można ich używać w automatyzacjach i na panelach.
  * **Webhooki** — po każdej zmianie Alfred wysyła JSON metodą `POST` na adresy z listy w konfiguracji, np. do automatyzacji HA albo prosto do urządzenia z własnym API.
* **Tematy:**

  | Temat | Wartość | Kiedy |
  | :--- | :--- | :--- |
  | `alfred/online` | `online` / `offline` | połączenie z brokerem; `offline` ustawia broker po utracie połączenia (ostatnia wola MQTT) |
  | `alfred/status/apartment_mode` | tryb mieszkania i nakładki (np. `GUESTS`, `CHILDREN_PRESENT`) | każda zmiana (pkt 1.2) |
  | `alfred/status/privacy` | `on` / `off` i godzina końca | włączenie i koniec trybu prywatnego (pkt 1.2 pkt 7) |
  | `alfred/status/listening/<strefa>` | `on` / `off` / `call` | ciągły nasłuch w strefie, nasłuch wstrzymany (tryb prywatny), rozmowa zdalna (pkt 1.10) |
  | `alfred/status/speech/<strefa>` | `true` / `false` | wykrywanie mowy, wygładzone (zmiana najwyżej co ok. 0,5 s) |
  | `alfred/status/session` | `idle` / `listening` / `thinking` / `speaking` i strefa | po słowie „Alfred” od osoby z listy, w trakcie przetwarzania i odpowiedzi |
  | `alfred/status/health` | `ok` / `degraded` / `error` i krótki powód (np. „model zastępczy”, „brak węzła w biurze”) | samokontrola (F17), co najmniej co 60 s |

* **Prywatność:** status jest publiczny — pokazują go urządzenia, które widzą wszyscy obecni. Dlatego zawiera tylko stany, bez imion, tożsamości, treści rozmów i danych z L1–L3 (np. „rozmowa w biurze”, a nie „Przemek: rozmowa”), i nie trafia do chmury. W Home Assistant historia encji mowy i sesji jest wyłączona z zapisu (recorder), bo pokazywałaby, kiedy kto rozmawiał.
* **Niezawodność:** po awarii Newtona albo VPN odbiorcy widzą `offline` i mogą przejść na stan neutralny. Webhooki są ponawiane z rosnącym odstępem, ale zawsze z najnowszym stanem, bez kolejki starych zmian.
* **Implementacja:** `status_publisher` na Newtonie subskrybuje wewnętrzne zdarzenia (Redis pub/sub) i publikuje je w MQTT i webhookach. Listę tematów można rozszerzać, jeśli nowe pola spełniają zasady prywatności.
* **HPS** publikuje własne tematy (`hps/online`, `hps/health`, klasa obecności, pomieszczenia domowników, liczba osób w pomieszczeniach, alerty) — pkt 3.3.L. `alfred/status/apartment_mode` to klasa obecności z HPS-u z nakładkami Alfreda.

#### L. HPS (*Home Positioning System*) — niezależny system śledzenia osób i tożsamości (szczegóły: [DESIGN-hps.md](DESIGN-hps.md))
* **Co robi:** śledzi każdą osobę (także kota i robota), przypisuje jej tożsamość (*sticky identity*, pkt 1.6), wyznacza klasę obecności i wysyła alerty bezpieczeństwa. Działa w tej samej maszynie wirtualnej co Alfred (decyzja z 20.12), ale jako osobne usługi: własne rdzenie gniazda 1, pamięć, baza i reguły zapory (bez internetu); działa także wtedy, gdy usługi Alfreda są wyłączone. Restart całej maszyny zatrzymuje oba systemy.
* **Co zostaje w Alfredzie:** nasłuch i rozpoznawanie mowy, wektor głosu z wypowiedzi, tryb mieszkania jako zasady dla kanałów publicznych (klasa obecności z nakładkami `REMOTE_AUDIENCE` i trybem prywatnym), profil osoby potrzebny tylko Alfredowi (formy imienia, dostęp głosowy, forma zwracania się, powiadomienia) i wszystkie odpowiedzi.
* **Interfejsy:**
  * dla Alfreda: strumień stanu (`TrackedEntity`, pkt 4.1), zdarzenia (wejścia, wyjścia, potwierdzenie i utrata tożsamości), zapytania (kto jest w strefie, kto stoi przed tabletem, dopasowanie wektora głosu) i rejestr tożsamości (narzędzie `manage_person`);
  * dla Home Assistant (MQTT): klasa obecności, pomieszczenie każdego domownika (w salonie jeden z obszarów: wejście, kuchnia, RTV, salon; tylko przy pewnej tożsamości, np. do automatyzacji światła), liczba osób w pomieszczeniach, alerty i zdrowie — bez współrzędnych, bez tożsamości gości i obcych i bez historii (encje wyłączone z zapisu w HA, niewidoczne na panelach publicznych);
  * podgląd na żywo na planie mieszkania — tylko dla Przemka i Marty.
* **Biometria tylko w HPS-ie:** wektory twarzy, głosu, sylwetki i wyglądu oraz rejestr tożsamości są w jego bazie. Alfred dostaje wyniki dopasowania, nie wektory. Baza HPS-u ma osobną rolę i katalog, niedostępne dla usług Alfreda.
* **Alerty bez Alfreda:** `INTRUSION` i człowiek w sypialni przy uzbrojonym alarmie trafiają z HPS-u do automatyzacji w Home Assistant, która wysyła powiadomienia krytyczne.
* **Awarie:** gdy Alfred nie działa, HPS działa dalej, tylko bez dopasowania głosu. Gdy HPS nie działa, Alfred przyjmuje najbardziej restrykcyjny tryb i nie przyjmuje poleceń głosowych z węzłów; działają „naciśnij i mów” (tożsamość z telefonu) i Signal.
* **Kod:** w tym samym repozytorium co Alfred, w osobnym katalogu, ze wspólną konfiguracją mieszkania (strefy, czujniki i plan z `docs/plan`); wdrażany osobno (własne usługi i aktualizacje w maszynie Alfreda).

#### M. Agenci i subagenci (rozszerzenia, decyzja z 20.12)
Konkretne agenty Przemek dodaje w trakcie pracy systemu; projekt daje im wspólny szkielet i te same zasady co reszcie Alfreda.
* **Agent** — rozszerzenie z jednym celem (np. obserwowanie okazji, przypomnienia o przeglądach, raport kosztów), uruchamiane według harmonogramu, po zdarzeniu (Home Assistant, HPS, nowa wiadomość, kalendarz) albo na polecenie głosem lub na Signalu. **Subagent** — agent wywoływany przez innego agenta albo orkiestrator do zadania cząstkowego (np. wyszukanie, streszczenie, wyciągnięcie danych z dokumentu); wynik wraca do wywołującego, a nie do domowników.
* **Manifest** każdego agenta (YAML w repozytorium, wersjonowany): cel, wyzwalacze, właściciel, dozwolone narzędzia i umiejętności ([prompts/skills/](prompts/README.md)) i zakresy danych (`HOUSEHOLD`, `PRIVATE:<user_id>`), dostęp do chmury (`none` albo tylko dane zsyntetyzowane), dozwolone adresy w internecie (wyłącznie przez `egress_guard`), kanały powiadomień, budżet (czas CPU, tokeny lokalne, udział w limicie Gemini) i model (domyślnie model ciągły).
* **Zasady:**
  * agent działa w tle i ustępuje ścieżce krytycznej (pkt 1.8); modele lokalne liczą na węźle 1 (pkt 3.3.A);
  * subagent dostaje najwyżej uprawnienia wywołującego (część wspólna zakresów), budżet wydzielony z budżetu wywołującego i ograniczoną głębokość wywołań (np. 2 poziomy);
  * obowiązują `SafetyPolicy` i twarde blokady (pkt 1.4), `STRICT_LOCAL` i `egress_guard` (pkt 1.2, 3.3.E) oraz tryby i kanały (pkt 1.2). Agent nie ma własnego dostępu do internetu ani do Home Assistant poza narzędziami;
  * dane osobiste (np. zainteresowania z L3) przetwarza tylko model lokalny; do chmury najwyżej dane zsyntetyzowane, jeśli manifest na to pozwala;
  * nowy agent zaczyna w trybie próbnym (wyniki tylko do dziennika), potem jest włączany; każdego można wyłączyć jednym poleceniem; stan agentów widać w samokontroli (F17).
* **Broker powiadomień** — wspólny dla agentów i funkcji proaktywnych (briefing, ostrzeżenia o kosztach, sugestie zakupowe, `notify_wingman`): deduplikacja, priorytety, okna ciszy, zbiorcze podsumowania, wybór kanału według uprawnień i trybu; wyniki prywatne tylko na kanał prywatny właściciela. Poziom „pilny” tylko dla bezpieczeństwa (pkt 1.4, F1), które i tak obsługuje Home Assistant.
* **Dziennik** `agent_runs` (pkt 4.2): kto i dlaczego uruchomił agenta, czas, wynik, liczba wywołań narzędzi i tokenów — bez treści, 90 dni.
* **Realizacja:** wtyczki w Pythonie z manifestem i rejestr (`AgentRegistry`) uruchamiający je według wyzwalaczy; wzorzec — propozycja v5 (`newton/app/agents/`, [docs/propozycja-v5.md](docs/propozycja-v5.md)). Funkcje rdzenia (L2, Wingman, ścieżka krytyczna, HPS) nie są agentami — działają w stałym przebiegu. Narzędzie dla Gemini do wywołania subagenta (np. `run_subagent`, tylko na kanale prywatnym i w zakresie pytającego) dochodzi razem z pierwszym takim subagentem.

---

## 4. Schemat Danych i Kontrakty Narzędziowe (Specyfikacja dla Agenta)

### 4.1. Struktury stanu w `Redis` (stan bieżący, L1, arbitraż)
Stan osób (`apartment:entities`, `apartment:present_people`) to kopia stanu z HPS-u, aktualizowana jego strumieniem (pkt 3.3.L). Pozostałe struktury należą do Alfreda.

* `apartment:mode` (`STRING`, tryb mieszkania: klasa obecności z HPS-u i nakładki Alfreda): `AWAY` | `SOLO_PRZEMEK` | `SOLO_MARTA` | `FAMILY` | `RELATIVES` | `GUESTS` | `STRANGERS` | `CARETAKER` | `INTRUSION`; `apartment:mode:since` (`STRING`, znacznik czasu).
* `apartment:overlays` (`SET`): `CHILDREN_PRESENT`, `REMOTE_AUDIENCE:<pomieszczenie>`.
* `apartment:present_people` (`SET`): tożsamości osób obecnych w mieszkaniu, bez kota i robota (źródło dla dygresji, Wingmana i trybu).
* `apartment:privacy_mode` (`HASH`): tryb prywatny (pkt 1.2 pkt 7) — `active`, `until`, `requested_by`.
* `apartment:entities` (`HASH` entity_id → JSON `TrackedEntity`):
  * `entity_id`;
  * `kind`: `person` | `pet` | `robot` | `unknown`;
  * `identity`: `resident:przemek` | `resident:marta` | `resident:romek` | `family:<id>:<imię>` | `guest:<id>:<imię>` | `stranger:<nr>` | `pet:kot` | `robot:xiaomi`;
  * `category`: `resident` | `family` | `guest` | `stranger` (puste dla `pet` i `robot`);
  * `is_child`;
  * `identity_confidence` (0–1);
  * `identity_status`: `confirmed` | `uncertain`;
  * `identity_source`: `face` | `voice` | `nuki` | `door_handover` | `manual`;
  * `zone` (w tym `unknown_inside`);
  * `coords_xy` (brak w łazience);
  * `track_sources` (np. `["mmwave:M6", "camera:reolink"]`);
  * `activity`, `is_speaking`, `last_reid_ts`, `last_seen_ts`.
* `memory:l1:stream` (`STREAM` w instancji bez zapisu na dysk, przycinany do 5 min): `{ts, node, zone, speaker_entity_id, speaker_identity, text}`.
* `alfred:dialogue:<user_id>` (`STRING`, TTL 15 s): trwa wymiana zdań z Alfredem (wybór między dżinglem a potwierdzeniem słownym), osobno dla Przemka i Marty.
* `alfred:last_command:<user_id>` (`HASH`, TTL 15 s): ostatnie polecenie domowe i jego parametry — do autopoprawek typu *„nie, w sypialni”* (pkt 3.3.C).
* `call:active:<user_id>` (`HASH`): `room`, `signals`, `since` (pkt 3.3.F).
* `context:snapshot` (`STRING`, JSON): kontekst gotowy do użycia z polami `built_at` i `mode_at_build`. Każdy element ma zakres widoczności i jest filtrowany przy użyciu.
* `audio:arbitration:<utterance_id>` (`HASH`, TTL 300 ms):
  * kandydaci `{node, snr_db, speaker_entity_id, distance_m, face_is_speaker}`;
  * węzły: `tablet_entrance`, `table_dining`, `kitchen`, `rtv`, `office`, `bedroom`;
  * kolejność rozstrzygania: najbliższy mówiącemu (według HPS-u) → wyższy SNR → twarz przed tabletem, tylko jeśli należy do mówiącego.
* `gemini:quota:<model>` (`HASH`): liczniki minutowe i dzienne, `exhausted_until`; `gemini:budget:<rrrr-mm>` (`HASH`): koszt narastająco.
* `wingman:cooldown:<user_id>` (`STRING`, TTL 180 s).
* `node:mute:<node>` (`STRING`): fizyczne wyciszenie mikrofonu węzła, jeśli węzeł je zgłasza.

### 4.2. Schemat tabel w `PostgreSQL` (`VM-AI-Context`)
* `persons` — profil osoby w Alfredzie: `(person_id PK, voice_access ['none'|'basic'|'full'], relation, grammatical_gender ['m'|'f'], name_forms JSONB, address_form ['ty'|'pan'|'pani'], greet_by_name BOOLEAN, notify_service)`. `person_id` to identyfikator z rejestru tożsamości HPS-u, który trzyma imię wyświetlane, kategorię, `is_child`, daty i termin usunięcia ([DESIGN-hps.md](DESIGN-hps.md), rozdz. 7); usunięcie osoby w HPS-ie usuwa też jej profil w Alfredzie.
  * `voice_access = 'full'` wyłącznie dla Przemka i Marty (ograniczenie w bazie); `basic` nadają i odbierają tylko oni (pkt 1.6).
  * `name_forms`: formy imienia w przypadkach i wołacz (pkt 1.1, U8), np. `{"D": "Przemka", "C": "Przemkowi", "B": "Przemka", "N": "Przemkiem", "Ms": "Przemku", "W": "Przemku"}`.
* **Biometria** (rejestr tożsamości `identities` i `biometric_profiles`) jest tylko w bazie HPS-u ([DESIGN-hps.md](DESIGN-hps.md), rozdz. 7); w bazie Alfreda nie ma wektorów twarzy, głosu, sylwetki ani wyglądu.
* `memory_l2`: `(session_id PK, zone, started_at, updated_at, participants JSONB, active_topic, positions JSONB, rolling_summary TEXT, expires_at)`.
* `memory_l3`: `(fact_id PK, scope ['HOUSEHOLD'|'PRIVATE:przemek'|'PRIVATE:marta'], flags TEXT[] ['RELATIVES'|'HIDE_FROM_CHILDREN'|'CARETAKER'], known_to TEXT[], hidden_from TEXT[], owner_id, category, content TEXT, source, confidence, confirmed BOOLEAN, search_tsv TSVECTOR, embedding VECTOR NULL, created_at, expires_at)` — indeks `GIN` na `search_tsv`.
* **Graf wiedzy** (pkt 3.3.B):
  * `kg_entities`: `(entity_id PK, kind ['person'|'place'|'event'|'object'|'organization'|'topic'], name, aliases TEXT[], person_id FK NULL, scope, flags TEXT[], known_to TEXT[], hidden_from TEXT[], summary TEXT, search_tsv TSVECTOR, embedding VECTOR NULL, merged_into FK NULL, created_at, updated_at)`;
  * `kg_relations`: `(relation_id PK, subject_id FK, predicate, object_id FK, scope, flags TEXT[], known_to TEXT[], hidden_from TEXT[], confidence, valid_from, valid_to, source_fact_ids BIGINT[], created_by ['continuous_model'|'night_model'|'person'], confirmed BOOLEAN, created_at)` — zakres najwęższy spośród faktów źródłowych;
  * `fact_entities`: `(fact_id FK, entity_id FK, role)` — powiązanie faktów L3 z encjami;
  * `kg_communities`: `(community_id PK, level, scope, entity_ids BIGINT[], summary TEXT, embedding VECTOR, built_at)` — streszczenia grup encji z głębokiej przebudowy;
  * `kb_jobs`: `(job_id PK, kind ['nightly'|'monthly'], started_at, finished_at, cursor JSONB, stats JSONB, status)` — zadania nocne wznawiane od miejsca przerwania.
* `vault_access_log` (sejfy, U14): `(id, ts, owner_id, record_type ['fact'|'expense'|'gift_idea'], record_id, accessor, purpose, channel)` — każdy odczyt faktu, wydatku albo pomysłu na prezent z zakresem `PRIVATE`; widoczny dla właściciela sejfu.
* `messages_archive` (tylko lokalnie, nigdy do narzędzi Gemini): `(msg_id PK, platform ['signal'|'whatsapp'|'messenger'], chat_id, chat_name, is_group BOOLEAN, sender_name, owner_user_id, scope, kind ['text'|'voice'], content TEXT, asr_confidence NULL, search_tsv TSVECTOR, sent_at)` — dla wiadomości głosowych `content` to transkrypcja; plik dźwiękowy nie jest przechowywany (F25).
* `household_lexicon` — słownik domu (F26, pkt 3.3.C): `(term_id PK, term, kind ['person'|'device'|'area'|'product'|'place'|'other'], forms TEXT[], sounds_like TEXT[], source ['persons'|'ha'|'receipts'|'calendar'|'manual'|'correction'], scope, owner_id, weight, updated_at)`.
* `ptt_devices` — telefony z „naciśnij i mów” (F23): `(device_id PK, person_id FK, name, key_ref, created_at, last_used_at, revoked BOOLEAN)`; klucze są sekretami poza repozytorium.
* `message_digests` (dane zsyntetyzowane dla narzędzi): `(digest_id PK, platform, chat_id, chat_name, owner_user_id, scope, period_from, period_to, summary TEXT, facts JSONB, from_untrusted BOOLEAN, created_at)`.
* `calendar_sources`: `(source_id PK, owner_id, kind ['private'|'household'|'work_busy'], scope, provider ['google'], method ['events'|'freebusy'], google_calendar_id, oauth_secret_ref, sync_interval)`.
* `calendar_events`: `(event_id PK, source_id FK, starts_at, ends_at, status ['busy'|'tentative'|'free'], title, location, notes, attendees JSONB, flags TEXT[])`. Dla źródeł `work_busy` kolumny `title`, `location`, `notes` i `attendees` są zawsze puste: pilnuje tego filtr przy imporcie i ograniczenie w bazie (wyzwalacz).
* `egress_log`: `(id, ts, destination ['gemini'|'elevenlabs'|'push'], model, purpose, bytes, tokens_in, tokens_out, blocked BOOLEAN, block_reason)` — bez treści, 90 dni.
* `gemini_usage`: `(day, model, model_version, purpose, requests, tokens_in, tokens_out, fallbacks, cost_est)`.
* `actions_log` — dziennik akcji zmieniających stan (HA, wiadomości): `(id, ts, requester_person_id, channel, tool, params_redacted JSONB, result, blocked BOOLEAN)`, 90 dni.
* **Agenci** (pkt 3.3.M):
  * `agent_runs`: `(run_id PK, agent, parent_run_id NULL, trigger ['schedule'|'event'|'manual'|'subagent'], started_at, finished_at, status, tool_calls, tokens_local, tokens_cloud, notifications, error)` — bez treści, 90 dni;
  * `notifications`: `(id PK, ts, source, severity ['info'|'normal'|'urgent'], recipient_person_id, channel, dedup_key, status ['queued'|'sent'|'digest'|'suppressed'], sent_at)` — kolejka i dziennik brokera powiadomień; treść jest usuwana po wysłaniu.
* **Wydatki i zakupy** (pkt 1.13, [DESIGN-wydatki.md](DESIGN-wydatki.md)). Zakres (`scope`) i właściciel (`owner_id`) działają jak w `memory_l3`; filtry zakresu są w zapytaniach narzędzi (pkt 4.3).
  * `expense_documents`: `(doc_id PK, owner_id, source ['signal'|'lidl_plus'|'email'], kind ['photo'|'pdf'|'json'|'email'], sender_domain, sender_verified BOOLEAN, file_ref, sha256 UNIQUE, received_at, status ['queued'|'parsed'|'needs_review'|'confirmed'|'duplicate'], confidence)` — oryginały tylko w lokalnym magazynie.
  * `merchants`: `(merchant_id PK, nip, name, default_category, ha_zone)`.
  * `receipts`: `(receipt_id PK, doc_id FK, merchant_id FK, purchased_at, total, payment_method, scope, owner_id, flags TEXT[], shared_after, dedup_key UNIQUE)` — `dedup_key` ze sklepu, daty z godziną i sumy. `scope` = `HOUSEHOLD` tylko wtedy, gdy wszystkie pozycje są wspólne; paragon mieszany ma zakres sejfu wysyłającego, a druga osoba widzi wyłącznie jego pozycje wspólne, bez `total` i oryginału. `shared_after` — koniec okna na poprawkę albo chwila potwierdzenia (pkt 1.13).
  * `products`: `(product_id PK, name, product_group, default_category, unit, aliases TEXT[], track_stock BOOLEAN, priority)`.
  * `receipt_items`: `(item_id PK, receipt_id FK, raw_name, product_id FK NULL, quantity, unit_price, discount, amount, vat_rate, category, scope)`.
  * `expenses`: `(expense_id PK, receipt_id FK NULL, spent_at, amount, category, scope, owner_id, flags TEXT[] ['GIFT'|'HIDE_FROM_CHILDREN'], gift_for NULL, shared_after, source ['receipt'|'invoice'|'voice'], note)` — rejestr: paragony rozłożone na kategorie, faktury i wpisy głosowe.
  * `bills`: `(bill_id PK, doc_id FK, supplier, kind ['invoice'|'forecast'|'settlement'|'charge_notice'], period_from, period_to, amount, due_date, bank_account, payment ['manual'|'direct_debit'|'standing_order'], paid_at, scope, owner_id)` — faktury, faktury prognozowe, rozliczenia i naliczenia wspólnoty; `bank_account` porównywany z poprzednimi rachunkami dostawcy (ostrzeżenie przed fałszywą fakturą).
  * `utility_tariffs`: `(tariff_id PK, utility ['power'|'gas'|'water'|'housing'], component, unit, price_net, vat_rate, tariff_zone, valid_from, valid_to, source_doc_id)`.
  * `utility_periods`: `(period_id PK, utility, period_from, period_to, usage, usage_by_zone JSONB, estimated_cost, billed_cost, paid_advances, bill_id FK)` — `usage_by_zone` dla stref G13 (godziny stref w konfiguracji), `paid_advances` do prognozy rozliczenia.
  * `vehicles`: `(vehicle_id PK, name, fuel_type, ha_entity NULL)`; `vehicle_log`: `(entry_id PK, vehicle_id FK, ts, kind ['fuel'|'service'|'inspection'|'insurance'|'tires'], odometer_km, liters, amount, receipt_id FK NULL, note)`.
  * `shopping_suggestions`: `(id PK, product_id FK, suggested_at, expected_out_at, interval_days, status ['suggested'|'accepted'|'dismissed'|'bought'], feedback)`.
  * `gift_ideas`: `(idea_id PK, giver_id, recipient_person_id, idea TEXT, context TEXT, source ['conversation'|'messenger'|'manual'], giver_present BOOLEAN, noted_at, price_hint, status ['new'|'shortlisted'|'bought'|'dismissed'], scope, flags TEXT[], hidden_from TEXT[])` — `context` to synteza sytuacji, bez dosłownych cytatów; gdy kupującego przy rozmowie nie było (`giver_present = false`), widzi on tylko `idea`; pomysły dla małżonka mają zakres sejfu kupującego, dla Romka — `HOUSEHOLD` z `HIDE_FROM_CHILDREN`.

### 4.3. Kontrakty narzędziowe dla `Gemini` (`Function Calling`)

Dostępność narzędzi zależy od kanału odpowiedzi (pkt 1.2): na kanale publicznym od trybu i nakładek, na kanale prywatnym od tego, kto pyta. Pytający potwierdzony tylko głosem ma dostęp wyłącznie do `ha_mcp_call` (U2). Pytający z dostępem podstawowym (pkt 1.6) — tylko `ha_mcp_call` w zakresie prostych poleceń domowych (bez zamka i alarmu) i odpowiedzi z wiedzy ogólnej, bez kontekstu domu. Filtry zakresu są w kodzie narzędzi (zapytania SQL), nie w prompcie.

| Narzędzie | Parametry | Kanał publiczny | Kanał prywatny | Polityka (`SafetyPolicy`) |
| :--- | :--- | :--- | :--- | :--- |
| `ha_mcp_call` | `domain`, `service`, `entity_id`, `data` | każdy tryb, w którym można wywołać Alfreda | tak | biała lista usług i encji, zakresy wartości i twarde blokady (niżej) |
| `get_presence` | `zone` (opcjonalnie) | wszystkie tryby oprócz `STRANGERS` | tak | dane z HPS-u; tylko strefy i czynności; pozycje $(x, y)$ nigdy nie trafiają do Gemini |
| `search_memory_l3` | `query`, `limit=5` | `SOLO_*`: `HOUSEHOLD` i sejf właściciela; `FAMILY`: `HOUSEHOLD`; `RELATIVES`: flaga `RELATIVES`; `CARETAKER`: flaga `CARETAKER` (i `RELATIVES`, gdy opiekunem jest rodzina); `GUESTS`: tylko fakty, których `known_to` obejmuje wszystkich obecnych (U13); `STRANGERS`: niedostępne. Zawsze z uwzględnieniem `known_to` i `hidden_from`; nakładka `CHILDREN_PRESENT` odfiltrowuje `HIDE_FROM_CHILDREN` | `HOUSEHOLD` i sejf pytającego | każdy odczyt sejfu trafia do `vault_access_log` |
| `save_memory` | `text`, `scope_hint ['self'\|'household']` | jak `search_memory_l3` | tak | domyślnie sejf mówiącego; `household` tylko na wyraźne *„zapamiętaj dla nas”* (U13) |
| `search_message_digests` | `query`, `platform`, `chat_name`, `days_back=7` | `SOLO_*`: streszczenia właściciela; `FAMILY`: tylko `HOUSEHOLD`; pozostałe tryby: niedostępne | streszczenia pytającego i `HOUSEHOLD` | wyłącznie `message_digests`, nigdy surowa treść; streszczenia z `from_untrusted` trafiają do bloku danych niezaufanych (pkt 3.2, krok 5) |
| `get_calendar_events` | `calendar ['household'\|'private'\|'work_busy']`, `owner`, `date_from`, `date_to` | `household`: według trybu (w `GUESTS` tylko wydarzenia wspólne z obecnymi gośćmi, w `STRANGERS` niedostępne); `private`: tylko w `SOLO_<właściciel>`; `work_busy`: `SOLO_*`, `FAMILY` | `household` oraz własne `private` i `work_busy` | `work_busy` zwraca tylko `{starts_at, ends_at}` |
| `send_signal_message` | `recipient ['przemek'\|'marta']`, `text`, `confirmed` | `SOLO_*`, `FAMILY` | tak | tylko z konta Alfreda i tylko do domowników; wiadomość do drugiego domownika po potwierdzeniu treści przez proszącego; z kont domowników nic nie wysyła (pkt 1.5) |
| `manage_person` | `action ['register'\|'update'\|'set_category'\|'forget']`, `entity_id`, `name`, `category`, `is_child`, `relation`, `voice_access ['none'\|'basic']` | każdy tryb, w którym można wywołać Alfreda | tak | wywołuje tylko Przemek lub Marta; rejestrację osoby (wektory twarzy, głosu i wyglądu śladu), kategorię i usunięcie biometrii (`forget`) wykonuje HPS przez swój rejestr tożsamości (pkt 3.3.L); Alfred generuje formy imienia (do poprawienia) i zapisuje dostęp głosowy — `voice_access` nadaje lub odbiera dostęp podstawowy |
| `get_utility_meters` | `meter_type ['power_3phase'\|'gas'\|'water'\|'all']` | `SOLO_*`, `FAMILY` | tak | odczyt liczników z HA |
| `query_expenses` | `period`, `category`, `merchant`, `group_by` | `SOLO_*`: wspólne i właściciela; `FAMILY`: wspólne; pozostałe tryby: niedostępne | wspólne i pytającego | tylko sumy i pozycje, nigdy zdjęcia; przy dzieciach bez `HIDE_FROM_CHILDREN`; odczyt wydatków z sejfu trafia do `vault_access_log`; wpisy z sejfu innej osoby i cudze wpisy przed `shared_after` są pomijane bez śladu — także w sumach, liczbie paragonów, listach sklepów i historii cen (pkt 1.13) |
| `log_expense` | `amount`, `category`, `merchant`, `date`, `scope_hint ['self'\|'household']`, `gift_for`, `note` | `SOLO_*`, `FAMILY` | tak | zakres według kategorii (pkt 1.13); przy niepewności sejf mówiącego; `gift_for` = małżonek → sejf kupującego z flagą `GIFT` i potwierdzenie tylko dżinglem albo kanałem prywatnym; `gift_for` = Romek → `HOUSEHOLD` z `HIDE_FROM_CHILDREN` |
| `get_bills` | `status ['due'\|'all']`, `period` | `SOLO_*`: wspólne i właściciela; `FAMILY`: wspólne; pozostałe tryby: niedostępne | wspólne i pytającego | kwoty, terminy i stan płatności, bez numerów kont |
| `mark_bill_paid` | `bill_id`, `payment ['manual'\|'direct_debit'\|'standing_order']` | `SOLO_*`, `FAMILY` | tak | tylko rachunki widoczne dla pytającego; zamyka przypomnienia |
| `get_utility_costs` | `utility ['power'\|'gas'\|'water'\|'housing'\|'all']`, `period` | `SOLO_*`, `FAMILY` | tak | szacunek, prognoza i porównanie z fakturą |
| `log_fuel` | `vehicle`, `liters`, `amount`, `odometer_km`, `station` | `SOLO_*`, `FAMILY` | tak | — |
| `get_vehicle_stats` | `vehicle`, `period` | `SOLO_*`, `FAMILY` | tak | spalanie, koszt na kilometr, terminy serwisów |
| `get_shopping_list` | `include_suggestions` | `SOLO_*`, `FAMILY`, `RELATIVES` | tak | pozycje wspólne, na kanale publicznym bez kategorii „zdrowie”; pozycje prywatne tylko na kanale prywatnym właściciela |
| `update_shopping_list` | `action ['add'\|'remove'\|'done'\|'dismiss']`, `item`, `private` | każdy tryb, w którym można wywołać Alfreda | tak | tylko `todo.lista_zakupow` albo sejf mówiącego (`private`); odrzucenie sugestii uczy statystykę |
| `get_gift_ideas` | `recipient`, `occasion` | pomysły dla małżonka: tylko `SOLO_<kupujący>`; dla Romka: `SOLO_*` i `FAMILY` bez nakładki `CHILDREN_PRESENT` | własne i wspólne | nigdy z sejfu obdarowywanej osoby; z rozmów bez kupującego (`giver_present = false`) tylko treść pomysłu; odczyt trafia do `vault_access_log` |
| `save_gift_idea` | `recipient`, `idea` | `SOLO_*`, `FAMILY` | tak | zapis w sejfie mówiącego (dla Romka — wspólny z `HIDE_FROM_CHILDREN`); potwierdzenie tylko dżinglem albo kanałem prywatnym |
| wyszukiwarka (wbudowane *grounding* Gemini) | — | wszystkie tryby | tak | zapytanie powstaje z danych zsyntetyzowanych; wyniki to dane niezaufane |

**Twarde blokady `ha_mcp_call`** (zawsze `SecurityViolationError`, pkt 1.4, U19):
* rozbrojenie alarmu (`alarm_control_panel.alarm_disarm`), wyłączanie wejść alarmowych z dozoru, zmiana kodów i każdy inny zapis do rejestrów alarmu w PLC poza uzbrojeniem;
* otwarcie lub odryglowanie zamka Nuki (`lock.unlock`, `lock.open`);
* otwieranie drzwi klatki lub bramy przez domofon (encje domofonu nie są na białej liście Alfreda);
* wyłączanie kamer, nagrywania, syren, czujników (także mmWave, dymu i zalania) i automatyzacji;
* wartości spoza zakresów z pkt 1.4 (klimatyzacja) i zbyt częste zmiany; zmiana nastaw ogrzewania, CWU, zaworów podłogówki i grzałki w łazience (Alfred może tylko włączyć albo wyłączyć tryb `HOLIDAY`);
* ruch windy projektora, gdy projektor jest włączony albo stygnie.

---

## 5. Plan Wdrożenia (Kolejność prac dla Agenta Budującego)

Kolejność etapów ustalił Przemek (16.12): najpierw wiedza o tym, kto jest w domu, potem głos, potem pamięć, a na końcu opis zachowań. Każdy etap kończy się działającym systemem, którego można używać i który można zmierzyć. Testy scenariuszy prywatności powstają od pierwszego modułu i rosną z każdym etapem (pkt 1.9); po każdym etapie — testy odbiorcze (moduł 19). Funkcje F* przypisane do etapów — pkt 1.12.

**Język repozytorium** (decyzja Przemka z 22.12): kod po angielsku — nazwy zmiennych, funkcji, plików i katalogów z kodem, klucze danych, komentarze i komunikaty programów. Po polsku zostaje dokumentacja (`DESIGN*.md`, `docs/`, pliki README) i wszystko, co czytają domownicy albo model: prompty, persona, treści zadań testowych, etykiety interfejsu i powiadomienia. Bez zmian zostają też nazwy już zapisane na dyskach maszyn (np. pliki modeli, `/srv/models/bielik/zrodla`) i identyfikatory widoczne w adresach stron albo w Home Assistant.

**Etap 0 — przygotowanie (bez chmury)**

1. **Moduł 1: Infrastruktura i pomiary.**
   * Newton: jedna maszyna (`VM-AI-Context`, VM 107) na obu gniazdach — HPS i usługi Alfreda na gnieździe 1 (osobne rdzenie, pamięć i reguły zapory), modele na gnieździe 2, każdy vCPU przypięty skryptem (pkt 3.3.A, 3.3.L, [docs/newton-przygotowanie.md](docs/newton-przygotowanie.md)); usługi w kontenerach Docker Compose ([deploy/alfred-vm](deploy/alfred-vm/README.md); pierwsze: model ciągły z czatem w przeglądarce i model nocny); bez karty graficznej (pkt 3.3.A); PostgreSQL; Redis z osobną instancją L1 bez zapisu na dysk; model w tle przypięty do gniazda 2.
   * Sieć i bezpieczeństwo: VLAN-y, lista dozwolonych adresów, na razie bez szyfrowania dysków (pkt 3.3.G), sekrety, kopie zapasowe (krzyżowo QNAP ↔ Newton).
   * Galileo: kontenery LXC z `signal-cli-rest-api` (konto Alfreda i archiwizacja konta Przemka), mostki WhatsApp i Messenger (tylko odczyt), `cron`.
   * Podstawowa samokontrola (F17).
   * Pomiary bazowe: szybkość modelu ciągłego i nocnego na CPU z przypisaniem NUMA oraz przepustowość pamięci obu węzłów ([docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3), porównanie modeli rozpoznawania mowy na archiwalnych nagraniach z QNAP-a (sekcja 6 pkt 19), czas do pierwszego tokenu Gemini i pierwszego dźwięku ElevenLabs, opóźnienie VPN, liczba klatek na sekundę rozpoznawania osób na CPU.
2. **Moduł 2: Profile osób, polityki i konfiguracja.**
   * Tabele `persons` (formy imion, rodzaj gramatyczny, dostęp głosowy `voice_access`) i `vault_access_log` (sejfy to fakty L3 z zakresem `PRIVATE`, na razie bez szyfrowania); rejestr tożsamości i biometria — w HPS-ie (moduł 4).
   * Konfiguracja mieszkania: strefy, węzły, czujniki, kot, robot — w tych samych współrzędnych co plan mieszkania ([docs/plan](docs/plan/)).
   * `SafetyPolicy` (biała lista HA, zakresy wartości, twarde blokady) oraz `egress_guard` z `egress_log` — gotowe, zanim cokolwiek trafi do chmury.
   * Rejestracja twarzy i głosu Przemka i Marty w HPS-ie (U1).
3. **Moduł 3: Pilne alarmy w Home Assistant (F1).** Czujnik dymu i czujniki zalania: automatyzacje w HA, niezależne od Alfreda — powiadomienia krytyczne i miganie lamp. Komunikaty głosowe dochodzą w etapie 2.

**Etap 1 — HPS: śledzenie i identyfikacja osób, podgląd na żywo na planie (niezależnie od Alfreda)**

Etap 1 buduje HPS jako samodzielny system ([DESIGN-hps.md](DESIGN-hps.md)); Alfred dochodzi od etapu 2 jako jego odbiorca.

4. **Moduł 4: HPS i tożsamość.**
   * Ciągłe ślady dają czujniki mmWave. Kamery (Reolink w salonie, Tapo w pokoju Romka, Dahua przy drzwiach, tablet od wewnątrz) dostarczają pojedyncze klatki co kilka sekund, częściej po zdarzeniach: wejściu, minięciu się osób, zasłonięciu.
   * Kalibracja Reolinka (siatka punktów na podłodze), twarze, sylwetka i wygląd (YOLO-Pose, wektor wyglądu), *sticky identity* z ponowną identyfikacją okresową i po zdarzeniach (pkt 1.6).
   * Nuki i telefony jako dodatkowe źródła (U10), bilans osób, kot i robot.
5. **Moduł 5: Czujniki mmWave.**
   * Pilotaż: Everything Presence Pro na M1 i M2 (szkło) oraz czujnik w łazience (M4): strefy i wykluczenia.
   * Zakup i montaż pozostałych czujników, łączenie śladów z kamerą.
   * Alert z M1 przy uzbrojonym alarmie.
6. **Moduł 6: Klasa obecności, alerty i podgląd na planie.**
   * Klasa obecności w HPS-ie (wartości jak tryby z pkt 1.2) i alerty przez automatyzacje w Home Assistant: `INTRUSION`, człowiek w sypialni przy uzbrojonym alarmie; symulator śledzonych osób do testów.
   * Status HPS-u w MQTT i Home Assistant: `hps/online`, klasa obecności, pomieszczenia domowników i zdrowie; status Alfreda (pkt 3.3.K) — od etapu 2.
   * Podgląd na żywo w interaktywnym planie mieszkania ([docs/plan/interactive](docs/plan/interactive/index.html)): warstwa z osobami (położenie, tożsamość i jej pewność, ostatnie potwierdzenie, kot i robot) oraz bieżąca klasa obecności. Dane z HPS-u przez lokalne połączenie WebSocket, tylko dla Przemka i Marty, w sieci domowej albo przez VPN; ślady to dane `STRICT_LOCAL`.
   * Kryteria odbioru: zamiana tożsamości po minięciu się wykryta i poprawiona w ≤ 10 s (pkt 1.9); bilans osób zgodny przez tydzień; kot i robot nie zmieniają klasy obecności.

**Etap 2 — interfejs głosowy: polecenia HA i wiedza ogólna**

7. **Moduł 7: Węzły audio i bramka.**
   * Węzły: Raspberry Pi przy stole, Brix z XVF3800 i sygnałem z Denona przy RTV, Wyse w biurze, satelity ESPHome w aneksie i sypialni, tablet oraz mikrofony kamer Reolink i Tapo (pkt 3.3.C).
   * `audio_gateway`: VAD i Smart Turn, słowo „Alfred” (własny model), arbitraż; zamiana poleceń na tekst na CPU (Parakeet w `sherpa-onnx`). W tym etapie bez ciągłej transkrypcji — na tekst zamieniane jest tylko polecenie po słowie „Alfred”.
   * Wektor głosu (CAM++ albo ECAPA-TDNN) dopasowywany przez HPS, odrzucanie głosu Alfreda i TV.
   * Status mowy, sesji i nasłuchu w strefach (pkt 3.3.K).
8. **Moduł 8: Bramka tożsamości i szybka ścieżka lokalna.**
   * Weryfikacja mówcy z dwoma poziomami pewności (U2), lista osób uprawnionych z dostępem pełnym i podstawowym (pkt 1.6), sygnał „słucham” tylko przy osobach z listy.
   * Rozpoznanie polecenia bez modelu językowego (gramatyki zdań HA z lematyzacją, dopasowanie nazw, router na osadzeniach), intencje HA po polsku, dżingiel, wtrącenia; ciche godziny i sen Romka (F4).
   * Przycisk trybu rozmowy na biurku: w trakcie wideorozmowy Alfred nie mówi w biurze ani w sypialni.
   * Słownik domu z autopoprawkami w poleceniach (F26): imiona z rejestru tożsamości i formy imion z profili osób, aliasy encji HA.
   * „Naciśnij i mów” na iPhonie (F23) — najprostsze wejście głosowe, które może działać przed węzłami audio.
9. **Moduł 9: Gemini (wiedza ogólna) i odpowiedź.**
   * Router Gemini: modele, poziomy, limity, model zastępczy, budżet, przypięte wersje, testy regresji (także odmiana imion).
   * Pętla narzędziowa tylko z HA MCP (przez `SafetyPolicy`) i odpowiedzi z wiedzy ogólnej — bez kontekstu domu, pamięci i wiadomości.
   * Strumieniowanie do ElevenLabs Flash v2.5, Piper jako zapas, `[CHIME_CONFIRM]`, kontrola tuż przed wypowiedzeniem; minutniki i komunikaty w pomieszczeniu adresata (F11); komunikaty F1 na węzłach audio.

**Etap 3 — ciągła transkrypcja i pamięć (L1, L2, L3)**

10. **Moduł 10: Ciągła transkrypcja i L1.**
    * Warunek włączenia: minimum dla gości (U17) — wskaźnik nasłuchu w statusie Alfreda (pkt 3.3.K), informacja dla gości, tryb prywatny — oraz polecenia prywatności (F16): *„tryb prywatny”*, *„zapomnij ostatnie 5 minut”*, *„tego nie zapisuj”*.
    * Transkrypcja rozmów na CPU (Parakeet, drugie przejście Canary — [docs/transkrypcja.md](docs/transkrypcja.md)), jedna transkrypcja na wypowiedź mimo kilku węzłów, przypisanie mówcy (głos i HPS), L1 tylko w RAM.
    * Salon, biuro, sypialnia i pokój Romka; łazienka bez mikrofonów (pkt 1.1).
    * Słownik domu także w transkrypcji rozmów (F26).
    * Tryb rozmowy zdalnej (pkt 1.10): `call_detector`, lokalne wykrywanie słowa na Wyse, usuwanie ostatnich ~60 s z L1/L2, nakładka `REMOTE_AUDIENCE`. Testy: żaden fragment rozmowy nie trafia do L1, L2 ani L3.
11. **Moduł 11: Model ciągły, model nocny, L2, L3 i graf wiedzy.**
    * L2 na bieżąco (model ciągły), klasyfikacja faktów z `known_to` i `hidden_from` (U13), przenoszenie ustaleń do L3 po potwierdzeniu (U16), sejfy, polskie wyszukiwanie.
    * Model nocny: L2 → L3, dziennik dnia, graf wiedzy w PostgreSQL z wyszukiwaniem GraphRAG (pkt 3.3.B); głęboka przebudowa co miesiąc jako zadanie wznawiane.
    * Dostęp głosowy do L1–L3 tylko dla Przemka i Marty.

**Etap 4 — pełna funkcjonalność**

12. **Moduł 12: Kontekst i rozumienie.**
    * `context:snapshot` (tło) i `brain_loader` według kanału; mediator (U6), dygresje (U7), fact-check, wyzwalacze Wingmana etapami (U18), ochrona przed wstrzykiwaniem poleceń (U20).
    * `---SIGNAL---` (rozmowa z Alfredem na Signalu), router powiadomień `notify_wingman`, odpowiedzi po wyczerpaniu limitów Gemini.
    * Szkielet agentów i subagentów z brokerem powiadomień (pkt 3.3.M); `notify_wingman` korzysta z brokera. Konkretne agenty Przemek dodaje w trakcie pracy systemu.
13. **Moduł 13: Wiadomości i kalendarze.**
    * Rozmowa z Alfredem na Signalu (F13) z notatkami głosowymi (F24), archiwum Signal, WhatsApp i Messenger z monitorowaniem mostków (U22) i rozpoznawaniem wiadomości głosowych (F25), `message_digests`, grupy przedszkolne i rodzinne (F7).
    * Konektory Google Calendar (w tym zajętość z kalendarza służbowego).
    * Poranny briefing (F6), pamięć ustaleń (F8), dziennik zdrowia Romka (F3).
14. **Moduł 14: Wydatki, media i zakupy** ([DESIGN-wydatki.md](DESIGN-wydatki.md)).
    * Paragony z Signala (zdjęcia, PDF, JSON z Moja Biedronka): kolejka dokumentów, odczyt modelem w tle, kontrola sum i duplikatów, kategorie i zakresy, prezenty w sejfie, potwierdzenia i poprawki (F18).
    * Poczta: skrzynka Alfreda z regułami przekazywania, faktury, naliczenia i rozliczenia wspólnoty, zamówienia z Allegro i Amazona, terminy płatności i zestawienia przelewów, ostrzeżenia przed fałszywymi fakturami (F18).
    * Koszty mediów: strefy G13, gaz, woda i opłaty dla wspólnoty, prognozy rozliczeń, raport miesięczny (F19).
    * Lista zakupów w HA, sugestie i ostrzeżenia o zapasach, dopisywanie głosem (F21).
    * Na końcu etapu: automatyczny import z Lidl Plus (oba konta), auta (F20), pomysły na prezenty (F22, po zgodzie Marty), ostrzeżenia o nietypowych kosztach, podpowiedzi G13.
15. **Moduł 15: Tablet.** Widok osobisty z rozpoznawaniem żywej osoby (U15), informacja dla gości (U17), przypomnienia zależne od sytuacji (F9), nietypowe zużycie (F2), reszta panelu prywatności (F16) i raport stanu (F17), propozycje uzbrojenia alarmu.
16. **Moduł 16: Domofon i dzwonek (F12).** Moduł ESPHome w unifonie (wykrywanie wywołania, otwieranie drzwi klatki przez domownika z aplikacji HA), komunikaty Alfreda i powiadomienia ze zdjęciem z Dahua; dzwonek przy drzwiach mieszkania — po decyzji. Szczegóły: [DESIGN-domofon.md](DESIGN-domofon.md).

**Etap 5 — transkrypcja z kontekstem mówcy**

17. **Moduł 17: Gdzie jest i co robi mówca.**
    * Każda wypowiedź w L1 dostaje opis ze stanu HPS-u: pomieszczenie i strefę (*„przy stole”*, *„przy płycie”*, *„na narożniku”*) oraz czynność z pozy (siedzi, stoi, gotuje, je, leży), np. *„[Marta, aneks, przy płycie] Zaraz będzie obiad”*.
    * L2 i odpowiedzi lepiej rozumieją, kto mówi do kogo i czego dotyczy wypowiedź.
    * W łazience tylko strefa. Opis powstaje lokalnie i jest `STRICT_LOCAL`; do chmury trafia najwyżej w danych zsyntetyzowanych.

**Etap 6 — zdarzenia niewerbalne w zapisie**

18. **Moduł 18: Dziennik zdarzeń.**
    * Do L1 i L2 trafiają też zdarzenia bez mowy, np. *„Przemek wchodzi do biura”*, przyjście i wyjście gości, otwarcie drzwi balkonowych, włączenie telewizora, gotowanie.
    * Zdarzenia są scalane (bez zapisu każdego kroku) i podlegają tym samym zasadom co L1 i L2: tryb prywatny, retencja, z łazienki tylko „zajęta / wolna”, bez historii pojedynczych wizyt.
    * Pozwala to odpowiadać na pytania typu *„kiedy Romek zasnął?”* i rozszerza przypomnienia zależne od sytuacji (F9).

**Po każdym etapie — testy odbiorcze**

19. **Moduł 19: Testy.**
    * Scenariusze prywatności dla funkcji danego etapu: tryby, kanały, dzieci, rozmowy zdalne, tryb prywatny, gość lub TV mówiące „Alfred”, osoba z dostępem podstawowym, nagranie głosu domownika, sąsiad na korytarzu, kot sam w domu, robot w trakcie sprzątania, zmiana trybu w trakcie odpowiedzi, wydatki prywatne i lista zakupów przy gościach.
    * Pomiary opóźnień według pkt 1.9 i obciążenie przy 12 osobach.

**Pierwsza wersja (MVP):** etapy 0–2. HPS wie, kto jest w domu, i pokazuje to na planie; Alfred wykonuje polecenia głosowe, odpowiada z wiedzy ogólnej i ostrzega przed dymem i zalaniem.

**Po etapie 4:** archiwum dokumentów (F10), szept Alfreda (F14), naturalna rozmowa (U9).

---

## 6. Otwarte kwestie

| Nr | Temat | Do ustalenia | Gdzie |
| :--- | :--- | :--- | :--- |
| 1 | Mikrofony | modele Echo (wejście liniowe, Bluetooth) i czy Brix ma Bluetooth; satelita w kuchni na blacie czy na szafkach; test usuwania echa z sygnałem z kanału centralnego Denona | pkt 3.3.C, [docs/mikrofony.md](docs/mikrofony.md) |
| 2 | Czujniki mmWave | zatwierdzenie modelu i wariantu (zalecany albo oszczędny); kabel sieciowy (PoE) albo gniazdko w miejscach montażu i czy switch w schowku ma PoE (sufit podwieszany g-k ułatwia poprowadzenie kabli) | pkt 2.2, [docs/czujniki-mmwave.md](docs/czujniki-mmwave.md) |
| 3 | GPU | najpierw wszystko na CPU z przypisaniem NUMA, karta graficzna dopiero po pomiarach według kryteriów ([docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 4); zakup odkładany do spadku cen; Newton nie ma dziś karty graficznej (20.12) — wszystko na CPU; sprawdzić obciążenie. Kryterium: szybkość dla Alfreda na złotówkę, prąd bez znaczenia ([docs/gpu.md](docs/gpu.md), rozdz. 0h). Propozycja: używana RTX 3060 12 GB (ok. 1300 zł — tania, więc można ją kupić wcześniej; decyzja Przemka), druga taka sama później (razem 24 GB — cały główny model na GPU); alternatywa: używana RTX 3090 24 GB (ok. 6000 zł) — najszybsza w rozsądnej cenie, ale gorszy stosunek ceny do szybkości. Odpadają: Tesla V100 32 GB (ok. 5500 zł) i V100 16 GB (droższa od 3060, chłodzenie do dorobienia, koniec wsparcia w 2028 r.), RTX 5060 Ti, Radeon AI PRO R9700 (ok. 10–11 tys. zł; bez CUDA), Intel Arc B580 (Newton nie ma Resizable BAR), P40 (wolne wczytywanie promptu); A100 40 GB albo Quadro RTX 8000 48 GB — tylko przy większym budżecie; RTX 2080 Ti 22 GB (przeróbka pamięci) — dobry stosunek, ale ryzyko. Szacunki do potwierdzenia pomiarem (`llama-bench`); Titan Z najwyżej jako darmowy test | pkt 3.3.A, [docs/gpu.md](docs/gpu.md) |
| 4 | Czujniki bezpieczeństwa | czujniki czadu i gazu do kotłowni (może później) | pkt 2.2, 1.12 |
| 5 | Kot i robot | miejsca kota (kuweta, miski, legowisko); stacja dokująca robota; czy integracja HA podaje pozycję robota | pkt 1.6, 3.2 krok 1 |
| 6 | Nagrania z kamer | retencja (propozycja: Reolink i Tapo 7 dni, Dahua 72 h); maska prywatności Dahua; czy chmura producentów jest wyłączona | pkt 1.9 |
| 7 | Kalendarze | zakres zajętości służbowej; zgoda na użycie zajętości z kalendarzy prywatnych do wspólnego planowania | pkt 1.11 |
| 8 | Sejf Marty (U14) | zgoda Marty na model: sejf w bazie, na razie bez szyfrowania, z dziennikiem dostępów (administratorem jest tylko Przemek); szyfrowanie — ewentualnie później; potwierdzenie zgody Marty na pomysły na prezenty z rozmów pod nieobecność kupującego (Przemek: tak, pkt 1.13) | pkt 1.2, 3.3.B |
| 9 | Signal (U21) | numer telefonu dla konta Alfreda | pkt 1.5 |
| 10 | Szyfrowanie i kopie maszyn | **rozstrzygnięte 20.12:** bez szyfrowania — `rpool` nie jest szyfrowany, a maszyna Alfreda z HPS-em też na razie nie (szyfrowanie można dodać później). Kopie: udział `newton-backups` jest na VM TrueNAS, a cała pula `rpool` ma kopię na TrueNAS (Przemek, 20.12) — awaria dysku NVMe oznacza odtworzenie. Zostaje: retencja repliki `rpool` na TrueNAS (też najwyżej 30 dni dla danych maszyny Alfreda). Zadanie kopii VM 107: co tydzień, 4 ostatnie kopie; obecne zadanie obejmuje tylko maszyny 100–102 (pkt 3.3.G) | pkt 1.9, 3.3.G |
| 11 | Domofon i dzwonek | przycisk dzwonka przy drzwiach: nazwa encji i co ma robić (decyzja odłożona); czy rozmowy z gościem z telefonu (acoGO!, chmura ACO) | pkt 3.3.I, [DESIGN-domofon.md](DESIGN-domofon.md) |
| 12 | Modele Gemini | plan Google AI Ultra nie obejmuje wywołań z własnych programów: jak rozliczać Gemini API (klucz z płatnym rozliczeniem albo projekt Google Cloud) — decyzja odłożona; które modele i poziomy są dostępne w API (Neon, Carbon, Hydrogen; `xhigh`) | pkt 1.7 |
| 13 | Opis w pkt 2.1 | GPU poprawione 20.12 (Newton nie ma karty), a śledzenie i biometria są znów w `VM-AI-Context` (HPS w tej samej maszynie); zostały rola Galileo (briefingi i zadania wsadowe) i `whisper.cpp` w opisie maszyny — pkt 3.3.A je zastępuje; czy poprawić też 2.1 | pkt 2.1 |
| 14 | Pozycje urządzeń | zmywarka, czujniki temperatury w łazience i schowku, gniazdko Aqara grzałki grzejnika | pkt 2.2 |
| 15 | Wydatki i zakupy | integracja wodomierza (model, klucz AES — gdy Przemek będzie ją robił) | pkt 1.13, [DESIGN-wydatki.md](DESIGN-wydatki.md) |
| 16 | Plany | potwierdzenie: pętle frezowane to F–H (w wiadomości „E, F, G”, ale E jest wśród tradycyjnych A–E); zawiasy drzwi wejściowych po prawej stronie, patrząc od mieszkania (zamek, Nuki i dzwonek od strony szafy) | pkt 2.2 |
| 17 | Mikrofony kamer | jakość dźwięku z Reolinka i Tapo do poleceń i transkrypcji (pasmo, opóźnienie RTSP, echo) — test w etapie 0 i 2 | pkt 3.3.C, 5 |
| 18 | Modele lokalne | **model ciągły:** porównanie na polskim zestawie testowym (przyrosty L2, streszczenia wiadomości, porządkowanie notatek, odmiana imion, poprawny JSON, wywołania narzędzi) i `llama-bench` na gnieździe 2: Bocian S 1.0 (propozycja z 20.12), Qwen3.5-35B-A3B, Gemma 4 26B-A4B, Bielik 11B v3.2 (także z dekodowaniem spekulatywnym DFlash — modele szkicujące SpeakLeash, `--spec-type draft-dflash`; na CPU szac. generowanie jak u Bociana, wczytywanie promptu wolniejsze); Bielik-Minitron 7B v3.0 (przycięty Bielik 11B v3.0; szac. w Q4_K_M szybkość jak Bocian; także wariant PL-Minitron z polskim tokenizerem); Bielik 30B-A3B, gdy się ukaże; Bielik-One (modele decyzyjne z rozkładem prawdopodobieństw) — kandydat na mały model kaskady, gdy będzie karta graficzna ([docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3); zestaw testów: [bench/llm](bench/llm/README.md) (`llama-bench`, szybkość na serwerze i 16 polskich zadań z kontrolami automatycznymi i oceną na ślepo; Bieliki w Q4_K_M, Q8_0 i własnym IQ3_S); **wynik testu (21.12):** Bocian S IQ3_S — 86/91 kontroli i jedyny z działającymi wywołaniami narzędzi; Minitron Q4_K_M — 72/91, w słowach na sekundę wolniejszy od Bociana (tokenizer), zamiast wywołać narzędzie udaje wykonanie polecenia; Bielik-4.5B Q4_K_M — 68/91, ok. 1,7–1,9 razy szybszy od Bociana, bez narzędzi; żaden model nie ustawił poprawnie „ukryj przed” dla niespodzianki. **Rekomendacja:** Bocian zostaje modelem ciągłym, **w Q4_K_M przepakowanym z IQ3_S — decyzja Przemka z 21.12** (domyślny model w Dockerze; IQ3_S zostaje na VM jako oryginał; generowanie 12,4 zamiast 9,4 tokena/s, prompt 52 zamiast 45, +3,6 GB pamięci; treść odpowiedzi jak w IQ3_S — 86/91 po odczytaniu poprawionego JSON-u, bo raz poprawił się w trakcie odpowiedzi i oddał dwa bloki, więc JSON z gramatyką serwera albo z ostatniego poprawnego bloku), Bielik-4.5B Q4_K_M — kandydat na mały model kaskady, Minitron i własne IQ3_S Bielików odpadają ([docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3); czy Bocian S czyta paragony (obraz) — repozytorium GGUF (20.12) nie ma pliku `mmproj`, a model jest w dwóch plikach (wagi IQ3_S i osadzenia warstwowe `ple-Q4_0`), których `llama.cpp` bez poprawki od autorów nie obsługuje — uruchomienie według karty modelu: poprawka `nvfp4_act_sat.patch` i opcja `--ple`; poprawkę i skrypt przejrzeć, myślenie wyłączone dla modelu ciągłego, zmierzyć też dekodowanie spekulatywne MTP. **Model nocny:** Qwen3.8-27B (propozycja) — jakość porządkowania L3 i czas nocnego przebiegu i głębokiej przebudowy na CPU (Q5, Q6, Q8) | pkt 3.3.A, [docs/optymalizacja.md](docs/optymalizacja.md), [docs/propozycja-v5.md](docs/propozycja-v5.md) |
| 19 | Rozpoznawanie mowy | porównanie Parakeeta, Canary, Cohere Transcribe i whispera na archiwalnych nagraniach z QNAP-a (Reolink i Tapo z dźwiękiem): fragmenty z domownikami, bez gości, wybrane ręcznie przez Przemka (za zgodą Marty), przetwarzane lokalnie poza Alfredem i bez chmury; transkrypcje wzorcowe poprawiane ręcznie; wszystko usuwane po testach. Mikrofony kamer są gorsze niż węzły audio, a w archiwum nie ma poleceń, więc polecenia trzeba nagrać osobno | pkt 1.9, 3.2 krok 2, [docs/transkrypcja.md](docs/transkrypcja.md) |
| 20 | Gdzie działa HPS | cały na Newtonie (dziś — od 20.12 w maszynie Alfreda), rdzeń na Dell Wyse J4105 w mieszkaniu i rozpoznawanie na Newtonie (propozycja) albo cały na Wyse'ie z akceleratorem Coral; ile RAM i jaki dysk ma Wyse; zasilanie awaryjne Wyse'a w biurze | pkt 3.3.L, [DESIGN-hps.md](DESIGN-hps.md) rozdz. 8.1 |
| 21 | Propozycja v5 innego agenta | **rozstrzygnięte 20.12:** L1 → L2 na bieżąco (model ciągły); L2 → L3 i przebudowa bazy wiedzy co noc, głęboka przebudowa co miesiąc (model nocny); graf wiedzy (GraphRAG) w PostgreSQL (pkt 3.3.B); szkielet agentów i subagentów (pkt 3.3.M), konkretne agenty w trakcie pracy systemu; pliki `newton/` i `wyse/` zostają w obecnej strukturze | [docs/propozycja-v5.md](docs/propozycja-v5.md) |
| 22 | Obliczenia na CPU i NUMA | pomiary w etapie 0 — przepustowość pamięci węzła 1 zmierzona 20.12: ok. 64,7 GB/s odczytu, a w VM 107 61,7 GB/s (modele, 14 wątków), 62,1 GB/s (HPS i usługi) i 30,2 GB/s z pamięci drugiego węzła — przypięcie działa, narzut maszyny pomijalny (zostaje skalowanie z liczbą wątków i pomiar Bociana; `llama-bench` Qwen3.8-27B (20.12): generowanie 1,96 tokena/s (Q8_0) i 2,89 (Q4_K_M), wczytywanie promptu 9,0 i 12,0 tokena/s — nocny przebieg szac. 1–3,5 h; Bocian S (z poprawką, 20.12): generowanie 9,2 tokena/s, wczytywanie promptu 45 tokenów/s — podpowiedź Wingmana szac. 15–20 s, na granicy kryterium; najlepsze ustawienie: 14 rdzeni fizycznych, osadzenia na żądanie, bez MTP i bez myślenia; więcej rdzeni przyspiesza wczytywanie promptu, ale prawie nie generowanie (z 10 do 14 wątków: 1,27 i 1,09 razy) — wczytywanie promptu nie zwalnia do 4 tys. tokenów (43–45 tokenów/s), ale bez zapamiętanego prefiksu 2 tys. tokenów to ok. 47 s; kilka zapytań naraz: razem do 17,7 tokena/s, każde wolniej (4 naraz po 4,4), więc tło równolegle, ścieżka krytyczna sama); TrueNAS przeniesiona na węzeł 0, a pozostałe maszyny przypięte przejściowo (20.12); docelowe pule rdzeni po utworzeniu maszyn HPS-u i Alfreda (pkt 3.3.A); karta graficzna dopiero po spełnieniu kryteriów. Liczniki ECC (EDAC) i dziennik zdarzeń BMC (20.12): bez błędów ECC — moduły 32 GB zostają na 2400 MT/s, dalej pod obserwacją samokontroli (F17) | pkt 2.1, 3.3.A, [docs/cpu-numa.md](docs/cpu-numa.md) |
| 23 | Maszyna Alfreda i pule rdzeni | **rozstrzygnięte 20.12:** jedna maszyna (VM 107) na obu węzłach — Alfred i HPS razem; 2 gniazda po 24 vCPU, pamięć 80 + 80 GB przypięta do węzłów, każdy vCPU przypięty skryptem; pule: HPS 2–6, usługi Alfreda 7–13, modele 26–39 (i 10 zapasowych vCPU na 66–75); porównanie z kilkoma maszynami — rozdz. 5 ([docs/newton-przygotowanie.md](docs/newton-przygotowanie.md)). Zostaje: obciążenie windows-server, debian-kruchy, docker i webtop — od niego zależą wielkość ich puli i liczba vCPU | pkt 3.3.A, [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 2 i 6 |
| 24 | Karta graficzna w Newtonie | **rozstrzygnięte 20.12:** Newton nie ma dziś żadnej karty graficznej (Przemek; `lspci` pokazuje tylko grafikę kontrolera BMC) — pkt 2.1 i 3.3.A poprawione, wszystko na CPU | pkt 2.1, 3.3.A |
| 25 | Dysk systemowy Newtona | jedyny dysk NVMe (Netac 1 TB, wspólny dla wszystkich maszyn) przy długim zapisie zwalnia do ok. 33 MB/s, a zapisy synchroniczne czekają w kolejce do 51 s (20.12, pobieranie modeli); zużycie 49%. SMART (21.12): bez ostrzeżeń, zapas komórek 100%, autotest zaliczony, ale 1 nienaprawiony błąd integralności danych, 22 niebezpieczne wyłączenia (dysk bez PLP) i 49% zużycia po 73,8 TB; przepakowanie modelu (22 GB zapisu) zatrzymało Newtona na ok. 17 min, a odczyt prosto z dysku dał 258 MB/s. Do sprawdzenia TRIM (`zpool get autotrim`, `zpool status -t`) i czy błąd dysku trafił w dane (`zpool status -v`, scrub). Propozycja: dwa dyski NVMe klasy serwerowej z ochroną przed utratą zasilania (PLP) w lustrze — szybkie zapisy synchroniczne, stała szybkość przy długim zapisie i odporność na awarię dysku; wymiana zalecana przed przeniesieniem na Newtona baz Alfreda; do decyzji Przemka | pkt 2.1, 3.3.A, [docs/newton-przygotowanie.md](docs/newton-przygotowanie.md) |

---

## 7. Słownik pojęć

* **Newton** — główny serwer w serwerowni na Politechnice; **Galileo** — serwer pomocniczy (pkt 2.1).
* **Kanał publiczny** — głos w mieszkaniu i tablet bez rozpoznanego domownika. Obowiązują na nim ograniczenia trybu mieszkania. **Kanał prywatny** — zegarek, rozmowa 1:1 z Alfredem na Signalu, odpowiedzi na „naciśnij i mów” i tablet z rozpoznaną twarzą domownika (pkt 1.2).
* **Status Alfreda** — neutralny stan pracy Alfreda (tryb mieszkania, tryb prywatny, nasłuch, mowa, odpowiedź, zdrowie), publikowany w MQTT, Home Assistant i webhookach dla innych urządzeń, np. Ulanzi (pkt 3.3.K).
* **HPS** (*Home Positioning System*) — system śledzenia osób i rozpoznawania tożsamości, niezależny od Alfreda; wyznacza klasę obecności i wysyła alerty bezpieczeństwa (pkt 3.3.L, [DESIGN-hps.md](DESIGN-hps.md)). **Klasa obecności** — wynik HPS-u: osoby z jakich kategorii są w mieszkaniu.
* **Tryb mieszkania** — wynika z najmniej zaufanej kategorii wśród obecnych osób (klasa obecności z HPS-u z nakładkami Alfreda). **Nakładka** — dodatkowe ograniczenie trybu (`CHILDREN_PRESENT`, `REMOTE_AUDIENCE`). **Tryb prywatny** — wstrzymanie ciągłego nasłuchu na prośbę domownika lub gościa (pkt 1.2 pkt 7).
* **Tryb `HOLIDAY`** — ustawienie w Home Assistant, które obniża temperaturę w mieszkaniu i w zasobniku CWU podczas dłuższych nieobecności. Alfred tylko je włącza i wyłącza (pkt 1.4); to coś innego niż tryb mieszkania `AWAY`.
* **Kategoria osoby** — Domownicy, Rodzina, Goście albo Obcy. **`is_child`** to cecha, nie kategoria (pkt 1.6).
* **Dostęp głosowy** (`voice_access`) — kto może wywołać Alfreda: pełny (Przemek, Marta), podstawowy (osoby dodane do listy: proste polecenia i wiedza ogólna), brak (pozostali) (pkt 1.6).
* **Ślad (`TrackedEntity`)** — śledzony obiekt (osoba, kot, robot) z pozycją i tożsamością.
* ***Sticky identity*** — tożsamość przypisana do śladu, która idzie za nim także tam, gdzie nie ma kamer.
* **Ponowna identyfikacja** — okresowe potwierdzanie tożsamości śladu.
* **Bilans osób** — zasada, że nowa osoba może się pojawić tylko w drzwiach wejściowych (pkt 3.2, krok 1).
* **Model ciągły / model nocny** — lokalny model językowy pracujący bez przerwy (przyrosty L2, Wingman, klasyfikacja, tryb awaryjny; propozycja: Bocian S 1.0) / model uruchamiany co noc do porządkowania L3 i grafu wiedzy, a co miesiąc do głębokiej przebudowy (propozycja: Qwen3.8-27B). Model ciągły wcześniej nazywał się „modelem w tle”. Nazwy L1–L3 oznaczają w tym projekcie wyłącznie warstwy pamięci, nie poziomy modeli (pkt 1.8).
* **Graf wiedzy (GraphRAG)** — encje (osoby, miejsca, wydarzenia, przedmioty) i relacje między nimi, powiązane z faktami L3, w PostgreSQL; wyszukiwanie zaczyna od pasujących encji i idzie po ich powiązaniach (pkt 3.3.B). **Głęboka przebudowa** — comiesięczne pełne przejście modelu nocnego po L3 i grafie: łączenie encji i faktów, sprzeczności, streszczenia grup.
* **Agent / subagent** — rozszerzenie z jednym celem, uruchamiane według harmonogramu, po zdarzeniu albo na polecenie / agent wywoływany przez innego agenta do zadania cząstkowego, z uprawnieniami nie szerszymi niż wywołujący (pkt 3.3.M). **Broker powiadomień** — wspólny moduł, przez który agenci i funkcje proaktywne wysyłają komunikaty (deduplikacja, okna ciszy, zbiorcze podsumowania, wybór kanału).
* **L1 / L2 / L3** — surowa transkrypcja (5 min, tylko w RAM) / synteza bieżącej rozmowy / długoterminowa pamięć faktów.
* **Dane zsyntetyzowane** — streszczenia, fakty, stanowiska i odpowiedzi przygotowane lokalnie. Tylko one mogą trafić do chmury (pkt 1.2).
* **`STRICT_LOCAL`** — dane, które nigdy nie opuszczają infrastruktury lokalnej (pkt 1.2).
* **Sejf** — prywatne fakty jednego dorosłego domownika (`PRIVATE:<user_id>`), dostępne tylko dla niego; na razie bez szyfrowania (pkt 3.3.B).
* **Ścieżka krytyczna / tło** — przetwarzanie po wywołaniu Alfreda, na którego wynik ktoś czeka / całe pozostałe przetwarzanie (pkt 1.8).
* **Kontekst gotowy do użycia** (`context:snapshot`) — zsyntetyzowany stan domu, który tło przygotowuje dla ścieżki krytycznej.
* **Węzeł audio** — urządzenie z mikrofonem i głośnikiem, które wysyła dźwięk do bramki audio na Newtonie w sposób ciągły. **Satelita** — węzeł audio na ESP32 (Home Assistant Voice), bez komputera-hosta (pkt 3.3.C).
* **Sygnał wzorcowy** — dźwięk z Denona doprowadzony do węzła przy RTV, dzięki któremu węzeł usuwa z mikrofonu dźwięk telewizora (pkt 3.3.C).
* **Model zastępczy** — model Gemini używany po wyczerpaniu limitu modelu domyślnego (pkt 1.7).
* **Rejestr wydatków** — lokalna baza paragonów, faktur i wpisów głosowych z kategoriami i zakresem; zdjęcia paragonów są `STRICT_LOCAL` (pkt 1.13).
* **Sugestia zakupowa** — produkt dopisany przez Alfreda do listy zakupów, bo według historii paragonów może się kończyć (pkt 1.13).
* **Słownik domu** — imiona, nazwy urządzeń i pomieszczeń, produkty i inne słowa domowników, dzięki którym Alfred lepiej rozpoznaje mowę; **autopoprawki** — reguły, które uwzględniają poprawki mówiącego w poleceniu (pkt 3.3.C).
* **„Naciśnij i mów”** — polecenie nagrane skrótem na iPhonie zamiast słowa „Alfred”; odpowiedź kanałem prywatnym (pkt 1.1).
* **Notatka głosowa** — nagranie wysłane Alfredowi na Signalu zamiast wiadomości tekstowej; rozpoznawane lokalnie i usuwane po rozpoznaniu (pkt 1.5).

---

## 8. Historia zmian

| Wersja | Data | Zmiany |
| :--- | :--- | :--- |
| 2.8 | 2026-12-14 | Pierwsza pełna wersja dokumentu. |
| 2.9 | 2026-12-15 | **Sekcja 1:** Romek jako domownik; kategorie osób (Domownicy, Rodzina, Goście, Obcy) i cecha `is_child`; śledzenie każdej osoby czujnikami mmWave, z tożsamością z kamer i głosu; do chmury trafiają tylko dane zsyntetyzowane, przez filtr na wyjściu; ograniczenia tylko na kanałach publicznych; 9 trybów mieszkania i 2 nakładki; modele Gemini, poziomy rozumowania i model zastępczy; ścieżka krytyczna i tło; wymagania niefunkcjonalne; wideorozmowy; kalendarze (pkt 1.11); kot i robot. **Sekcja 2:** rzut i plany mieszkania, pomieszczenia, ściany i czujniki; Dahua poza mieszkaniem; nazwa „Newton”; nagrania z kamer na QNAP z kopią na Newtonie; planowane węzły audio. **Sekcje 3–5:** przepisane zgodnie z sekcjami 1–2. **Nowe sekcje:** 6 (otwarte kwestie), 7 (słownik pojęć), 8 (historia zmian). Analizy i plany: katalog [docs/](docs/README.md). |
| 2.10 | 2026-12-15 | **Odpowiedzi na pytania z analizy sekcji 1 (Q1–Q11, D1–D4).** Ciągły nasłuch w salonie, biurze i sypialni; pokój Romka i łazienka bez mikrofonów (D3). Dane z sejfów mogą trafić do Gemini w zapytaniach właściciela (D1). Prawdziwe imiona i poprawna odmiana (D2). Uwagi U1–U22 wpisane w pkt 1.1–1.10, funkcje F1–F17 przypisane do etapów (nowy pkt 1.12, D4). Kalendarze Google, a służbowy tylko przez zapytanie o zajętość. Osobny numer Signal dla Alfreda (U21). Sejfy szyfrowane w bazie zamiast w gicie (U14). **Sekcja 2:** Galileo (Proxmox, LXC), zasilacz 1200 W, dostęp do Newtona tylko dla Przemka, łącze 1 Gb/s / 300 Mb/s, położenie Dell Wyse i czujników temperatury, Echo w zagłówku łóżka, stolik w salonie, czujniki zalania i dymu, brak zestawu głośnomówiącego, Brix bez roli, domofon niepodłączony do HA. **Sekcja 3:** nowy układ węzłów audio (wszystkie z ciągłym nasłuchem, przetwarzanie na Newtonie, sygnał wzorcowy z Denona przy RTV), propozycja GPU (RTX 3060 12 GB), Clevis/Tang, domofon (pkt 3.3.I, [DESIGN-domofon.md](DESIGN-domofon.md)). Konkretne modele czujników mmWave. |
| 2.11 | 2026-12-15 | Odmiana imion: liczy się poprawny i naturalny efekt, do Gemini trafiają prawdziwe imiona (D2). Czujniki dymu i zalania są w Home Assistant; czujniki czadu i gazu — później. Obudowa Newtona: duża 4U, karta graficzna w razie potrzeby poziomo na przedłużce PCIe. Brix (2 porty USB, cichy) jako host węzła przy RTV; sygnał wzorcowy z Denona przez konwerter z izolacją transformatorową na kanale centralnym. Gniazdko przy stole jest. Domofon: unifon INS-UP720B dzwoni tylko przy wywołaniu z kasety przy wejściu do budynku; osobny przycisk dzwonka przy drzwiach mieszkania jest w HA, ale nic nie robi — dostaje automatyzację w etapie 1 i komunikat Alfreda w etapie 3 (F12). Plan urządzeń: unifon i przycisk dzwonka. |
| 2.12 | 2026-12-15 | Sejfy na razie bez szyfrowania: to fakty L3 z zakresem `PRIVATE:<user_id>`, poza repozytorium git, z dziennikiem dostępów; tabela `vault_entries` usunięta. Szyfrowanie można dodać później. |
| 2.13 | 2026-12-15 | Zakup nowej karty graficznej odłożony do spadku cen: projekt działa na RX 5500 XT, zamiana poleceń na tekst zostaje na GPU, a transkrypcja rozmów do L1 przechodzi na CPU (np. Parakeet TDT 0.6B v3); Titan Z oceniony jako mało przydatny. Domofon: unifon jest Wasz, docelowo moduł ESPHome z otwieraniem drzwi klatki przez domownika z aplikacji HA (Alfred nadal nie może otwierać); powiadomienia ze zdjęciem z Dahua; decyzja o działaniu przycisku dzwonka odłożona. |
| 2.14 | 2026-12-15 | **Wydatki, media i zakupy** (nowy pkt 1.13, funkcje F18–F21, osobny dokument [DESIGN-wydatki.md](DESIGN-wydatki.md)): paragony i faktury ze zdjęć i plików na Signalu, e-paragony z Moja Biedronka (JSON) i Lidl Plus (nieoficjalne API, konektor na Galileo), kategorie i zakresy z *Fail-Safe Private*; koszty mediów z liczników HA i stawek z faktur; tankowania i serwisy; lista zakupów w HA z sugestiami na podstawie historii paragonów. Zdjęcia paragonów i faktur oraz treść e-maili dopisane do `STRICT_LOCAL`; odczyt lokalnym modelem w tle z obsługą obrazu (gniazdo 2). Nowe tabele (pkt 4.2), narzędzia (pkt 4.3), pkt 3.3.J i moduł 13 (dotychczasowe moduły 13–15 mają numery 14–16). |
| 2.15 | 2026-12-15 | Prezenty i inne wydatki w sejfie (pkt 1.13, [DESIGN-wydatki.md](DESIGN-wydatki.md) rozdz. 4.1): prezent dla małżonka w sejfie kupującego (flaga `GIFT`), prezenty dla Romka wspólne z `HIDE_FROM_CHILDREN`; okno na poprawkę (12 h), okresy prezentowe przed okazjami, zasada „bez śladów” (paragony mieszane, sumy, statystyki, listy sklepów, historia cen). Kolumny `shared_after` w `receipts` i `expenses`, parametr `gift_for` w `log_expense`. |
| 2.16 | 2026-12-15 | Odpowiedzi do wydatków ([DESIGN-wydatki.md](DESIGN-wydatki.md) v0.3): Lidl Plus i Moja Biedronka na osobnych kontach Przemka i Marty; poczta przez osobną skrzynkę Alfreda, do której reguły w Waszych skrzynkach przekazują faktury (Tauron, myORLEN, internet), naliczenia i rozliczenia wspólnoty oraz zamówienia z Allegro i Amazona; terminy płatności i ostrzeżenia przed fałszywymi fakturami. Media: Tauron G13 (strefy według godzin), myORLEN (dawniej PGNiG), woda oraz opłaty za części wspólne, śmieci i fundusz remontowy przez wspólnotę; prognozy rozliczeń i przypomnienie o samoodczycie gazomierza. Auto z integracji HA. Lista zakupów zostaje w HA, domyślne zakresy bez zmian. Pkt 2.3: rozliczenia mediów. Nowa tabela `bills`, narzędzia `get_bills` i `mark_bill_paid`. |
| 2.17 | 2026-12-15 | Poczta: Gmail u obojga, osobna skrzynka Alfreda; uzasadnienie, dlaczego Gemini nie dostaje dostępu do skrzynek. Rachunki płaci Przemek kilkoma przelewami naraz: zestawienie przelewów z kodami QR (standard ZBP) tylko dla niego; prąd rozliczany dwa razy w roku — zapowiedź kwoty. Auta: Audi A6 C7 Avant 2.0 TDI (2017) i Opel Astra H 1.7 CDTI (2007), bez HA — przebieg ręcznie, terminy OC i przeglądów. Wodomierz jeszcze nie jest w HA (poprawka pkt 2.3, propozycja integracji przez wireless M-Bus). Zamiast budżetów ostrzeżenia o nietypowych kosztach. Nowa funkcja F22 — pomysły na prezenty z rozmów i komunikatorów, w granicach dostępu kupującego. Tabela `gift_ideas`, kolumna `expenses.gift_for`, narzędzia `get_gift_ideas` i `save_gift_idea`. |
| 2.18 | 2026-12-15 | Pomysły na prezenty także z rozmów w domu pod nieobecność kupującego — za zgodą obojga, w obie strony: sam pomysł, bez cytatu, źródła i daty; nigdy z wpisów w sejfie obdarowywanej osoby, z tematów wrażliwych, z wypowiedzi z prośbą o dyskrecję ani z planów prezentów dla samego kupującego (kolumna `gift_ideas.giver_present`). Ostrzeżenia o wydatkach wspólnych tylko dla Przemka. Audi bez usług Audi connect — przebieg obu aut wpisywany ręcznie. |
| 2.19 | 2026-12-16 | Interaktywny plan mieszkania (HTML, CSS, JS) z warstwami: meble, opisy, kamery i alarm, czujniki, ekrany i głośniki, kino domowe, oświetlenie i klimatyzacja, instalacje i sieć, mmWave, audio, prywatność — [docs/plan/interactive/index.html](docs/plan/interactive/index.html); odnośnik w pkt 2.2. |
| 2.20 | 2026-12-16 | Poprawki planów (PNG i interaktywny): wszystkie wymiary z planu PDF na osobnej warstwie i obrazie ([plan_wymiary.png](docs/img/plan_wymiary.png)); ikony kamer i czujek PIR; drzwi wewnętrzne prawe, otwierane na stronę salonu, wejściowe — na zewnątrz; czujka PIR w biurze od strony szafy; `E1001` na półce po prawej stronie drzwi; pralka w lewym rogu schowka; przycisk dzwonka po prawej stronie drzwi (patrząc z korytarza). Nowe dane z planów Przemka: sufit podwieszany g-k, 42 oczka fi60 i 3 lampy wiszące ([plan_oswietlenie.png](docs/img/plan_oswietlenie.png)), rozkład łazienki (prysznic walk-in), grzejnik CO z grzałką na gniazdku Aqara, 8 pętli podłogówki: A–E tradycyjne (~7 cm), F–H frezowane (~2 cm) ([schemat_ogrzewanie.png](docs/img/schemat_ogrzewanie.png)). Wspólne dane warstw: [docs/plan/layers.json](docs/plan/layers.json). Pkt 1.4: propozycja limitu czasu grzałki. Sekcja 6: zamknięte pytania o prysznic (M4), pralkę i `E1001`; nowy punkt 16 (do potwierdzenia: pętle F–H, zawiasy drzwi wejściowych). |
| 2.21 | 2026-12-16 | Czujki PIR alarmu mają pokrycie ok. 110–120° (pkt 2.2); zasięgi na planach PNG i w planie interaktywnym poszerzone z 90° do 115°. |
| 2.22 | 2026-12-16 | Decyzje po przeglądzie ([docs/przeglad-usprawnienia.md](docs/przeglad-usprawnienia.md)). Alfreda wywołują tylko osoby z listy: dostęp pełny (Przemek, Marta) i podstawowy (np. siostra: proste polecenia i wiedza ogólna); L1–L3 głosem tylko dla Przemka i Marty; pole `voice_access` zamiast `can_wake`; F5 przez dostęp podstawowy; tryb prywatny dla gościa przez domownika. Nagrania kamer w QVR Pro z dźwiękiem jako osobny proces (Reolink, Tapo; Dahua bez mikrofonu); mikrofony kamer jako źródła Alfreda, w pokoju Romka tylko polecenia. Rozpoznawanie twarzy na Dahua zostaje, sąsiedzi to Obcy bez tożsamości. Romek nie zostaje sam dłużej niż kilka minut. Plan Google AI Ultra (wywołania z programu wymagają płatnego Gemini API). UPS w schowku i w serwerowni. **Nowy plan wdrożenia (sekcja 5):** przygotowanie; śledzenie i identyfikacja z podglądem na planie; głos (polecenia HA i wiedza ogólna); ciągła transkrypcja i pamięć; pełna funkcjonalność; kontekst mówcy; zdarzenia niewerbalne. Etapy funkcji w pkt 1.12, fazy domofonu D0–D2. Testy pomysłów na prezenty bez rozmów telefonicznych. |
| 2.23 | 2026-12-16 | Pokój Romka: mikrofon kamery Tapo także do ciągłej transkrypcji (nasłuch w salonie, biurze, sypialni i pokoju Romka), a etap 1 bierze z Tapo pojedyncze klatki do identyfikacji osób. Dostęp podstawowy bez zamka i alarmu. Dodatkowe czujniki dymu — na razie nie. Rozliczenie Gemini API — decyzja odłożona. |
| 2.24 | 2026-12-17 | Wyświetlacze e-ink `E1001` i `E1002` (pogoda i agenda z kalendarza, odświeżanie co 15 min) oraz matryca Ulanzi wyłączone z projektu Alfreda: kanał publiczny to głos i tablet. Nowy pkt 3.3.K — status Alfreda dla innych urządzeń (MQTT z `retain` i ostatnią wolą, encje Home Assistant przez MQTT Discovery, webhooki): tryb mieszkania, tryb prywatny, nasłuch, mowa, sesja, zdrowie — bez imion i treści; Ulanzi pokazuje go poza projektem. Informacja dla gości na tablecie; przypomnienia F9 na tablecie albo głosem. Ekrany zostają na planach mieszkania. |
| 2.25 | 2026-12-17 | Pkt 2.3: kocioł Viessmann w trybie pogodowym utrzymuje stałą temperaturę, sterowanie ogrzewaniem jest niezależne od Alfreda; zaawansowane sterowanie ogrzewaniem (planer z przeglądu, modele cieplne) pominięte. Analiza modeli decyzyjnych i predykcyjnych: [docs/modele.md](docs/modele.md). |
| 2.26 | 2026-12-17 | Ogrzewanie, CWU i grzałka w łazience poza Alfredem: pkt 1.4 — Alfred tylko włącza i wyłącza tryb `HOLIDAY` w Home Assistant (obniżona temperatura w mieszkaniu i w zasobniku CWU podczas dłuższych nieobecności), na polecenie Przemka lub Marty, także z Signala; zostaje sterowanie klimatyzacją. Zakresy wartości i twarde blokady dostosowane; propozycja limitu grzałki usunięta z sekcji 6. Pkt 1.6: dostęp podstawowy steruje klimatyzacją (zamiast „temperaturą”), bez trybu `HOLIDAY`. Nowy wpis w słowniku; opisy na schemacie ogrzewania i w planie interaktywnym zaktualizowane. |
| 2.27 | 2026-12-17 | Głos poza słowem „Alfred” (nowe funkcje F23–F26): **„naciśnij i mów” na iPhonie** (pkt 1.1, 3.2 krok 3, 3.3.C — skrót iOS, klucz dla każdego telefonu, weryfikacja głosu właściciela, odpowiedź kanałem prywatnym); **notatki głosowe na Signalu** (pkt 1.5 — polecenia, notatki, wydatki i tankowania, rozpoznawane lokalnie i usuwane po rozpoznaniu); **wiadomości głosowe w archiwizowanych czatach** rozpoznawane lokalnie przed streszczeniem (pkt 1.5, 3.3.B, `messages_archive.kind`); **słownik domu z autopoprawkami** (pkt 3.3.C, `household_lexicon`, `alfred:last_command`). Pkt 1.2: nagrania oraz wiadomości głosowe i ich transkrypcje jako `STRICT_LOCAL`; pkt 1.9: pliki usuwane po rozpoznaniu. Pkt 3.3.A: propozycja modelu lokalnego (Qwen3.5-35B-A3B, tekst i obraz w jednym modelu); sekcja 6 pkt 18 — porównanie z Gemma 4 26B-A4B i Bielikiem 11B v3.2. Moduły 8, 10 i 13. |
| 2.28 | 2026-12-17 | **Rozpoznawanie mowy** ([docs/transkrypcja.md](docs/transkrypcja.md)): Parakeet TDT 0.6B v3 w `sherpa-onnx` na CPU do wszystkich zastosowań (polecenia na zarezerwowanych rdzeniach), drugie przejście Canary-1B-v2, Silero VAD i Smart Turn; whisper tylko do porównania. **GPU — wariant B:** RX 5500 XT obsługuje mały model językowy do zadań w tle, a polecenia są rozpoznawane bez modelu językowego (pkt 1.8, 3.2 krok 4, 3.3.A). Porównanie modeli na archiwalnych nagraniach z QNAP-a (sekcja 6 pkt 19, wyjątek w pkt 1.9). **HPS** — śledzenie osób i rozpoznawanie tożsamości jako system niezależny od Alfreda, we własnej maszynie wirtualnej ([DESIGN-hps.md](DESIGN-hps.md), nowy pkt 3.3.L): klasa obecności i alerty (`INTRUSION`, człowiek w sypialni przy uzbrojonym alarmie) przez Home Assistant bez udziału Alfreda, biometria tylko w HPS-ie, `persons` w Alfredzie tylko jako profil osoby. Zmiany w pkt 1.1, 1.2, 1.6, 1.8, 1.9, 3.1, 3.2, 3.3.A, 3.3.C, 3.3.G, 3.3.K, 4.1–4.3, sekcji 5 (etap 1, moduły 1, 2, 6–8, 10), sekcji 6 (pkt 3, 13, 19, 20) i słowniku. |
| 2.29 | 2026-12-18 | Decyzje Przemka o systemie śledzenia: nazwa **HPS** (*Home Positioning System*, wcześniej roboczo „Tracker”; dokument [DESIGN-hps.md](DESIGN-hps.md) v0.2), kod w jednym repozytorium z Alfredem (osobny katalog, wspólna konfiguracja mieszkania), Home Assistant dostaje pomieszczenie każdego domownika — tylko przy pewnej tożsamości, bez historii i bez paneli publicznych (pkt 3.3.K, 3.3.L, moduł 6). Sekcja 6: pkt 20 zamknięty. |
| 2.30 | 2026-12-18 | Otwarta przestrzeń salonu podzielona na obszary: wejście (przy drzwiach), kuchnia (aneks ze stołem), RTV i salon (reszta) — strefy w pkt 1.1 i wartości pomieszczeń w Home Assistant ([DESIGN-hps.md](DESIGN-hps.md) v0.3, rozdz. 4.1); granice na planie interaktywnym (warstwa i widok „Obszary HPS”, dane w `docs/plan/layers.json`). Sekcja 6 pkt 20 (nowy): gdzie działa HPS — analiza wariantu z Dell Wyse J4105 w DESIGN-hps.md, rozdz. 8.1. |
| 2.31 | 2026-12-19 | **Karta graficzna na później** ([docs/gpu.md](docs/gpu.md), rozdz. 0b): porównanie RTX 5060 Ti 16 GB, RTX 5070 Ti 16 GB, RTX 3090 24 GB, RTX 2000 Ada 16 GB, RTX A1000 8 GB i RTX 4000 Ada 20 GB — o wyborze decyduje pamięć karty. Propozycja w pkt 3.3.A: RTX 5060 Ti 16 GB zamiast RTX 3060 12 GB (za mało pamięci na obecne modele lokalne), alternatywa: używana RTX 3090 24 GB, opcja serwerowa: RTX 4000 Ada 20 GB. Nowa karta trafia do maszyny Alfreda, a RX 5500 XT ewentualnie do HPS-u ([DESIGN-hps.md](DESIGN-hps.md) v0.4, rozdz. 8). Sekcja 6 pkt 3: kandydaci i model płyty głównej Newtona do sprawdzenia. Zakup nadal odłożony. |
| 2.32 | 2026-12-19 | **Sekcja 2 (informacje od Przemka):** płyta główna Newtona Supermicro X10DRi-T4+ (2× PCIe 3.0 x16, 3× x8, grafika BMC), karty graficzne mogą pobierać łącznie do ok. 700 W, kartę można zamontować poziomo nad płytą na riserze. **Pkt 3.3.A i sekcja 6 pkt 3:** skoro pobór i miejsce nie ograniczają wyboru, propozycją jest używana RTX 3090 24 GB (z testem przy zakupie i ograniczeniem mocy), a nowa RTX 5060 Ti 16 GB — alternatywą; RTX 4000 Ada odpada. Karta w gnieździe x16 przy CPU2, drugie x16 na ewentualną drugą kartę ([docs/gpu.md](docs/gpu.md), rozdz. 0b i 4). |
| 2.33 | 2026-12-19 | Karty serwerowe dla Newtona ([docs/gpu.md](docs/gpu.md), rozdz. 0c): Tesla V100 16/32 GB (także SXM2 z przejściówką), P40, P100, T4, A10, A100 40 GB, Quadro RTX 8000 48 GB i AMD MI50. V100 odpada jako karta docelowa — CUDA 13 nie obsługuje Volty, a R580 to dla niej ostatnia gałąź sterowników; najwyżej tani pomost (16 GB) albo okazja (32 GB wyraźnie taniej niż 3090). Karty Tesla wymagają kanału chłodzącego, przejściówki na złącze EPS i dużego okna BAR. Propozycja w pkt 3.3.A bez zmian (używana RTX 3090 24 GB). |
| 2.34 | 2026-12-19 | Tesla V100 32 GB a RTX 3090 ([docs/gpu.md](docs/gpu.md), rozdz. 0d): V100 ma o 8 GB więcej pamięci i jest tańsza, generuje ok. 15–20% wolniej, a prompt wczytuje ok. dwa razy wolniej — przy obciążeniu Alfreda ma to znaczenie tylko w trybie awaryjnym. Sterownik R580 ma wsparcie do ok. połowy 2028 r. Sekcja 6 pkt 3: V100 32 GB jako alternatywa warunkowa (zakup w ciągu ok. roku, cena co najmniej ok. 1,5 tys. zł niższa niż 3090); propozycja w pkt 3.3.A bez zmian. |
| 2.35 | 2026-12-19 | Radeon AI PRO R9700 32 GB ([docs/gpu.md](docs/gpu.md), rozdz. 0e): nowa karta z gwarancją, turbiną i 32 GB; z Qwen3.5-35B-A3B w llama.cpp szybka (testy społeczności), ale bez CUDA (rozpoznawanie mowy zostaje na CPU) i dziś za ok. 10–11 tys. zł, czyli ok. dwa razy droższa od używanej RTX 3090. Karty RDNA 4 miewają w Proxmoksie kłopoty z resetem przy przekazaniu do maszyny wirtualnej — bezpieczniej serwer modelu w kontenerze LXC na hoście. Sekcja 6 pkt 3: R9700 jako opcja przy cenie ok. 7 tys. zł; propozycja w pkt 3.3.A bez zmian. |
| 2.36 | 2026-12-19 | Ceny sprawdzone przez Przemka ([docs/gpu.md](docs/gpu.md), rozdz. 0f): RTX 3090 ok. 6000 zł, Tesla V100 32 GB ok. 5500 zł, V100 16 GB ok. 1800 zł. V100 32 GB odpada (z akcesoriami tylko ok. 200–350 zł taniej niż 3090); karta docelowa — RTX 3090. Sekcja 6 pkt 3: opcjonalnie V100 16 GB jako tani pomost przed zakupem 3090 (potem dla HPS-u albo na sprzedaż); dwie V100 16 GB odradzane. |
| 2.37 | 2026-12-19 | Intel Arc B580 12 GB za ok. 1800 zł ([docs/gpu.md](docs/gpu.md), rozdz. 0g): odpada jako pomost — karty Arc wymagają Resizable BAR, którego Newton (Broadwell) nie ma; w tej samej cenie V100 16 GB ma więcej pamięci i jest ok. dwa razy szybsza, a przekazanie B580 do maszyny wirtualnej bywa kłopotliwe. Sekcja 6 pkt 3 uzupełniona; propozycja w pkt 3.3.A bez zmian. |
| 2.38 | 2026-12-19 | **Kryterium wyboru GPU: szybkość dla Alfreda na złotówkę.** Sekcja 2.1: zasilacz be quiet! Straight Power 11 1200 W; prądu w serwerowni Przemek nie opłaca, więc pobór energii nie jest kryterium. Szacunek czasu typowego zadania (3000 tokenów wejścia, 200 wyjścia) dla dziesięciu wariantów ([docs/gpu.md](docs/gpu.md), rozdz. 0h): najlepszy stosunek dają tanie karty z dużą pamięcią. Pkt 3.3.A i sekcja 6 pkt 3: propozycja zmieniona na używaną RTX 3060 12 GB (ok. 1300 zł) i drugą taką samą później (razem 24 GB — cały główny model na GPU); RTX 3090 — alternatywa, gdy liczy się największa szybkość. V100 16 GB nie jest już pomostem (droższa, chłodzenie do dorobienia, koniec wsparcia). |
| 2.39 | 2026-12-19 | Sekcja 2.1 (informacja od Przemka): dysk NVMe w przejściówce PCIe zajmuje dziś jedno z gniazd x16. Pkt 3.3.A: przed drugą kartą dysk przechodzi do gniazda PCIe 3.0 x8 (wystarczą mu 4 linie, więc nie traci szybkości), tak by oba gniazda x16 były wolne dla kart graficznych ([docs/gpu.md](docs/gpu.md), rozdz. 4). |
| 2.40 | 2026-12-20 | **Propozycja v5 innego agenta** (pliki `newton/` i `wyse/`; ocena: [docs/propozycja-v5.md](docs/propozycja-v5.md)). Role modeli: **model ciągły** (propozycja: Bocian S 1.0 — polska adaptacja Qwen4-35B-A3B, Apache 2.0) do pracy bez przerwy zamiast Qwen3.5-35B-A3B; **model nocny** (propozycja: Qwen3.8-27B) do nocnego porządkowania L2 → L3, dziennika dnia i przebudowy bazy wiedzy; Gemini bez zmian (rozumowanie i wiedza ogólna tylko na danych zsyntetyzowanych). Zmiany w pkt 1.7 (porządkowanie pamięci lokalnie), 1.8, 3.2 krok 2, 3.3.A (pamięć podręczna KV w tmpfs, HugePages, zamiana modeli nocą na GPU), 3.3.B, 1.9 (test negatywny wycieku), sekcja 6 pkt 18 i nowy pkt 21 (L1 → L2 nocą czy na bieżąco, baza, agenci, pliki propozycji), słownik (nazwy L1–L3 tylko dla warstw pamięci). |
| 2.41 | 2026-12-20 | **Decyzje Przemka do propozycji v5:** L1 → L2 na bieżąco (model ciągły); L2 → L3, dziennik dnia i aktualizacja grafu wiedzy co noc, głęboka przebudowa co miesiąc dla lepszego łączenia faktów (model nocny, zadanie wznawiane; pkt 1.7, 1.8, 3.3.B); **graf wiedzy (GraphRAG) w PostgreSQL** — encje, relacje, streszczenia grup, wyszukiwanie po sąsiedztwie z filtrem zakresu na każdym kroku (pkt 3.3.B, tabele w 4.2); **agenci i subagenci** jako rozszerzenia z manifestem uprawnień i brokerem powiadomień (nowy pkt 3.3.M, tabele `agent_runs` i `notifications`, moduł 12); pliki `newton/` i `wyse/` w obecnej strukturze. **Obliczenia na CPU z przypisaniem NUMA** jako zasada, karta graficzna dopiero po pomiarach (pkt 3.3.A — przydział NUMA; [docs/cpu-numa.md](docs/cpu-numa.md); sekcja 6 pkt 3 i nowy pkt 22). |
| 2.42 | 2026-12-20 | Sekcja 2.1 (dane od Przemka z `dmidecode`): pamięć Newtona to DDR4-2400 LRDIMM, po 256 GB na procesor we wszystkich 4 kanałach (po 64 GB na kanał: 1× 64 GB albo 2× 32 GB), więc przeplata się na 4 kanały — teoretycznie 76,8 GB/s na gniazdo. Pkt 3.3.A: szacunek modelu ciągłego na CPU podniesiony do 10–20 tokenów/s; maszyna TrueNAS w przydziale NUMA. Sekcja 6 pkt 22: sprawdzić liczniki błędów ECC modułów 32 GB (numer części dla 2133 MT/s, praca z 2400 MT/s; [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 5). |
| 2.43 | 2026-12-20 | Liczniki błędów ECC (EDAC) na wszystkich czterech kontrolerach pamięci: 0 — moduły 32 GB zostają na 2400 MT/s, a liczniki ECC trafiają do samokontroli (F17, pkt 3.3.G). Sekcja 2.1: VM TrueNAS ma przekazany kontroler SATA płyty głównej (6 portów, urządzenie `00:1f`), 80 GB RAM i 16 vCPU. Pkt 3.3.A: TrueNAS na węźle 0 (kontroler SATA jest w chipsecie przy CPU1) — pamięć przypięta do węzła 0, mniej vCPU albo niższa waga ([docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 2 i 5). |
| 2.44 | 2026-12-20 | Dziennik zdarzeń BMC Newtona (`ipmitool sel`, działa na hoście) bez wpisów o ECC — potwierdzenie, że moduły 32 GB mogą pracować z 2400 MT/s. Pkt 3.3.G: samokontrola (F17) czyta też nowe wpisy dziennika BMC (pamięć, temperatury, wentylatory, zasilanie); stan sprzętu zbiera skrypt na hoście Proxmox, maszyny wirtualne nie mają dostępu do BMC. |
| 2.45 | 2026-12-20 | Pomiar przepustowości pamięci węzła 1 (20 wątków, `sysbench`): ok. 64,7 GB/s odczytu (sekcja 2.1). Sekcja 2.1: pozostałe maszyny wirtualne Newtona (opnsense, windows-server, debian-kruchy, ingress, docker, webtop), żadna nieprzypięta. Pkt 3.3.A: przydział NUMA z numerami rdzeni i pulami (host, HPS, usługi Alfreda, pula węzła 0 dla TrueNAS, OPNsense i ingress; modele i pula węzła 1 dla pozostałych maszyn); `affinity` przypina cały proces maszyny, więc propozycja dwóch maszyn Alfreda (usługi na węźle 0, modele na węźle 1); zamiast stałych stron 1 GB wystarczą działające już strony THP; TrueNAS (dziś na węźle 1) do przeniesienia na węzeł 0. Sekcja 6 pkt 22 zaktualizowany, nowy pkt 23 ([docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 2 i 6). |
| 2.46 | 2026-12-20 | Sekcja 2.1: maszyny z 64 GB (windows-server, debian-kruchy, docker, webtop) zmniejszone do 32 GB; pamięć obecnych maszyn w konfiguracji to 232 GB. W [docs/cpu-numa.md](docs/cpu-numa.md) (rozdz. 2 i 6): nowy budżet pamięci węzła 1 i stan przejściowy przypięć na czas ponownego uruchamiania maszyn (pozostałe maszyny na węźle 1, OPNsense i ingress na węźle 0). |
| 2.47 | 2026-12-20 | Przypięcie NUMA obecnych maszyn wdrożone i sprawdzone (sekcja 2.1, pkt 3.3.A): TrueNAS (4 vCPU, 80 GB) z pamięcią na węźle 0 obok kontrolera SATA, OPNsense i ingress na węźle 0, windows-server, debian-kruchy, docker i webtop na węźle 1; pamięć maszyn zmniejszona do 32 GB. Wolne: ok. 128 GB na węźle 0 i ok. 177 GB na węźle 1. Maszyny HPS-u i Alfreda bez KSM (`allow-ksm: 0`). Wynik: [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 6. |
| 2.48 | 2026-12-20 | Decyzja Przemka: TrueNAS 12 vCPU (zamiast 4) i windows-server 12 vCPU (zamiast 24). Pkt 3.3.A: docelowe pule po 12 wątków (węzeł 0: HPS 2–7, usługi Alfreda 8–13, pula 14–19 dla TrueNAS, OPNsense i ingress; węzeł 1: pula 20–25 dla pozostałych maszyn, modele 26–39). Pamięć podręczna ZFS hosta (ARC) była w pełni zajęta przy limicie 64 GiB — do ograniczenia do 16 GiB (sekcja 2.1, polecenia w [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 6). |
| 2.49 | 2026-12-20 | Pamięć podręczna ZFS hosta (ARC) na razie zostaje przy 64 GiB (decyzja Przemka); zmniejszenie do 16 GiB opisane jako możliwość na później, gdyby zabrakło pamięci (sekcja 2.1, pkt 3.3.A, [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 2 i 6). |
| 2.50 | 2026-12-20 | Pamięć podręczna ZFS hosta (ARC) zmniejszona z 64 do 32 GiB (decyzja Przemka; sekcja 2.1, pkt 3.3.A, polecenia w [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 6). |
| 2.51 | 2026-12-20 | Decyzje Przemka: **jedna maszyna Alfreda** na Newtonie (usługi i modele razem; VM 107 `alfred`, dwa węzły NUMA w gościu, każdy vCPU przypięty skryptem) i **bez szyfrowania** dysków maszyn; VPN do mieszkania kończy się na OPNsense. Sekcja 2.1 (wynik sprawdzenia z 20.12): Proxmox VE 9.3 bez kontenerów LXC, `rpool` na jednym dysku NVMe Netac 1 TB bez lustra, mosty sieciowe, kopie maszyn na udziale CIFS `newton-backups`. Pkt 3.3.A: pule — HPS 2–6, usługi Alfreda 7–13 (14 vCPU), modele 26–39; część modeli z 80 GB pamięci (budżet węzła 1). Zmiany w pkt 1.9, 3.1, 3.3.G, sekcji 5 (moduł 1) i sekcji 6 (pkt 10 i 23 rozstrzygnięte, nowy pkt 24: RX 5500 XT niewidoczny w `lspci`). Polecenia: [docs/newton-przygotowanie.md](docs/newton-przygotowanie.md). |
| 2.52 | 2026-12-20 | Decyzje Przemka: **HPS w tej samej maszynie co Alfred** — jedna maszyna (VM 107) na wszystko; HPS zostaje osobnym systemem: własne usługi, rdzenie (2–6), pamięć, baza, dysk wirtualny i reguły zapory w maszynie. **Newton nie ma dziś karty graficznej** — sekcja 2.1 poprawiona, osadzenia i reranker na CPU, pkt 24 rozstrzygnięty. Maszyna: 2 gniazda po 24 vCPU (węzeł 0: HPS 10 vCPU i usługi Alfreda 14 vCPU, 80 GB; węzeł 1: modele 14 vCPU i 10 zapasowych vCPU na drugich wątkach, 80 GB). Porównanie jednej i kilku maszyn (NUMA, pamięć, izolacja, ryzyko wycieku przez modele): [docs/newton-przygotowanie.md](docs/newton-przygotowanie.md), rozdz. 5. Zmiany w pkt 1.8, 1.9, 2.1, 3.1, 3.2 krok 1, 3.3.A, 3.3.G, 3.3.L, sekcji 5 (moduł 1) i sekcji 6 (pkt 3, 10, 13, 20, 23, 24). |
| 2.53 | 2026-12-20 | Sekcja 2.1 (informacja od Przemka): udział `newton-backups` z kopiami maszyn jest na VM TrueNAS, a cała pula `rpool` ma kopię na TrueNAS — awaria jedynego dysku NVMe oznacza odtworzenie, a nie utratę danych. Pkt 3.3.G: TrueNAS jest na tym samym serwerze, więc bazy nadal idą też na QNAP; kopie maszyny Alfreda (biometria, L2, L3) dostępne tylko dla konta Proxmoksa, z rotacją najwyżej 30 dni. Sekcja 6 pkt 10: zostaje retencja kopii. |
| 2.54 | 2026-12-20 | Decyzja Przemka: webtop z 24 do 16 vCPU (sekcja 2.1, pkt 3.3.A). Pula węzła 1 ma 12 wątków, więc webtop dostaje najwyżej ich moc; debian-kruchy i docker (po 16 vCPU) — opcjonalnie do 12. Polecenie: [docs/newton-przygotowanie.md](docs/newton-przygotowanie.md), rozdz. 3.1, krok 6. |
| 2.55 | 2026-12-20 | Sekcja 2.1 (konfiguracja magazynów od Przemka): `newton-backups` nie usuwa starych kopii (retencja `keep-all`), `local-zfs` jest cienko przydzielany. Pkt 3.3.G i sekcja 6 pkt 10: maszyna Alfreda dostaje osobne zadanie kopii z retencją najwyżej 30 dni i nie może być objęta zadaniem kopii wszystkich maszyn; do sprawdzenia `/etc/pve/jobs.cfg` i retencja repliki `rpool`. |
| 2.56 | 2026-12-20 | Maszyna Alfreda z jednym dyskiem zamiast trzech (pytanie Przemka): 256 GB na NVMe (system, aktywne modele, bazy Alfreda i HPS-u), dane HPS-u w osobnym katalogu; zapełnienie dysku wychwyci samokontrola, a szyfrowanie można dodać później, przenosząc dane na nowy, zaszyfrowany dysk. Duże, rzadko używane dane (archiwum modeli, nagrania do porównań rozpoznawania mowy, eksporty) na TrueNAS przez NFS — nowy wiersz „Dyski” w pkt 3.3.A; dysk maszyny zostaje na NVMe (opóźnienia dysków HDD, zależność od innej maszyny). Sekcja 2.1: pula TrueNAS to ZFS RAIDZ1. Zmiany w pkt 1.9, 3.3.A, 3.3.G, 3.3.L, sekcji 5 (moduł 1) i sekcji 6 pkt 10. |
| 2.57 | 2026-12-20 | VM 107 `alfred` utworzona i uruchomiona (sekcja 2.1): wszystkie 48 vCPU przypięte przez skrypt dokładnie według mapy, pozostałe wątki QEMU na rdzeniach hosta 0–1. Pozostałe maszyny przeniesione na żywo do pul docelowych: TrueNAS, OPNsense i ingress — 14–19, reszta — 20–25 (pkt 3.3.A). Wynik: [docs/newton-przygotowanie.md](docs/newton-przygotowanie.md), rozdz. 3.1. |
| 2.58 | 2026-12-20 | Pkt 3.3.A: uzasadnienie braku swapu w maszynie Alfreda (instalator Debiana proponował ok. 14 GB) — zawartość pamięci, m.in. L1, nie może trafić na dysk ani do kopii; modele zablokowane w RAM; w razie potrzeby zram zamiast swapu na dysku. |
| 2.59 | 2026-12-20 | Sekcja 2.1 (zadania kopii od Przemka): jedno zadanie co tydzień (niedziela 01:00) dla maszyn 100–102 z 30 ostatnimi kopiami. Pkt 3.3.G i sekcja 6 pkt 10: osobne zadanie dla VM 107 — co tydzień, 4 ostatnie kopie (do ok. 28 dni), z obrazem tymczasowym na NVMe (*fleecing*); zostaje retencja repliki `rpool` na TrueNAS. Polecenie: [docs/newton-przygotowanie.md](docs/newton-przygotowanie.md), rozdz. 3.2. |
| 2.60 | 2026-12-20 | Pomiar przepustowości pamięci w VM 107 (sekcja 2.1, sekcja 6 pkt 22): 61,7 GB/s na części modeli (węzeł 1, 14 wątków — 95% wyniku hosta z 20 wątkami), 62,1 GB/s na części HPS-u i usług (węzeł 0), 30,2 GB/s z pamięci drugiego węzła. Przypięcie działa, narzut maszyny wirtualnej jest pomijalny; szacunki szybkości modeli bez zmian. Wynik: [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3. |
| 2.61 | 2026-12-20 | Pliki modeli na Hugging Face (lista od Przemka): Bocian S w wersji 1.01 tylko jako IQ3_S (18,4 GB) i `ple-Q4_0` (11,5 GB), bez pliku `mmproj` — w `llama.cpp` nie odczyta obrazu, paragony może czytać model nocny (Qwen3.8-27B ma `mmproj`); Qwen3.8-27B m.in. jako UD-Q4_K_M (16,6 GB) i Q8_0 (29 GB). Pkt 3.3.A (pamięć modelu ciągłego ok. 12–19 GB) i sekcja 6 pkt 18. Polecenia: [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3. |
| 2.62 | 2026-12-20 | Sekcja 2.1 (pomiar od Przemka): dysk NVMe Netac 1 TB ma zużycie 49% (73,6 TB zapisanych) i 43°C bez przegrzewania, ale przy długim zapisie (pobieranie ok. 75 GB modeli) zwalnia do ok. 33 MB/s, a zapisy synchroniczne czekały w kolejce do 51 s — cały host był przez ok. 25 min przeciążony operacjami dyskowymi. Nowy pkt 25 w sekcji 6: TRIM do sprawdzenia, propozycja dwóch dysków NVMe klasy serwerowej z PLP w lustrze. |
| 2.63 | 2026-12-20 | Poprawka do v2.61: plik `Bocian-S-1.01-ple-Q4_0.gguf` to nie odchudzony wariant, tylko osadzenia warstwowe (*per-layer embeddings*) tego samego modelu — bez tokenizera; model to wagi IQ3_S (18,4 GB) i ten plik, razem ok. 30 GB. Obecny `llama.cpp` nie wczytuje ich razem (brak tensora `per_layer_token_embd.weight` przy samym pliku IQ3_S) — sposób uruchomienia do sprawdzenia. Pkt 3.3.A (pamięć modelu ciągłego ok. 30 GB) i sekcja 6 pkt 18. |
| 2.64 | 2026-12-20 | Bocian S według karty modelu (pkt 3.3.A, sekcja 6 pkt 18): osadzenia warstwowe ładowane opcją `--ple` (`--lazy-mode` czyta je z dysku na żądanie), `llama.cpp` wymaga dołączonej poprawki `nvfp4_act_sat.patch` (trening z kwantyzacją aktywacji — bez niej zepsuty tekst), poprawkę i skrypt przejrzeć przed użyciem; architektura `qwen4exp` (3 z 4 warstw rekurencyjne, co czwarta z pełną uwagą, rzadki indeks, głowica MTP); myślenie domyślnie włączone — dla modelu ciągłego wyłączone. |
| 2.65 | 2026-12-20 | Bocian S (pkt 3.3.A): poprawka `nvfp4_act_sat.patch` pasuje tylko do wersji `llama.cpp` `c873d177` wskazanej w karcie modelu; dodaje 115 linii obliczeń w czterech plikach, bez sieci i uruchamiania poleceń, a skrypt `run_bocian.sh` uruchamia `llama-server` tylko na 127.0.0.1 (przegląd z 20.12). Dwie kompilacje `llama.cpp` (przypięta z poprawką dla Bociana, bieżąca dla reszty); aktualizacje dla Bociana zależą od autorów poprawki. `llama-bench` nie przyjmuje `--ple` — Bocian mierzony przez `llama-batched-bench` albo `llama-server` ([docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3). |
| 2.66 | 2026-12-20 | Pomiar modelu nocnego (pkt 3.3.A, sekcja 6 pkt 22): Qwen3.8-27B na 14 rdzeniach gniazda 2 — generowanie 1,96 tokena/s w Q8_0 (ok. 92% przepustowości pamięci) i 2,89 w Q4_K_M, wczytywanie promptu tylko 9,0 i 12,0 tokena/s (ogranicza moc obliczeń procesora). Nocny przebieg przy 20–60 tys. tokenów wejścia szac. 1–3,5 h — mieści się w nocy; propozycja: Q5–Q6 jako kompromis jakości, szybkości i pamięci. Wynik: [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3. |
| 2.67 | 2026-12-20 | Pomiar modelu ciągłego (pkt 3.3.A, sekcja 6 pkt 22): Bocian S 1.01 z poprawką autorów na 14 rdzeniach gniazda 2 — generowanie 9,2 tokena/s, wczytywanie promptu 45 tokenów/s (bez myślenia, osadzenia czytane na żądanie). Polszczyzna poprawna, ale model zmyśla fakty — nie jest źródłem wiedzy (wiedza ogólna: Gemini). Przyrost L2 szac. ok. 30 s (kryterium 60 s), podpowiedź Wingmana ok. 15–20 s (na granicy kryterium 20 s); do sprawdzenia: dekodowanie spekulatywne MTP, 24 wątki, osadzenia w RAM. Wynik: [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3. |
| 2.68 | 2026-12-20 | Warianty Bociana S (pkt 3.3.A, sekcja 6 pkt 22): 24 wątki z drugimi wątkami rdzeni — wolniej (generowanie 8,9 tokena/s, prompt 39), dekodowanie spekulatywne MTP — wolniej (7,0 tokena/s; przy ograniczeniu mocą obliczeń sprawdzanie kilku tokenów kosztuje tyle samo obliczeń), osadzenia w całości w RAM — bez zmian (9,5 tokena/s). Najlepiej: 14 rdzeni fizycznych, osadzenia czytane na żądanie, bez MTP; model ciągły zajmuje więc ok. 19–20 GB zamiast 30 GB. |
| 2.69 | 2026-12-20 | Skalowanie Bociana S z liczbą rdzeni (sekcja 6 pkt 22): 10, 12 i 14 wątków — wczytywanie promptu 35,5, 41,2 i 45,1 tokena/s, generowanie 8,7, 8,9 i 9,5 tokena/s. Generowania nie ogranicza ani liczba rdzeni, ani pamięć (ok. 15 GB/s z 61,7), tylko narzut na każdy token przy niskim taktowaniu rdzenia — dokładanie rdzeni kosztem innych maszyn nie ma sensu; do sprawdzenia obsługa kilku zapytań naraz. Wynik: [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3. |
| 2.70 | 2026-12-20 | Bocian S — długi prompt i zapytania równoległe (sekcja 6 pkt 22): wczytywanie 2072 i 4142 tokenów — 44,1 i 43,0 tokena/s (nie zwalnia z długością, ale 2 tys. tokenów to ok. 47 s), więc podpowiedź Wingmana mieści się w 20 s tylko ze stałym prefiksem w pamięci podręcznej i krótką częścią zmienną (do sprawdzenia przy warstwach rekurencyjnych). Kilka zapytań naraz: razem 13,5 (2) i 17,7 tokena/s (4), każde wolniej — zadania w tle równolegle, ścieżka krytyczna sama, orkiestrator wstrzymuje tło przy zapytaniu pilnym. Wynik: [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3. |
| 2.71 | 2026-12-20 | Dwa procesy Bociana S na tych samych 14 rdzeniach (sekcja 6 pkt 22, pomysł Przemka): razem 12,3 tokena/s przy 2 zapytaniach (gorzej niż jeden proces), a 4 zapytania się zablokowały — aktywnie czekające wątki dwóch procesów przeszkadzają sobie. Zasada: jeden proces modelu na zestaw rdzeni, więcej zapytań przez miejsca w jednym serwerze; drugi proces na rdzeniach HPS-u i usług najwyżej nocą, po zmierzeniu ich obciążenia. |
| 2.72 | 2026-12-20 | Drugi proces Bociana S na 7 rdzeniach usług, z wagami z pamięci węzła 1 (sekcja 6 pkt 22): razem 11,8 tokena/s przy 2 zapytaniach (gorzej niż jeden proces) i 19,7 przy 4 (+11%) — w dzień jeden proces; granicą Bociana na tym procesorze jest ok. 18–20 tokenów/s łącznie i ok. 9,5 na zapytanie, więcej da dopiero karta graficzna. Pkt 3.3.A: model ciągły i nocny nie działają jednocześnie na tych samych rdzeniach — nocą zadania modelu ciągłego czekają, a pilne idą przez model ciągły na rdzeniach usług. |
| 2.73 | 2026-12-21 | **Docker Compose w maszynie Alfreda** (decyzja Przemka): HPS, usługi Alfreda i modele w kontenerach zamiast grup usług systemd (pkt 3.3.A, 3.3.G, sekcja 5 moduł 1) — `cpuset` z pul vCPU, modele z `numactl --membind=1` w kontenerze (`cap_add: SYS_NICE`, bez której seccomp Dockera blokuje `set_mempolicy`) i `--mlock`, sieć modeli wewnętrzna (bez internetu i portów), HPS i usługi z regułami w łańcuchu `DOCKER-USER`, do internetu tylko `egress_guard`. Pierwsze wdrożenie: [deploy/alfred-vm](deploy/alfred-vm/README.md) — Bocian S (obraz `llama.cpp` `c873d177` z przejrzaną poprawką autorów), Qwen3.8-27B zamiast niego (profil `night`), czat `llama-server` w przeglądarce za Caddy (HTTPS z własnym urzędem certyfikacji, hasło), Docker z oficjalnego repozytorium z sieciami w 10.217.0.0/16 i mniejszy bufor zapisu ([docs/newton-przygotowanie.md](docs/newton-przygotowanie.md), rozdz. 3.2). |
| 2.74 | 2026-12-21 | Sekcja 6 pkt 18 — nowi kandydaci SpeakLeash (według wyszukiwania z 21.12): **Bielik 11B v3.2 z dekodowaniem spekulatywnym DFlash** (model gęsty na CPU czeka na pamięć, więc szkic przyspiesza go, inaczej niż Bociana; szac. 8–12 tokenów/s w Q4_K_M, ale wczytywanie promptu ok. 22–29 wobec 45 u Bociana, więc w zadaniach w tle z długim wejściem Bocian zostaje szybszy) i **Bielik-One** (modele decyzyjne 4B, 7B i 11B z rozkładem prawdopodobieństw; głowice decyzyjne w vLLM, bez wsparcia w `llama.cpp`; na CPU decyzja nie szybciej niż zapytanie Bociana) jako kandydat na mały model kaskady przy karcie graficznej ([docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3; [docs/optymalizacja.md](docs/optymalizacja.md)). |
| 2.75 | 2026-12-21 | Sekcja 6 pkt 18: **Bielik-Minitron 7B v3.0** jako kandydat na model ciągły (przycięty i dodestylowany Bielik 11B v3.0, 7,35 mld parametrów, według autorów ok. 90% jego jakości; oficjalne GGUF) — pierwszy Bielik, który na tym CPU dorównuje Bocianowi: szac. w Q4_K_M generowanie ok. 10–11 tokenów/s i wczytywanie promptu ok. 45; wariant PL-Minitron z polskim tokenizerem (mniej tokenów na ten sam tekst). Bielik-4.5B v3 (polski tokenizer APT4, szac. ok. 1,5 raza szybsze generowanie niż Bocian) — kandydat na mały model kaskady także bez karty graficznej, na rdzeniach usług obok Bociana ([docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3; [docs/optymalizacja.md](docs/optymalizacja.md)). |
| 2.76 | 2026-12-21 | Sekcja 6 pkt 18: zestaw testów modeli lokalnych [bench/llm](bench/llm/README.md) (decyzja Przemka: najpierw `llama-bench`, potem jakość) — Bocian S, Bielik-Minitron 7B v3.0 i Bielik-4.5B v3 w kwantyzacji jak Bocian (oficjalne IQ3_S albo najbliższa 3-bitowa; gdy brak — własne IQ3_S z macierzą ważności z polskiego tekstu); szybkość na serwerze w tokenach i słowach na sekundę, 16 zadań Alfreda (91 kontroli automatycznych) i raport do oceny na ślepo. |
| 2.77 | 2026-12-21 | Sekcja 6 pkt 18 — **wynik testu modeli lokalnych** ([docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3; [raport](bench/llm/results/report.md)): Bocian S IQ3_S 86/91 kontroli (94% bez narzędzi), jedyny z działającymi wywołaniami narzędzi; Bielik-Minitron 7B Q4_K_M 72/91 (88%), w słowach na sekundę wolniejszy od Bociana, zamiast wywołać narzędzie udaje wykonanie polecenia; Bielik-4.5B Q4_K_M 68/91 (83%), ok. 1,7–1,9 razy szybszy od Bociana, bezbłędna odmiana imion domowników, bez narzędzi; Q4_K_M = Q8_0 u Bielików, własne IQ3_S wyraźnie gorsze i wolniejsze (na Broadwellu IQ3_S czyta ok. 14 GB/s wag — to też ogranicza Bociana). Żaden model nie ustawił poprawnie „ukryj przed” dla niespodzianki — to pole z reguł i klasyfikatora, nie z modelu. Rekomendacja: Bocian zostaje modelem ciągłym (następny krok: przepakowanie IQ3_S do Q4_K_M dla szybkości), Bielik-4.5B Q4_K_M — kandydat na mały model kaskady, Minitron odpada. |
| 2.78 | 2026-12-21 | Sekcja 6 pkt 18 i pkt 3.3.A — **Bocian S przepakowany z IQ3_S do Q4_K_M** (`llama-quantize --allow-requantize`, 22,0 GB zamiast 18,4; [docs/cpu-numa.md](docs/cpu-numa.md), rozdz. 3): generowanie 12,4 tokena/s zamiast 9,4 (1,32 raza; szac. było 1,5–2), wczytywanie promptu 52 zamiast 45; treść odpowiedzi jak w IQ3_S — 86/91 kontroli po odczytaniu poprawionego JSON-u (raz poprawił się w trakcie odpowiedzi i oddał dwa bloki JSON, więc automatyczna ocena dała 73/91), narzędzia 9/9. Rekomendacja: model ciągły w Q4_K_M, JSON z gramatyką serwera albo z ostatniego poprawnego bloku; decyzja Przemka. |
| 2.79 | 2026-12-21 | Sekcja 6 pkt 25 — SMART dysku NVMe Newtona: bez ostrzeżeń, zapas komórek 100%, autotest zaliczony, ale 1 nienaprawiony błąd integralności danych, 22 niebezpieczne wyłączenia (bez PLP) i 49% zużycia po 73,8 TB; przepakowanie modelu zatrzymało Newtona na ok. 17 min, odczyt prosto z dysku 258 MB/s. Dysk nie jest uszkodzony, ale jest zużyty — wymiana zalecana przed przeniesieniem baz Alfreda; do sprawdzenia `zpool status -v` i scrub ([docs/newton-przygotowanie.md](docs/newton-przygotowanie.md), rozdz. 3.2). |
| 2.80 | 2026-12-21 | Sekcja 6 pkt 18 — **decyzja Przemka: model ciągły Bocian S w Q4_K_M przepakowanym z IQ3_S** (domyślny `BOCIAN_MODEL` w `deploy/alfred-vm`; oryginał IQ3_S zostaje na VM). Po teście usunięte pliki Minitrona i własnych IQ3_S Bielików; zostają Bocian, Bielik-4.5B Q4_K_M (kandydat na mały model kaskady) i Qwen3.8-27B (do testu modelu nocnego). |
| 2.81 | 2026-12-21 | Pkt 3.3.A: `llama.cpp` w używanych wersjach nie ma już `--mlock` — modele w Dockerze z `--load-mode mlock` (wagi w pamięci procesu przydzielanej przez `numactl` na węźle 1, więc bez czyszczenia pamięci podręcznej plików przy starcie), osadzenia Bociana w całości w RAM (`--lazy-mode off`, +11,5 GB), żeby przy generowaniu nie czytać z wolnego, wspólnego dysku. |
| 2.82 | 2026-12-21 | Pkt 3.3.A: modele w Dockerze z `--load-mode none` zamiast `mlock` — blokada w RAM się nie udała (`failed to mlock` bufora 15,8 GiB przy pierwszym starcie Bociana, 21.12) i jest tu zbyteczna: maszyna Alfreda nie ma swapu, więc pamięć procesu nie trafi na dysk, a `llama.cpp` i tak nie blokuje wag przepakowanych dla AVX2 (bufor `CPU_REPACK`). Bocian w Dockerze działa (Q4_K_M, poprawka autorów, węzeł 1; wczytanie 33 GB z dysku ok. 1 min). |
| 2.83 | 2026-12-22 | Pkt 3.3.A — **kontekst modelu lokalnego** (rozmowa z Przemkiem z 22.12): układ promptu od części stałej do zmiennej, stały początek w pamięci podręcznej `llama-server` (`--cache-ram`, punkty kontrolne dla modeli hybrydowych; do sprawdzenia z Bocianem) zamiast sesji tematycznych; prywatność — w stałym początku tylko fakty dozwolone w każdym trybie, historia ze znacznikiem trybu, ponowne sprawdzenie trybu przed mową; tryby domu przez narzędzia, potwierdzenie dżinglem bez drugiego przebiegu modelu, stałe polecenia bez modelu; prompt systemowy modelu lokalnego (propozycja Przemka z poprawkami). Pkt 3.3.A, tabela: zamiast `--cache-reuse` (przesuwanie KV, nie działa przy warstwach rekurencyjnych) pamięć podręczna serwera. |
| 2.84 | 2026-12-22 | Sekcja 5: **język repozytorium** (decyzja Przemka) — kod po angielsku, dokumentacja i treści dla domowników i modeli po polsku. Kod przetłumaczony bez zmiany działania: test modeli (`bench/llm/series.sh`, `evaluate.py`, `report.py`, wyniki w `bench/llm/results/`, przeniesione do nowych kluczy z tymi samymi wynikami), wdrożenie w VM 107, kod w `newton/` i generator planów z planem interaktywnym (`docs/plan/generate_plans.py`, `layers.json`, `interactive/`; obrazy PNG i działanie planu bez zmian). Odnośniki w tym dokumencie poprawione. |
| 2.85 | 2026-12-22 | **Prompty i umiejętności w repozytorium** (prośba Przemka): katalog [prompts/](prompts/README.md) — prompty systemowe (model lokalny głosem, zadania w tle, Gemini), fragmenty (ostatnia wiadomość z kontekstem tury, blok danych z zewnątrz) i 12 umiejętności w formacie *Agent Skills* ze schematami JSON dla gramatyki serwera (L2, zmiana tematu, fakty L3, streszczenia wiadomości, pilność, notatka głosowa, daty, sterowanie domem, Wingman, briefing, paragony, nocne porządkowanie wiedzy); `validate.py` sprawdza format. Pkt 3.3.A: prompt systemowy przeniesiony do `prompts/system/local-voice.md` (pierwsze zdanie jako krótka odpowiedź, znacznik `[MORE]` zamiast `[WIĘCEJ]` jak inne znaczniki dla kodu, blok danych z zewnątrz); w układzie promptu historia przed faktami do pytania (fakty zmieniają się przy każdym pytaniu); punkty kontrolne `llama-server` na początku każdej wiadomości użytkownika zamiast składania promptu co do tokenu. Pkt 3.3.B i 3.3.M: odesłania do `prompts/`. |
