# DESIGN DOCUMENT: Wydatki, media i lista zakupów

**Wersja:** 0.7 (propozycja; bez wyświetlaczy e-ink, które nie należą już do projektu Alfreda)  
**Data:** 2026-12-17  
**Powiązania:** [DESIGN.md](DESIGN.md) — pkt 1.2 (prywatność), 1.8, 1.12 (funkcje F18–F22), 1.13, 2.3 (rozliczenia mediów), 3.3.A, 3.3.J, 4.2, 4.3, sekcja 5 (moduł 14)

---

## 1. Cel i zakres

Alfred prowadzi domowy rejestr wydatków i pomaga w zakupach:
1. **Wydatki z paragonów i faktur** — zdjęcia, skany i pliki wysyłane na Signal oraz e-paragony z aplikacji sklepów; każda pozycja skategoryzowana.
2. **Koszty mediów** — gaz, prąd i woda szacowane na bieżąco ze zużycia w Home Assistant i porównywane z fakturami.
3. **Auta** — tankowania, spalanie, serwisy, przeglądy, ubezpieczenie.
4. **Lista zakupów i zapasy** — na podstawie paragonów spożywczych Alfred podpowiada, co kupić, i ostrzega, że coś może się kończyć.
5. **Pomysły na prezenty** — zbierane z rozmów i komunikatorów, podsuwane przed okazjami.
6. **Ostrzeżenia o nietypowych kosztach** — zamiast budżetów.

Wszystko działa lokalnie. Zdjęcia paragonów i faktur nie opuszczają infrastruktury; do Gemini mogą trafić tylko zestawienia, jak każde dane zsyntetyzowane (DESIGN.md, pkt 1.2).

## 2. Źródła danych

| Źródło | Jak trafia do Alfreda | Automatyzacja | Uwagi |
| :--- | :--- | :--- | :--- |
| **Paragony papierowe** (sklepy, stacje paliw, apteki, usługi) | zdjęcie albo skan wysłany do Alfreda na Signalu (rozmowa 1:1, pkt 1.5) | ręczne wysłanie, reszta automatyczna | odczyt lokalnym modelem z obsługą obrazu (rozdz. 3) |
| **Lidl Plus** (osobne konta Przemka i Marty) | import e-paragonów z obu kont przez nieoficjalne API (biblioteka `lidl-plus`, obsługuje Polskę) | automatycznie, np. co godzinę | każde z Was loguje się raz (w przeglądarce, z kodem SMS na swój telefon), co daje token odświeżania; paragon należy do właściciela konta. API jest nieoficjalne: bywa blokowane (błąd 403) albo zwraca błędy przy szczegółach paragonu, więc wymaga monitorowania (F17) i może przestać działać |
| **Moja Biedronka** (osobne konta) | e-paragon pobrany w aplikacji jako **JSON** (albo PDF) i udostępniony Alfredowi na Signalu — każde ze swojego konta | półautomatyczne: „Udostępnij” w aplikacji | Biedronka nie ma publicznego API. JSON to źródłowy plik z kasy z dokładnymi pozycjami — bez odczytu obrazu. E-paragony są na koncie przez 3 lata |
| **Aplikacje innych sieci** z e-paragonami | plik PDF albo JSON, jeśli aplikacja pozwala go udostępnić; inaczej zrzut ekranu | półautomatyczne | zrzut ekranu odczytywany jak zdjęcie paragonu |
| **E-mail:** faktury (Tauron, myORLEN, internet), naliczenia i rozliczenia wspólnoty, zamówienia i zwroty z Allegro i Amazona | wybrane wiadomości przekazywane regułami ze skrzynek Przemka i Marty do osobnej skrzynki Alfreda (rozdz. 2.1); pojedyncze pliki można też wysłać na Signalu | automatycznie | PDF z warstwą tekstu odczytujemy bez modelu z obsługą obrazu; zamówienia — z treści wiadomości |
| **Zużycie mediów** | Home Assistant: pomiar energii na 3 fazach w rozdzielni i gazomierz; wodomierz — po integracji (rozdz. 5) (DESIGN.md, pkt 2.2 i 2.3) | automatycznie | koszty liczone ze stawek (rozdz. 5) |
| **Głos i tekst** | *„Alfred, zapisz: fryzjer 80 zł”*, *„zatankowałem 42 litry, przebieg 123 456”* | ręczne | dla wydatków bez paragonu |

Na później (nie w pierwszej wersji): import wyciągu z banku z pliku CSV — bez zewnętrznych agregatorów bankowych, bo przekazywałyby dane konta firmie trzeciej.

### 2.1. Poczta e-mail

**Zalecane: osobna skrzynka Alfreda.** Reguły w skrzynkach Przemka i Marty (np. filtr Gmaila z akcją „Przekaż do”) przekazują Alfredowi tylko wiadomości od wybranych nadawców, z wybranymi tematami: Tauron, myORLEN, dostawca internetu, zarządca wspólnoty, Allegro, Amazon. Alfred nie ma dostępu do Waszych skrzynek, a Wy decydujecie, co dostaje.

* **Właściciel wiadomości** wynika z adresu z plusem: reguły Przemka przekazują na `alfred+przemek@…`, reguły Marty — na `alfred+marta@…`. Zamówienie z Allegro ze skrzynki Marty należy więc do niej i podlega zasadom prezentów (rozdz. 4.1).
* **Konektor:** izolowany kontener Docker na Newtonie (VM 107, profil `bridges`) pobiera pocztę przez IMAP (TLS), tylko ze skrzynki Alfreda. Po imporcie wiadomości są z niej usuwane (np. po 7 dniach). Alfred nie wysyła e-maili.
* **Weryfikacja nadawcy:** przetwarzane są tylko wiadomości od nadawców z listy, z poprawnym podpisem domeny (DKIM, a po przekazaniu w razie potrzeby ARC). Nadawcę bez podpisu (np. małego zarządcę) można dopisać ręcznie, z dokładnym adresem. Pozostałe wiadomości Alfred pomija.
* **Odczyt:** faktury i rozliczenia w PDF trafiają do przetwarzania dokumentów (rozdz. 3); potwierdzenia zamówień i zwroty z Allegro i Amazona Alfred odczytuje z treści wiadomości (parsery szablonów, zapasowo model w tle). Załączniki są otwierane w izolowanym kontenerze bez dostępu do sieci. Jeśli dostawca przysyła tylko link do serwisu klienta, Alfred prosi o plik — nie loguje się do serwisów.
* **Terminy płatności i przelewy:** z faktury Alfred bierze kwotę, termin, odbiorcę, numer konta i tytuł. Rachunki wspólne płaci Przemek, zwykle kilkoma przelewami naraz, więc przypomnienia dostaje tylko on. Przed jego zwykłym dniem płatności Alfred wysyła na Signalu **zestawienie przelewów**: odbiorca, numer konta (sprawdzony z poprzednimi fakturami), kwota, tytuł i termin, a do każdej pozycji kod QR w standardzie ZBP (w aplikacji banku „Skanuj i płać”, np. z ekranu komputera). Odpowiedź *„zapłacone”* zamyka całe zestawienie albo wybrane pozycje; niezapłacony rachunek wraca 2 dni przed terminem. Prąd jest rozliczany dwa razy w roku, więc Alfred z wyprzedzeniem zapowiada kwotę następnej faktury; gaz — co miesiąc. Zestawienie powstaje lokalnie, bez Gemini.
* **Fałszywe faktury:** gdy numer konta różni się od poprzednich faktur tego dostawcy, Alfred ostrzega na Signalu i nie zapisuje rachunku bez potwierdzenia.
* **Historia:** starsze faktury (np. z ostatnich 12 miesięcy) można przekazać jednorazowo ręcznie — porównania i prognozy zadziałają od razu.

**Dlaczego nie „Gemini czyta maile”:** aplikacja Gemini na telefonie potrafi przeszukiwać Gmaila, ale to osobna usługa dla Was. Alfred korzysta z Gemini API, które nie ma dostępu do Waszych skrzynek — połączenie z pocztą Alfred i tak musiałby zbudować sam (Gmail API albo IMAP) i przekazywać Gemini treść wiadomości. Dostępu do całej skrzynki nie dajemy, bo:
1. do Gemini trafiałaby surowa treść e-maili — wbrew zasadzie z DESIGN.md, pkt 1.2;
2. Alfred miałby wgląd w całą korespondencję, także Marty;
3. e-maile piszą obcy: model, który je czyta i jednocześnie steruje domem, łatwo zmanipulować treścią wiadomości (wstrzykiwanie poleceń, DESIGN.md, U20);
4. faktury lokalnie odczytuje się za darmo, a w Gemini każda wiadomość kosztowałaby tokeny.

Do własnych pytań o pocztę (*„znajdź maila od…”*) możecie używać aplikacji Gemini bezpośrednio, poza Alfredem.

## 3. Przetwarzanie dokumentów

```mermaid
flowchart LR
    S["Signal: zdjęcie, PDF, JSON"] --> Q["Kolejka dokumentów"]
    L["Lidl Plus (API)"] --> Q
    E["E-mail (skrzynka Alfreda)"] --> Q
    Q --> X{"Rodzaj"}
    X -- "JSON z aplikacji" --> P["Parser"]
    X -- "PDF z tekstem" --> T["Tekst z PDF i model w tle"]
    X -- "zdjęcie lub skan" --> V["Model z obsługą obrazu (CPU)"]
    P --> W["Kontrola poprawności i duplikatów"]
    T --> W
    V --> W
    W --> N["Nazwy produktów, sklep, kategorie, zakres"]
    N --> C["Potwierdzenie na Signalu"]
    N --> DB["Rejestr wydatków"]
```

1. **Przyjęcie:** plik trafia do lokalnego magazynu (Newton albo QNAP) z właścicielem (kto przysłał, czyje konto Lidl Plus albo z czyjej skrzynki przekazano e-mail) i źródłem. Oryginał zostaje tylko lokalnie.
2. **Odczyt:**
   * **JSON z aplikacji** (Lidl Plus, Moja Biedronka) — bezpośrednio, bez modeli;
   * **PDF z warstwą tekstu** — wyciągnięcie tekstu i model w tle, który układa go w strukturę;
   * **zdjęcie albo skan** — model językowy z obsługą obrazu na CPU Newtona (gniazdo 2), który zwraca JSON: sklep, NIP, data i godzina, pozycje (nazwa, ilość, cena, rabat, stawka VAT), suma, forma płatności.
     * Najprościej, gdy sam model w tle ma wariant z obsługą obrazu (np. Qwen3-VL-30B-A3B — ta sama architektura MoE co model w tle z DESIGN.md, pkt 3.3.A; w `llama.cpp` z dodatkowym plikiem `mmproj`). Wtedy drugi model w pamięci nie jest potrzebny. Inaczej — mniejszy, osobny model (np. Qwen3-VL 8B).
     * Zapasowo: klasyczny OCR (np. PaddleOCR) i model tekstowy.
     * Czas: ok. 2–5 min na paragon (do zmierzenia; zdjęcie zmniejszane do rozdzielczości wystarczającej do odczytu). To praca w tle, nikt na nią nie czeka.
3. **Kontrola poprawności:**
   * suma pozycji po rabatach = suma paragonu;
   * suma kontrolna NIP-u, sensowna data, stawki VAT (A, B, C…);
   * **duplikaty:** ten sam paragon wysłany dwa razy albo jednocześnie zdjęciem i z Lidl Plus rozpoznajemy po sklepie, dacie z godziną i sumie (oraz skrócie pliku). Zostaje jeden wpis, z lepszego źródła (JSON przed zdjęciem);
   * przy niezgodności albo niskiej pewności Alfred pyta na Signalu (*„Nie odczytałem dwóch pozycji — czy to «ser gouda» za 8,99 zł?”*).
4. **Normalizacja:**
   * **sklep** — po NIP-ie i nazwie (np. wszystkie Biedronki jako jeden sklep z kategorią „spożywcze”);
   * **produkt** — skróty z paragonu zamieniane na nazwy produktów (np. „MLEKO LAC.3,2%1L” → „mleko 3,2% 1 l”, grupa „mleko”). Tabela mapowań rośnie z czasem: nowe skróty proponuje model w tle, poprawki domowników stają się regułami.
5. **Kategorie i zakres** — rozdz. 4.
6. **Potwierdzenie** na Signalu, np. *„Biedronka, 12.12, 187,43 zł: spożywcze 152,10 zł, chemia 23,99 zł, kot 11,34 zł — wspólne.”* Odpowiedź (*„ok”*, *„to prezent”*, *„to prywatne”*, *„karma to kot, nie spożywcze”*) zatwierdza albo poprawia wpis i uczy reguły. Do potwierdzenia albo końca okna na poprawkę paragon widzi tylko wysyłający (rozdz. 4.1).
7. **Gwarancje:** paragony za sprzęt (elektronika, AGD, narzędzia) Alfred oznacza jako dowód zakupu i na życzenie przypomina przed końcem dwuletniej odpowiedzialności sprzedawcy. Trafiają też do archiwum dokumentów (F10). Zdjęcie chroni przed wyblaknięciem papieru termicznego.

## 4. Kategorie i zakres widoczności

| Kategoria | Przykłady | Domyślny zakres |
| :--- | :--- | :--- |
| spożywcze | nabiał, pieczywo, mięso, warzywa i owoce, napoje, słodycze | `HOUSEHOLD` |
| chemia i higiena | środki czystości, kosmetyki codzienne | `HOUSEHOLD` |
| dziecko (Romek) | pieluchy, ubranka, zabawki, przedszkole | `HOUSEHOLD` |
| kot | karma, żwirek, weterynarz | `HOUSEHOLD` |
| media | prąd, gaz, woda i ścieki, internet, telefon | `HOUSEHOLD` |
| mieszkanie | opłaty dla wspólnoty: części wspólne, fundusz remontowy, śmieci | `HOUSEHOLD` |
| auto | paliwo, serwis, przeglądy, ubezpieczenie, parkingi | `HOUSEHOLD` |
| dom | wyposażenie, naprawy, narzędzia | `HOUSEHOLD` |
| zdrowie | apteka, lekarze | `PRIVATE:<właściciel>` |
| ubrania dorosłych, elektronika, hobby, rozrywka, restauracje, prezenty, inne | | `PRIVATE:<właściciel>` |

* **Zasada *Fail-Safe Private*** (DESIGN.md, pkt 1.2): gdy kategoria jest niepewna, wpis trafia do sejfu właściciela. Domownik może zmienić zakres jednym poleceniem (*„ten paragon jest wspólny”*).
* **Prezenty** — rozdz. 4.1.
* **Kategorie są dwupoziomowe:** paragon dostaje kategorię sklepu (np. stacja paliw → auto), a każda pozycja — własną (paragon z hipermarketu rozkłada się na spożywcze, chemię, kota i dom).

### 4.1. Prezenty i inne wydatki w sejfie

Prezent dla małżonka jest w sejfie kupującego: druga osoba nie dowie się od Alfreda, czy, kiedy, gdzie i za ile go kupiono. To samo dotyczy każdego wydatku, który domownik oznaczy jako prywatny.

| Prezent dla | Zakres | Kto widzi |
| :--- | :--- | :--- |
| Marty (kupuje Przemek) albo Przemka (kupuje Marta) | sejf kupującego, flaga `GIFT` | tylko kupujący |
| Romka (od rodziców, np. od Mikołaja) | `HOUSEHOLD`, flaga `HIDE_FROM_CHILDREN` | oboje rodzice; nigdy na głos przy dzieciach |
| innych osób (rodzina, znajomi) | sejf kupującego; *„prezent od nas”* → `HOUSEHOLD` | kupujący albo oboje |

**Jak prezent trafia do sejfu:**
1. **Oznaczenie na Signalu:** zdjęcie z dopiskiem *„prezent dla Marty”* (albo *„do sejfu”*) albo odpowiedź na potwierdzenie (*„to prezent”*). Głosem najlepiej w trybie `SOLO_<kupujący>` — przy innych osobach i tak usłyszą polecenie; Alfred potwierdza wtedy tylko dżinglem.
2. **Okno na poprawkę:** nowy paragon (zdjęcie, plik, e-mail albo import z Lidl Plus) przez pierwsze 12 h widzi tylko wysyłający albo właściciel konta w aplikacji lub skrzynki. Potwierdzenie (*„ok”*) udostępnia część wspólną od razu. Długość okna można ustawić osobno dla każdego domownika.
3. **Okresy prezentowe:** przez ok. 4 tygodnie przed urodzinami, imieninami i rocznicą (daty z kalendarza albo z sejfu) oraz przed walentynkami, Dniem Kobiet, Mikołajkami i świętami pozycje typowe dla prezentów (kwiaty, alkohol, słodycze, kosmetyki, biżuteria, ubrania, książki, elektronika, dekoracje, zabawki) nie stają się wspólne same, także po końcu okna. Alfred pyta kupującego (*„Świeca za 89 zł — wspólne czy prezent?”*).
4. **Plany z sejfu:** jeśli w sejfie kupującego jest plan prezentu (np. *„kupić Marcie kolczyki”*), pasująca pozycja trafia do sejfu sama (lokalny model w tle).
5. ***Fail-Safe Private*:** niepewna kategoria → sejf kupującego (rozdz. 4).

**Bez śladów** — z tego, co widzi druga osoba, nie da się wywnioskować zakupu:
* **paragon mieszany** (np. zakupy spożywcze i perfumy): druga osoba widzi tylko pozycje wspólne i ich sumę — bez sumy paragonu, kwoty płatności, liczby pozycji i bez pozycji „inne”;
* **paragon w całości prywatny** nie pojawia się w żadnym widoku wspólnym — ani jako wpis ukryty, ani w liczbie paragonów;
* **oryginał** (zdjęcie, PDF, JSON) druga osoba widzi tylko wtedy, gdy wszystkie pozycje są wspólne;
* **sumy, budżety, statystyki, listy sklepów i produktów oraz historia cen** powstają wyłącznie z wpisów widocznych dla pytającego — sklep, w którym kupiono tylko prezent, w widoku Marty nie istnieje;
* **statystyka zapasów** (rozdz. 7) liczy tylko pozycje wspólne, więc czekolada kupiona na prezent nie zmieni sugestii;
* Alfred **nie wspomina** drugiej osobie o istnieniu wpisów w sejfie: mówi o „wydatkach wspólnych”, a nie „pominąłem prywatne”;
* **raport miesięczny** dla obojga powstaje po zamknięciu okien na poprawkę; część prywatna idzie osobno do właściciela.

**Granice:** Alfred ukrywa tylko to, co sam przetwarza. Prezent mogą zdradzić: wspólne konto bankowe albo karta, wspólne konto w aplikacji sklepu, wspólna skrzynka e-mail, konto w sklepie internetowym i powiadomienia o paczkach. Na prezenty najlepiej używać własnej karty i własnego konta w aplikacji (albo żadnego).

### 4.2. Pomysły na prezenty (F22)

Alfred zbiera pomysły na prezenty i podsuwa je przed okazjami.

* **Skąd:** z rozmów w domu (lokalny model w tle wyłapuje je przy syntezie L2 i klasyfikacji faktów: *„chciałabym…”*, *„przydałby mi się…”*, coś się zepsuło, nowe zainteresowanie), z komunikatorów kupującego (np. link do produktu wysłany przez Martę Przemkowi) i z pomysłów zapisanych ręcznie (*„zapisz pomysł na prezent dla Marty: …”*).
* **Granice źródeł:**
  * zawsze: to, co Alfred i tak może pokazać kupującemu — rozmowy, przy których był, jego własne komunikatory i wspólna pamięć domu;
  * **rozmowy w domu pod nieobecność kupującego — za zgodą obojga** (Przemek: tak; domyślnie wyłączone do zgody Marty, DESIGN.md sekcja 6 pkt 8), w obie strony. Alfred wyodrębnia wtedy sam pomysł (rzecz, której ktoś sobie życzy) i podaje go bez cytatu, źródła i daty; reszta rozmowy zostaje tam, gdzie była (np. w sejfie);
  * nigdy: wpisy, które obdarowywana osoba sama zapisała w swoim sejfie; wszystko ukryte przed kupującym (`hidden_from`), w tym plany prezentów dla niego samego; tematy wrażliwe (zdrowie, finanse, sprawy intymne, konflikty); wypowiedzi z prośbą o dyskrecję (*„nie mów Przemkowi”*); rozmowy w trybie prywatnym (wtedy Alfred i tak nie słucha).
* **Gdzie:** pomysły dla małżonka trafiają do sejfu kupującego (flaga `GIFT`, ukryte przed obdarowywanym); pomysły dla Romka (np. z jego próśb) są wspólne, z flagą `HIDE_FROM_CHILDREN`; dla rodziny i znajomych — do sejfu tego, kto słyszał, albo wspólne, jeśli słyszeliście oboje.
* **Kiedy:** bez powiadomień w chwili usłyszenia (zegarek może zobaczyć druga osoba). Zestawienie przychodzi kanałem prywatnym na początku okresu prezentowego (rozdz. 4.1: ok. 4 tygodnie przed okazją) albo na pytanie (*„Alfred, masz pomysł na prezent dla Marty?”* — na Signalu albo w trybie `SOLO_<kupujący>`).
* **Zestawienie:** pomysł (a gdy kupujący był przy rozmowie — także kiedy i w jakiej sytuacji padł, bez dosłownych cytatów), orientacyjna cena (wyszukiwarka, zapytanie bez danych osobowych) i historia prezentów — co, kiedy i za ile (z wydatków z flagą `GIFT`), żeby się nie powtarzać.
* **Uczenie się:** *„to nie jest pomysł”* usuwa wpis, a kupiony prezent zamyka pomysł. Pomysły nie znikają na podstawie prywatnych zakupów obdarowywanej osoby — to też byłby ślad (rozdz. 4.1).

## 5. Koszty mediów i opłaty za mieszkanie

| Medium | Kto rozlicza | Zużycie z HA | Koszt |
| :--- | :--- | :--- | :--- |
| prąd | Tauron, taryfa **G13** (trzy strefy) | kWh z pomiaru 3 faz w rozdzielni, rozdzielone na strefy według godzin | kWh w każdej strefie × (energia + dystrybucja dla strefy) + opłaty stałe (abonamentowa, stała sieciowa, mocowa i inne) + VAT |
| gaz | myORLEN (dawniej PGNiG), sieć PSG | m³ z gazomierza | m³ × współczynnik konwersji kWh/m³ (z faktury) × (paliwo + dystrybucja) + opłaty stałe + VAT |
| woda i ścieki | wspólnota przez zarządcę: miesięczne zaliczki i okresowe rozliczenie według wodomierza ze zdalnym odczytem | m³ z wodomierza — po integracji z HA; do tego czasu tylko z rozliczeń wspólnoty | m³ × stawka za wodę i ścieki z naliczenia wspólnoty |
| części wspólne, fundusz remontowy, śmieci | wspólnota przez zarządcę | — | stałe miesięczne kwoty z naliczenia (śmieci we Wrocławiu — od liczby mieszkańców) |

* **Strefy G13** (Tauron, dni robocze): szczyt przedpołudniowy 7:00–13:00; szczyt popołudniowy — latem (1.04–30.09) 19:00–22:00, zimą 16:00–21:00; pozostałe godziny są najtańsze. Soboty, niedziele i święta w całości w strefie najtańszej. Godziny trzymamy w konfiguracji (mogą się zmienić), ceny — z faktury.
* **Stawki i opłaty** zapisujemy z datą obowiązywania. Źródłem są faktury i naliczenia z e-maila (rozdz. 2.1); nowe stawki domownik zatwierdza.
* **Naliczenie wspólnoty** (stała miesięczna kwota z podziałem na składniki) Alfred zapisuje co miesiąc jako wydatki wspólne — woda i ścieki w kategorii „media”, reszta w „mieszkanie” — i zauważa zmianę wysokości.
* **Szacunek** dzienny, miesięczny i na cały okres rozliczeniowy, z prognozą do końca okresu.
* **Prognoza rozliczenia:** prąd jest rozliczany dwa razy w roku, gaz bywa fakturowany prognozowo, a woda zaliczkowo. Alfred z wyprzedzeniem zapowiada kwotę następnej faktury za prąd i zestawia wpłaty z faktycznym zużyciem, żeby przewidzieć dopłatę albo zwrot (*„Faktura za prąd w marcu wyjdzie ok. 1300 zł”*). Przed okresem odczytu przypomina o samoodczycie gazomierza w eBOK albo w aplikacji myORLEN, z gotowym stanem z HA (sam się tam nie loguje).
* **Integracja wodomierza (planowana, zrobi ją Przemek):** wodomierz ze zdalnym odczytem nadaje zwykle przez radio (wireless M-Bus, 868 MHz). Odbiornik: ESP32 z modułem CC1101 i komponentem wM-Bus w ESPHome albo odbiornik RTL-SDR z dodatkiem `wmbusmeters` do HA, w zasięgu radiowym wodomierza. Potrzebny jest numer wodomierza, a gdy ramki są szyfrowane — klucz AES od zarządcy albo instalatora. Do tego czasu koszty wody wynikają tylko z naliczeń i rozliczeń wspólnoty, a wykrywanie wycieku w nocy (F2) nie działa.
* **Porównanie z dokumentem:** gdy przyjdzie faktura albo rozliczenie, Alfred zestawia je z szacunkiem i z odczytami z HA (zużycie prądu w strefach, stan wodomierza) i zgłasza różnice — np. błędny odczyt albo nowy cennik. Wbudowane liczenie kosztów w Home Assistant nie uwzględnia opłat stałych, dlatego Alfred liczy je sam. Wyniki może wystawiać jako czujniki HA do wykresów.
* **Podpowiedzi G13 (dodatek):** ile prądu i pieniędzy idzie w drogich strefach; propozycja przesunięcia zmywarki, pralki czy ładowania na tańsze godziny; bieżąca strefa na `Ulanzi` albo `E1002`.
* **Nietypowe zużycie (F2):** przepływ wody w nocy (możliwy wyciek), wzrost stałego poboru prądu, zużycie gazu nietypowe przy danej temperaturze na zewnątrz — gaz zużywa kocioł Viessmann (ogrzewanie podłogowe i ciepła woda, DESIGN.md, pkt 2.3), więc porównanie uwzględnia pogodę.

## 6. Auta: tankowania i serwisy

**Auta:** Audi A6 C7 Avant 2.0 TDI (2017) i Opel Astra H kombi 1.7 CDTI (2007), oba z silnikiem Diesla. Żadne nie jest połączone z Home Assistant ani nie ma aktywnej łączności z producentem (Audi — bez usług Audi connect), więc przebieg wpisujemy ręcznie.

* **Tankowanie:** paragon ze stacji (zdjęcie albo aplikacja) daje litry, cenę za litr, kwotę i stację. Przy pierwszych tankowaniach Alfred pyta na Signalu, które to auto (*„Audi czy Astra?”*), potem uczy się (kto tankuje, gdzie, ile litrów) i pyta tylko przy wątpliwościach.
* **Przebieg:** głosem, na Signalu (*„Audi, przebieg 123 456”*) albo zdjęciem licznika — model z obsługą obrazu odczyta liczbę. Między wpisami Alfred szacuje przebieg ze średniej dziennej, więc przypomnienia zależne od przebiegu działają bez ciągłego dopytywania.
* **Wyniki** dla każdego auta: spalanie (l/100 km), koszt na kilometr, wydatki na paliwo w miesiącu. Wyraźny wzrost spalania Alfred zgłasza jako możliwą usterkę (rozdz. 8).
* **Terminy:** OC (raz w roku), przegląd techniczny (oba auta co roku), wymiana opon (sezonowo), serwis olejowy i inne naprawy według faktur z serwisu (następny termin albo przebieg). Daty wystarczy podać raz albo wysłać zdjęcie polisy czy zaświadczenia z przeglądu. Alfred przypomina z wyprzedzeniem — o OC na tyle wcześnie, żeby zdążyć porównać oferty. Terminy trafiają do `03_RECURRING_AND_SEASONAL.md`.
* **Serwisy:** faktury z serwisu (olej, opony, naprawy, przeglądy) trafiają do kategorii „auto: serwis”, osobno dla każdego auta.

## 7. Lista zakupów i zapasy

**Gdzie jest lista:** lista zadań w Home Assistant (`todo.lista_zakupow`) — wspólna, widoczna w aplikacji HA na telefonach i na tablecie. Dopisywanie głosem (*„Alfred, dopisz masło do listy”*) obsługuje szybka ścieżka lokalna (DESIGN.md, pkt 3.2, krok 4): polskie zdania w orkiestratorze albo w Home Assistant i usługa `todo.add_item`, bez Gemini.

**Pozycje prywatne** (np. prezent) nie trafiają do listy w HA, bo widzą ją wszyscy użytkownicy aplikacji. Alfred zapisuje je w sejfie właściciela i przypomina o nich tylko jego kanałem prywatnym (np. na Signalu: *„dopisz mi prezent dla Marty”*).

**Jak Alfred przewiduje, że coś się kończy:**
1. Dla produktów kupowanych regularnie (np. co najmniej 3 razy w ostatnich 90 dniach) liczy typowy odstęp między zakupami i tempo zużycia (ilość ÷ odstęp).
2. Szacuje datę wyczerpania: ostatni zakup + ilość ÷ tempo.
3. Gdy ta data wypada przed najbliższymi zwykłymi zakupami (Alfred uczy się, w które dni robicie zakupy), dodaje produkt do listy jako **sugestię**.
4. Ważniejsze zapasy (karma i żwirek dla kota, rzeczy dla Romka, kawa) ostrzega wcześniej.

To czysta statystyka w bazie, bez modelu językowego — tania i przewidywalna. Liczy tylko pozycje wspólne (rozdz. 4.1). Kupione pozycje z listy Alfred odhacza na podstawie paragonu. **Na start** Alfred bierze historię z Lidl Plus (automatycznie) i starsze e-paragony z Biedronki, więc sugestie mogą działać od pierwszych dni.

**Uczenie się:**
* *„Mamy jeszcze”* albo odrzucenie sugestii — wydłuża szacowany odstęp;
* *„Alfred, skończyło się masło”* — dopisuje do listy i skraca odstęp;
* jednorazowe zakupy i produkty z promocji nie zaburzają statystyki.

**Przypomnienia:**
* poranny briefing (F6): *„Kończy się kawa i karma dla kota”*;
* gdy domownik wejdzie do sklepu (strefy w HA na podstawie lokalizacji telefonu, np. najbliższy Lidl i Biedronka) — lista na telefon;
* na pytanie: *„Alfred, co trzeba kupić?”*.

**Ceny:** historia cen produktów w sklepach pozwala podpowiedzieć, gdzie coś było ostatnio taniej (dodatek, nie w pierwszej wersji). Korzysta tylko z wpisów widocznych dla pytającego (rozdz. 4.1).

## 8. Ostrzeżenia o nietypowych kosztach

Zamiast budżetów Alfred sam zauważa, że coś kosztuje więcej niż zwykle:
* **kategorie w miesiącu** — wydatki od początku miesiąca w porównaniu z typowymi (mediana z ostatnich 6 miesięcy; dla kategorii sezonowych — ten sam okres rok wcześniej). Ostrzeżenie, gdy różnica jest duża, np. ponad 25% i ponad 200 zł;
* **pojedynczy wydatek** wyraźnie większy niż zwykle w tej kategorii albo w tym sklepie;
* **rachunki** — faktura wyższa niż prognoza albo niż rok wcześniej (gaz — przy podobnej temperaturze), nowa albo wyższa pozycja w naliczeniu wspólnoty;
* **auta** — wyższe niż zwykle spalanie albo koszt na kilometr.

Ostrzeżenia o wydatkach wspólnych dostaje tylko Przemek, o prywatnych — tylko właściciel. Idą kanałem prywatnym, najwyżej jedno na kategorię w miesiącu, a podsumowanie trafia też do raportu miesięcznego. Typowe poziomy Alfred liczy tylko z wpisów widocznych dla odbiorcy (rozdz. 4.1).

## 9. Interakcja — przykłady

| Kanał | Przykład |
| :--- | :--- |
| Signal | zdjęcie paragonu → po kilku minutach: podsumowanie z kategoriami i zakresem (rozdz. 3) |
| głos | *„Alfred, ile wydaliśmy w tym miesiącu na jedzenie?”* → *„Tysiąc dwieście czterdzieści złotych. To o osiem procent mniej niż w listopadzie.”* |
| głos | *„Alfred, co trzeba kupić?”* → *„Mleko, chleb i karmę dla kota. Listę wysłałem Ci na telefon.”* |
| głos | *„Alfred, ile zapłacimy za gaz w tym miesiącu?”* → szacunek i porównanie z zeszłym rokiem |
| głos | *„Alfred, ile pali auto w tym miesiącu?”* → średnie spalanie i koszt paliwa |
| głos | *„Alfred, co mamy do zapłacenia?”* → rachunki z kwotami i terminami |
| Signal, przed zwykłym dniem płatności | *„Do zapłacenia: gaz 312,40 zł (do 20.12), wspólnota 845,00 zł (do 15.12), internet 79,99 zł (do 22.12). Dane do przelewów i kody QR niżej.”* |
| Signal | *„Jedzenie w grudniu: 1650 zł do 15.12 — o 30% więcej niż zwykle.”* |
| Signal, 4 tygodnie przed urodzinami Marty | pomysły na prezent z historią poprzednich prezentów (rozdz. 4.2) |
| Signal, 1. dnia miesiąca | raport: wydatki według kategorii względem poprzedniego miesiąca, media, paliwo |

## 10. Prywatność i kanały

* **Tylko lokalnie:** zdjęcia, skany i pliki paragonów oraz faktur (mogą zawierać np. fragmenty numerów kart). Dopisane do listy `STRICT_LOCAL` w DESIGN.md, pkt 1.2.
* **Prezenty i inne wydatki w sejfie:** okno na poprawkę, okresy prezentowe i zasada „bez śladów” — rozdz. 4.1.
* **Pomysły na prezenty:** źródła i ich granice — rozdz. 4.2.
* **Zestawienie przelewów** z numerami kont powstaje lokalnie i idzie prosto na Signal Przemka, bez Gemini.
* **Dane zsyntetyzowane** (pozycje, sumy, zestawienia, lista zakupów) mogą trafić do Gemini w zakresie kanału odpowiedzi; dane z sejfu — tylko w zapytaniach właściciela (D1).
* **Kanały publiczne:**
  * zestawienia wydatków wspólnych — w trybach `SOLO_*` i `FAMILY` (przy dzieciach bez pozycji z flagą `HIDE_FROM_CHILDREN`); w pozostałych trybach Alfred odpowiada kanałem prywatnym (*„Wysłałem Ci na zegarek”*, pkt 1.2);
  * wydatki prywatne — na kanale publicznym tylko w trybie `SOLO_<właściciel>`;
  * lista zakupów — pozycje wspólne w trybach `SOLO_*`, `FAMILY` i `RELATIVES`, bez kategorii „zdrowie”; w pozostałych trybach nie jest czytana na głos.
* **E-mail:** Alfred ma dostęp tylko do własnej skrzynki, do której Wasze reguły przekazują wybrane wiadomości (rozdz. 2.1). Ich treść jest traktowana jak surowe wiadomości (`STRICT_LOCAL`); do rejestru trafiają tylko faktury, rozliczenia i zamówienia.
* **Konta Lidl Plus** (Przemka i Marty) obsługuje izolowany kontener Docker na Newtonie (VM 107, profil `bridges`) z dostępem do internetu tylko do serwerów Lidla. Tokeny odświeżania i dostęp do skrzynki Alfreda są sekretami poza repozytorium.
* **Przechowywanie:** oryginały paragonów i faktur — propozycja: 5 lat (gwarancje, reklamacje, rozliczenia); rejestr wydatków — do usunięcia przez właściciela; kopia zapasowa razem z bazami Alfreda (DESIGN.md, pkt 3.3.G).

## 11. Dane i narzędzia

Tabele (szczegóły w DESIGN.md, pkt 4.2): `expense_documents`, `receipts`, `receipt_items`, `merchants`, `products`, `expenses`, `bills`, `gift_ideas`, `utility_tariffs`, `utility_periods`, `vehicles`, `vehicle_log`, `shopping_suggestions`.

Narzędzia dla Gemini (DESIGN.md, pkt 4.3): `query_expenses`, `log_expense`, `get_bills`, `mark_bill_paid`, `get_gift_ideas`, `save_gift_idea`, `get_utility_costs`, `log_fuel`, `get_vehicle_stats`, `get_shopping_list`, `update_shopping_list`.

## 12. Zasoby

* **Odczyt zdjęć paragonów:** CPU Newtona, gniazdo 2.
  * Najlepiej ten sam model w tle w wariancie z obsługą obrazu — dochodzi tylko plik `mmproj` (ok. 1 GB). Osobny mniejszy model zająłby ok. 6–10 GB RAM (z 512 GB).
  * Kolejka z niższym priorytetem niż L2 i Wingman; ok. 2–5 min na paragon (do zmierzenia). Przy dużym obciążeniu paragony czekają do nocy.
* **Konektory Lidl Plus i poczty:** izolowane kontenery Docker w VM 107 na Newtonie (profil `bridges`, bez serwera Galileo).
* **Statystyka zapasów, koszty mediów, raporty:** zwykłe zapytania SQL i kod, bez modeli. GPU nie jest potrzebne.

## 13. Kolejność wdrożenia

Kroki 1–3 należą do etapu 4 planu z DESIGN.md (moduł 14), kroki 4–5 — do końca etapu 4.

1. Paragony ze zdjęć i JSON z Biedronki na Signalu, rejestr wydatków, kategorie i zakresy, prezenty w sejfie, potwierdzenia i poprawki.
2. Poczta (skrzynka Alfreda i reguły przekazywania): faktury, naliczenia i rozliczenia wspólnoty, zamówienia z Allegro i Amazona, terminy płatności i zestawienia przelewów (z kodami QR); koszty mediów (strefy G13, gaz, woda), prognozy rozliczeń, raport miesięczny.
3. Lista zakupów w HA, sugestie i ostrzeżenia o zapasach, dopisywanie głosem.
4. Lidl Plus (oba konta); auta (tankowania, przebieg, spalanie, terminy OC, przeglądów i serwisów); pomysły na prezenty; ostrzeżenia o nietypowych kosztach.
5. Dodatki: strefy sklepów z listą na telefonie, historia cen, podpowiedzi G13; po integracji wodomierza — koszty wody na bieżąco i wykrywanie wycieku (F2).

## 14. Scenariusze testowe

1. Wyblakły paragon termiczny → poprawne pozycje albo pytanie o niepewne pozycje; suma się zgadza.
2. Paragon z prezentem dla Marty wysłany przez Przemka → zakres `PRIVATE:przemek`; nie pojawia się w zestawieniach wspólnych ani na głos przy Marcie.
3. *„Ile wydaliśmy na jedzenie?”* przy gościach → odpowiedź na zegarek.
4. Karma dla kota kupowana co ok. 14 dni, ostatnio 13 dni temu → sugestia na liście i wzmianka w briefingu.
5. *„Mamy jeszcze”* → sugestia znika, odstęp się wydłuża.
6. Faktura za gaz → porównanie z szacunkiem, korekta stawek.
7. Lidl Plus przestaje odpowiadać → alert samokontroli (F17); reszta działa.
8. Ten sam paragon z Lidla wysłany jako zdjęcie i pobrany z Lidl Plus → jeden wpis.
9. Paragon z apteki wysłany przez Martę → zakres `PRIVATE:marta`; nie ma go w zestawieniach wspólnych ani w odpowiedziach dla Przemka.
10. Paragon mieszany (zakupy spożywcze i perfumy dla Marty) → Marta widzi tylko pozycje spożywcze i ich sumę; nie widzi sumy paragonu ani oryginału.
11. Marta pyta: *„Ile wydaliśmy w grudniu?”* i *„W jakich sklepach Przemek robił zakupy?”* → tylko wpisy wspólne; jubiler się nie pojawia, a Alfred nie wspomina o pominiętych wpisach.
12. Lidl Plus importuje paragon Przemka ze świecą trzy tygodnie przed urodzinami Marty → świeca nie staje się wspólna po 12 h; Alfred pyta Przemka na Signalu.
13. Marta pyta o cenę perfum, które Przemek kupił jej w prezencie → historia cen bez wpisów z sejfu Przemka.
14. Przemek wysyła paragon o 18:00, a Marta o 18:30 pyta: *„Ile wydaliśmy dziś?”* → bez tego paragonu (okno na poprawkę), chyba że Przemek już go potwierdził.
15. Faktura „od Tauronu” z innym numerem konta niż poprzednie → ostrzeżenie na Signalu; rachunek nie jest zapisany bez potwierdzenia.
16. Wiadomość od nadawcy spoza listy albo bez poprawnego podpisu → pominięta.
17. Zamówienie z Allegro ze skrzynki Przemka (perfumy) dwa tygodnie przed urodzinami Marty → nie staje się wspólne samo; Alfred pyta Przemka, czy to prezent.
18. Zużycie prądu w strefach G13 policzone z HA → zgodne z fakturą Tauronu (różnica do ok. 3%); większa różnica → zgłoszenie.
19. Rachunki za gaz, wspólnotę i internet z terminami w tym samym tygodniu → jedno zestawienie przelewów dla Przemka (Marta nic nie dostaje); *„zapłacone”* zamyka wszystkie.
20. Marta mówi przy kolacji, przy Przemku: *„przydałyby mi się nowe słuchawki”* → pomysł w sejfie Przemka, bez powiadomienia w tej chwili; pojawia się w zestawieniu 4 tygodnie przed jej urodzinami.
21. Marta mówi to samo przy siostrze, gdy Przemka nie ma w domu → pomysł trafia do sejfu Przemka, ale bez cytatu, źródła i daty (po zgodzie obojga na to źródło).
22. Wydatki na jedzenie w połowie miesiąca o 40% wyższe niż zwykle → jedno ostrzeżenie dla Przemka w tym miesiącu.
23. Marta mówi mamie w czasie jej wizyty, gdy Przemka nie ma: *„kupię Przemkowi zegarek”* → to plan prezentu Marty (jej sejf, ukryty przed Przemkiem); Przemek nie dostaje żadnej wskazówki.
24. Marta mówi przy gościu o sprawach zdrowotnych albo z prośbą *„nie mów Przemkowi”* → żaden pomysł nie powstaje.
25. Marta rozmawia przez telefon, także o prezentach → nic nie trafia do L1, L2, L3 ani do `gift_ideas` (DESIGN.md pkt 1.10).

## 15. Pytania

1. ~~Aplikacje sklepów~~ — Lidl Plus i Moja Biedronka, osobne konta Przemka i Marty.
2. ~~Poczta~~ — tak: faktury za media i internet, rozliczenia wspólnoty, Allegro, Amazon (rozdz. 2.1).
3. ~~Dostawcy mediów~~ — Tauron (G13), myORLEN (dawniej PGNiG), woda przez wspólnotę (wodomierz ze zdalnym odczytem); do zarządcy idą też opłaty za części wspólne, śmieci i fundusz remontowy.
4. ~~Auto~~ — dwa auta: Audi A6 C7 Avant 2.0 TDI (2017) i Opel Astra H kombi 1.7 CDTI (2007), bez HA i bez Audi connect; przebieg ręcznie.
5. ~~Domyślne zakresy~~ — zostają jak w rozdz. 4.
6. ~~Lista zakupów~~ — w Home Assistant, bez innej aplikacji.
7. ~~Budżety~~ — nie; zamiast nich ostrzeżenia o nietypowych kosztach (rozdz. 8).
8. ~~Okresy prezentowe~~ — przyjęte domyślnie: daty z kalendarza Google i z sejfu, 4 tygodnie przed okazją, okno na poprawkę 12 h (do zmiany).
9. ~~Poczta~~ — Gmail u obojga; osobna skrzynka Alfreda — tak (rozdz. 2.1).
10. ~~Płatności~~ — płaci Przemek, zwykle kilkoma przelewami naraz; prąd dwa razy w roku, gaz co miesiąc ręcznie.
11. ~~Wodomierz~~ — jeszcze nie jest w HA; Przemek zintegruje go później (rozdz. 5).
12. ~~Pomysły z rozmów pod nieobecność kupującego~~ — tak, za zgodą obojga (rozdz. 4.2); Przemek się zgodził, zgoda Marty — DESIGN.md sekcja 6 pkt 8.
13. ~~Ostrzeżenia dla Marty~~ — nie; ostrzeżenia o wydatkach wspólnych dostaje tylko Przemek.
