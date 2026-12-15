# DESIGN DOCUMENT: Wydatki, media i lista zakupów

**Wersja:** 0.3 (propozycja)  
**Data:** 2026-12-15  
**Powiązania:** [DESIGN.md](DESIGN.md) — pkt 1.2 (prywatność), 1.8, 1.12 (funkcje F18–F21), 1.13, 2.3 (rozliczenia mediów), 3.3.A, 3.3.J, 4.2, 4.3, sekcja 5 (moduł 13)

---

## 1. Cel i zakres

Alfred prowadzi domowy rejestr wydatków i pomaga w zakupach:
1. **Wydatki z paragonów i faktur** — zdjęcia, skany i pliki wysyłane na Signal oraz e-paragony z aplikacji sklepów; każda pozycja skategoryzowana.
2. **Koszty mediów** — gaz, prąd i woda szacowane na bieżąco ze zużycia w Home Assistant i porównywane z fakturami.
3. **Auto** — tankowania, spalanie, serwisy, przeglądy.
4. **Lista zakupów i zapasy** — na podstawie paragonów spożywczych Alfred podpowiada, co kupić, i ostrzega, że coś może się kończyć.

Wszystko działa lokalnie. Zdjęcia paragonów i faktur nie opuszczają infrastruktury; do Gemini mogą trafić tylko zestawienia, jak każde dane zsyntetyzowane (DESIGN.md, pkt 1.2).

## 2. Źródła danych

| Źródło | Jak trafia do Alfreda | Automatyzacja | Uwagi |
| :--- | :--- | :--- | :--- |
| **Paragony papierowe** (sklepy, stacje paliw, apteki, usługi) | zdjęcie albo skan wysłany do Alfreda na Signalu (rozmowa 1:1, pkt 1.5) | ręczne wysłanie, reszta automatyczna | odczyt lokalnym modelem z obsługą obrazu (rozdz. 3) |
| **Lidl Plus** (osobne konta Przemka i Marty) | import e-paragonów z obu kont przez nieoficjalne API (biblioteka `lidl-plus`, obsługuje Polskę) | automatycznie, np. co godzinę | każde z Was loguje się raz (w przeglądarce, z kodem SMS na swój telefon), co daje token odświeżania; paragon należy do właściciela konta. API jest nieoficjalne: bywa blokowane (błąd 403) albo zwraca błędy przy szczegółach paragonu, więc wymaga monitorowania (F17) i może przestać działać |
| **Moja Biedronka** (osobne konta) | e-paragon pobrany w aplikacji jako **JSON** (albo PDF) i udostępniony Alfredowi na Signalu — każde ze swojego konta | półautomatyczne: „Udostępnij” w aplikacji | Biedronka nie ma publicznego API. JSON to źródłowy plik z kasy z dokładnymi pozycjami — bez odczytu obrazu. E-paragony są na koncie przez 3 lata |
| **Aplikacje innych sieci** z e-paragonami | plik PDF albo JSON, jeśli aplikacja pozwala go udostępnić; inaczej zrzut ekranu | półautomatyczne | zrzut ekranu odczytywany jak zdjęcie paragonu |
| **E-mail:** faktury (Tauron, myORLEN, internet), naliczenia i rozliczenia wspólnoty, zamówienia i zwroty z Allegro i Amazona | wybrane wiadomości przekazywane regułami ze skrzynek Przemka i Marty do osobnej skrzynki Alfreda (rozdz. 2.1); pojedyncze pliki można też wysłać na Signalu | automatycznie | PDF z warstwą tekstu odczytujemy bez modelu z obsługą obrazu; zamówienia — z treści wiadomości |
| **Zużycie mediów** | Home Assistant: pomiar energii na 3 fazach w rozdzielni, gazomierz i wodomierz (DESIGN.md, pkt 2.2 i 2.3) | automatycznie | koszty liczone ze stawek (rozdz. 5) |
| **Głos i tekst** | *„Alfred, zapisz: fryzjer 80 zł”*, *„zatankowałem 42 litry, przebieg 123 456”* | ręczne | dla wydatków bez paragonu |

Na później (nie w pierwszej wersji): import wyciągu z banku z pliku CSV — bez zewnętrznych agregatorów bankowych, bo przekazywałyby dane konta firmie trzeciej.

### 2.1. Poczta e-mail

**Zalecane: osobna skrzynka Alfreda.** Reguły w skrzynkach Przemka i Marty (np. filtr Gmaila z akcją „Przekaż do”) przekazują Alfredowi tylko wiadomości od wybranych nadawców, z wybranymi tematami: Tauron, myORLEN, dostawca internetu, zarządca wspólnoty, Allegro, Amazon. Alfred nie ma dostępu do Waszych skrzynek, a Wy decydujecie, co dostaje.

* **Właściciel wiadomości** wynika z adresu z plusem: reguły Przemka przekazują na `alfred+przemek@…`, reguły Marty — na `alfred+marta@…`. Zamówienie z Allegro ze skrzynki Marty należy więc do niej i podlega zasadom prezentów (rozdz. 4.1).
* **Konektor:** kontener LXC na Galileo pobiera pocztę przez IMAP (TLS), tylko ze skrzynki Alfreda. Po imporcie wiadomości są z niej usuwane (np. po 7 dniach). Alfred nie wysyła e-maili.
* **Weryfikacja nadawcy:** przetwarzane są tylko wiadomości od nadawców z listy, z poprawnym podpisem domeny (DKIM, a po przekazaniu w razie potrzeby ARC). Nadawcę bez podpisu (np. małego zarządcę) można dopisać ręcznie, z dokładnym adresem. Pozostałe wiadomości Alfred pomija.
* **Odczyt:** faktury i rozliczenia w PDF trafiają do przetwarzania dokumentów (rozdz. 3); potwierdzenia zamówień i zwroty z Allegro i Amazona Alfred odczytuje z treści wiadomości (parsery szablonów, zapasowo model w tle). Załączniki są otwierane w izolowanym kontenerze bez dostępu do sieci. Jeśli dostawca przysyła tylko link do serwisu klienta, Alfred prosi o plik — nie loguje się do serwisów.
* **Terminy płatności:** z faktury Alfred bierze kwotę, termin i numer konta. Przypomina płacącemu (o rachunkach wspólnych — obojgu), chyba że rachunek idzie poleceniem zapłaty albo zleceniem stałym. Odpowiedź *„zapłacone”* zamyka przypomnienie.
* **Fałszywe faktury:** gdy numer konta różni się od poprzednich faktur tego dostawcy, Alfred ostrzega na Signalu i nie zapisuje rachunku bez potwierdzenia.
* **Historia:** starsze faktury (np. z ostatnich 12 miesięcy) można przekazać jednorazowo ręcznie — porównania i prognozy zadziałają od razu.

Alternatywa — dostęp tylko do odczytu do całej skrzynki (IMAP albo Gmail API) z filtrem w kodzie — jest prostsza w konfiguracji, ale daje Alfredowi techniczny dostęp do całej korespondencji. Nie zalecamy jej.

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

**Dodatek (opcjonalnie):** w sejfie pomysły na prezenty zapisywane przez kupującego (*„zapisz pomysł na prezent dla Marty: …”*), budżet okazji i historia (co, kiedy i za ile), żeby się nie powtarzać. Przed okazją przypomnienie kanałem prywatnym.

## 5. Koszty mediów i opłaty za mieszkanie

| Medium | Kto rozlicza | Zużycie z HA | Koszt |
| :--- | :--- | :--- | :--- |
| prąd | Tauron, taryfa **G13** (trzy strefy) | kWh z pomiaru 3 faz w rozdzielni, rozdzielone na strefy według godzin | kWh w każdej strefie × (energia + dystrybucja dla strefy) + opłaty stałe (abonamentowa, stała sieciowa, mocowa i inne) + VAT |
| gaz | myORLEN (dawniej PGNiG), sieć PSG | m³ z gazomierza | m³ × współczynnik konwersji kWh/m³ (z faktury) × (paliwo + dystrybucja) + opłaty stałe + VAT |
| woda i ścieki | wspólnota przez zarządcę: miesięczne zaliczki i okresowe rozliczenie według wodomierza ze zdalnym odczytem | m³ z wodomierza | m³ × stawka za wodę i ścieki z naliczenia wspólnoty |
| części wspólne, fundusz remontowy, śmieci | wspólnota przez zarządcę | — | stałe miesięczne kwoty z naliczenia (śmieci we Wrocławiu — od liczby mieszkańców) |

* **Strefy G13** (Tauron, dni robocze): szczyt przedpołudniowy 7:00–13:00; szczyt popołudniowy — latem (1.04–30.09) 19:00–22:00, zimą 16:00–21:00; pozostałe godziny są najtańsze. Soboty, niedziele i święta w całości w strefie najtańszej. Godziny trzymamy w konfiguracji (mogą się zmienić), ceny — z faktury.
* **Stawki i opłaty** zapisujemy z datą obowiązywania. Źródłem są faktury i naliczenia z e-maila (rozdz. 2.1); nowe stawki domownik zatwierdza.
* **Naliczenie wspólnoty** (stała miesięczna kwota z podziałem na składniki) Alfred zapisuje co miesiąc jako wydatki wspólne — woda i ścieki w kategorii „media”, reszta w „mieszkanie” — i zauważa zmianę wysokości.
* **Szacunek** dzienny, miesięczny i na cały okres rozliczeniowy, z prognozą do końca okresu.
* **Prognoza rozliczenia:** gaz bywa fakturowany prognozowo, a woda zaliczkowo. Alfred zestawia wpłaty z faktycznym zużyciem i zapowiada dopłatę albo zwrot (*„Przy obecnym zużyciu rozliczenie wody wyjdzie ok. 120 zł dopłaty”*). Przed okresem odczytu przypomina o samoodczycie gazomierza w eBOK albo w aplikacji myORLEN, z gotowym stanem z HA (sam się tam nie loguje).
* **Porównanie z dokumentem:** gdy przyjdzie faktura albo rozliczenie, Alfred zestawia je z szacunkiem i z odczytami z HA (zużycie prądu w strefach, stan wodomierza) i zgłasza różnice — np. błędny odczyt albo nowy cennik. Wbudowane liczenie kosztów w Home Assistant nie uwzględnia opłat stałych, dlatego Alfred liczy je sam. Wyniki może wystawiać jako czujniki HA do wykresów.
* **Podpowiedzi G13 (dodatek):** ile prądu i pieniędzy idzie w drogich strefach; propozycja przesunięcia zmywarki, pralki czy ładowania na tańsze godziny; bieżąca strefa na `Ulanzi` albo `E1002`.
* **Nietypowe zużycie (F2):** przepływ wody w nocy (możliwy wyciek), wzrost stałego poboru prądu, zużycie gazu nietypowe przy danej temperaturze na zewnątrz — gaz zużywa kocioł Viessmann (ogrzewanie podłogowe i ciepła woda, DESIGN.md, pkt 2.3), więc porównanie uwzględnia pogodę.

## 6. Auto: tankowania i serwisy

* **Integracja z HA:** auto ma aplikację producenta z integracją Home Assistant, więc przebieg (i zwykle poziom paliwa) przychodzi automatycznie. Skok poziomu paliwa oznacza tankowanie: Alfred łączy je z paragonem albo o niego prosi. Jeśli integracja podaje termin serwisu, przypomnienia biorą go stąd.
* **Tankowanie:** paragon ze stacji (zdjęcie albo aplikacja) daje litry, cenę za litr, kwotę i stację; przebieg — z HA. Gdy integracja nie działa, przebieg można podać głosem, na Signalu (*„przebieg 123 456”*) albo zdjęciem licznika.
* **Wyniki:** spalanie (l/100 km), koszt na kilometr, wydatki na paliwo w miesiącu.
* **Serwisy:** faktury z serwisu (olej, opony, naprawy, przeglądy) trafiają do kategorii „auto: serwis”. Przypomnienia o przeglądach, ubezpieczeniu i wymianie opon łączą się z `03_RECURRING_AND_SEASONAL.md`, a przypomnienia zależne od przebiegu — z historią tankowań (np. wymiana oleju co 15 tys. km).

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

## 8. Interakcja — przykłady

| Kanał | Przykład |
| :--- | :--- |
| Signal | zdjęcie paragonu → po kilku minutach: podsumowanie z kategoriami i zakresem (rozdz. 3) |
| głos | *„Alfred, ile wydaliśmy w tym miesiącu na jedzenie?”* → *„Tysiąc dwieście czterdzieści złotych. To o osiem procent mniej niż w listopadzie.”* |
| głos | *„Alfred, co trzeba kupić?”* → *„Mleko, chleb i karmę dla kota. Listę wysłałem Ci na telefon.”* |
| głos | *„Alfred, ile zapłacimy za gaz w tym miesiącu?”* → szacunek i porównanie z zeszłym rokiem |
| głos | *„Alfred, ile pali auto w tym miesiącu?”* → średnie spalanie i koszt paliwa |
| głos | *„Alfred, co mamy do zapłacenia?”* → rachunki z kwotami i terminami |
| Signal | *„Faktura Tauronu: 213,45 zł, termin 20.12. Przypomnieć dzień wcześniej?”* |
| Signal, 1. dnia miesiąca | raport: wydatki według kategorii względem poprzedniego miesiąca, media, paliwo |

## 9. Prywatność i kanały

* **Tylko lokalnie:** zdjęcia, skany i pliki paragonów oraz faktur (mogą zawierać np. fragmenty numerów kart). Dopisane do listy `STRICT_LOCAL` w DESIGN.md, pkt 1.2.
* **Prezenty i inne wydatki w sejfie:** okno na poprawkę, okresy prezentowe i zasada „bez śladów” — rozdz. 4.1.
* **Dane zsyntetyzowane** (pozycje, sumy, zestawienia, lista zakupów) mogą trafić do Gemini w zakresie kanału odpowiedzi; dane z sejfu — tylko w zapytaniach właściciela (D1).
* **Kanały publiczne:**
  * zestawienia wydatków wspólnych — w trybach `SOLO_*` i `FAMILY` (przy dzieciach bez pozycji z flagą `HIDE_FROM_CHILDREN`); w pozostałych trybach Alfred odpowiada kanałem prywatnym (*„Wysłałem Ci na zegarek”*, pkt 1.2);
  * wydatki prywatne — na kanale publicznym tylko w trybie `SOLO_<właściciel>`;
  * lista zakupów — pozycje wspólne w trybach `SOLO_*`, `FAMILY` i `RELATIVES`, bez kategorii „zdrowie”; w pozostałych trybach nie jest pokazywana na `E1001` ani czytana na głos.
* **E-mail:** Alfred ma dostęp tylko do własnej skrzynki, do której Wasze reguły przekazują wybrane wiadomości (rozdz. 2.1). Ich treść jest traktowana jak surowe wiadomości (`STRICT_LOCAL`); do rejestru trafiają tylko faktury, rozliczenia i zamówienia.
* **Konta Lidl Plus** (Przemka i Marty) obsługuje kontener na Galileo z dostępem do internetu tylko do serwerów Lidla. Tokeny odświeżania i dostęp do skrzynki Alfreda są sekretami poza repozytorium.
* **Przechowywanie:** oryginały paragonów i faktur — propozycja: 5 lat (gwarancje, reklamacje, rozliczenia); rejestr wydatków — do usunięcia przez właściciela; kopia zapasowa razem z bazami Alfreda (DESIGN.md, pkt 3.3.G).

## 10. Dane i narzędzia

Tabele (szczegóły w DESIGN.md, pkt 4.2): `expense_documents`, `receipts`, `receipt_items`, `merchants`, `products`, `expenses`, `bills`, `utility_tariffs`, `utility_periods`, `vehicles`, `vehicle_log`, `shopping_suggestions`.

Narzędzia dla Gemini (DESIGN.md, pkt 4.3): `query_expenses`, `log_expense`, `get_bills`, `mark_bill_paid`, `get_utility_costs`, `log_fuel`, `get_vehicle_stats`, `get_shopping_list`, `update_shopping_list`.

## 11. Zasoby

* **Odczyt zdjęć paragonów:** CPU Newtona, gniazdo 2.
  * Najlepiej ten sam model w tle w wariancie z obsługą obrazu — dochodzi tylko plik `mmproj` (ok. 1 GB). Osobny mniejszy model zająłby ok. 6–10 GB RAM (z 512 GB).
  * Kolejka z niższym priorytetem niż L2 i Wingman; ok. 2–5 min na paragon (do zmierzenia). Przy dużym obciążeniu paragony czekają do nocy.
* **Konektory Lidl Plus i poczty:** kontenery LXC na Galileo (zwykły Python, działa na starym procesorze).
* **Statystyka zapasów, koszty mediów, raporty:** zwykłe zapytania SQL i kod, bez modeli. GPU nie jest potrzebne.

## 12. Kolejność wdrożenia

Kroki 1–3 należą do etapu 4 planu z DESIGN.md (moduł 13), kroki 4–5 — do etapu 5.

1. Paragony ze zdjęć i JSON z Biedronki na Signalu, rejestr wydatków, kategorie i zakresy, prezenty w sejfie, potwierdzenia i poprawki.
2. Poczta (skrzynka Alfreda i reguły przekazywania): faktury, naliczenia i rozliczenia wspólnoty, zamówienia z Allegro i Amazona, terminy płatności; koszty mediów (strefy G13, gaz, woda), prognozy rozliczeń, raport miesięczny.
3. Lista zakupów w HA, sugestie i ostrzeżenia o zapasach, dopisywanie głosem.
4. Lidl Plus (oba konta), auto z integracji HA (tankowania, serwisy).
5. Dodatki: strefy sklepów z listą na telefonie, historia cen, budżety kategorii, podpowiedzi G13.

## 13. Scenariusze testowe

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

## 14. Pytania

1. ~~Aplikacje sklepów~~ — Lidl Plus i Moja Biedronka, osobne konta Przemka i Marty.
2. ~~Poczta~~ — tak: faktury za media i internet, rozliczenia wspólnoty, Allegro, Amazon (rozdz. 2.1).
3. ~~Dostawcy mediów~~ — Tauron (G13), myORLEN (dawniej PGNiG), woda przez wspólnotę (wodomierz ze zdalnym odczytem); do zarządcy idą też opłaty za części wspólne, śmieci i fundusz remontowy.
4. Auto ma aplikację z integracją HA — jaka to marka i czy auto jest już podłączone do HA?
5. ~~Domyślne zakresy~~ — zostają jak w rozdz. 4.
6. ~~Lista zakupów~~ — w Home Assistant, bez innej aplikacji.
7. Czy chcecie miesięczne budżety kategorii z ostrzeżeniem po przekroczeniu?
8. Okresy prezentowe (rozdz. 4.1): czy Alfred ma brać daty urodzin, imienin i rocznicy z kalendarza, czy je wpiszecie? Czy 4 tygodnie przed okazją i okno na poprawkę 12 h pasują?
9. Poczta: czy oboje macie Gmaila? Czy zgadzacie się na osobną skrzynkę Alfreda z regułami przekazywania (rozdz. 2.1)?
10. Jak płacicie rachunki — ręcznie, poleceniem zapłaty czy zleceniem stałym? Od tego zależą przypomnienia o terminach.
11. Czy wodomierz w HA to ten sam, który wspólnota odczytuje zdalnie?
