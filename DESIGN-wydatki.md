# DESIGN DOCUMENT: Wydatki, media i lista zakupów

**Wersja:** 0.2 (propozycja)  
**Data:** 2026-12-15  
**Powiązania:** [DESIGN.md](DESIGN.md) — pkt 1.2 (prywatność), 1.8, 1.12 (funkcje F18–F21), 1.13, 3.3.A, 3.3.J, 4.2, 4.3, sekcja 5 (moduł 13)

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
| **Lidl Plus** | import e-paragonów z konta przez nieoficjalne API (biblioteka `lidl-plus`, obsługuje Polskę) | automatycznie, np. co godzinę | jednorazowe logowanie (w przeglądarce, z kodem SMS) daje token odświeżania. API jest nieoficjalne: bywa blokowane (błąd 403) albo zwraca błędy przy szczegółach paragonu, więc wymaga monitorowania (F17) i może przestać działać |
| **Moja Biedronka** | e-paragon pobrany w aplikacji jako **JSON** (albo PDF) i udostępniony Alfredowi na Signalu | półautomatyczne: „Udostępnij” w aplikacji | Biedronka nie ma publicznego API. JSON to źródłowy plik z kasy z dokładnymi pozycjami — bez odczytu obrazu. E-paragony są na koncie przez 3 lata |
| **Aplikacje innych sieci** z e-paragonami | plik PDF albo JSON, jeśli aplikacja pozwala go udostępnić; inaczej zrzut ekranu | półautomatyczne | zrzut ekranu odczytywany jak zdjęcie paragonu |
| **Faktury w PDF** (media, internet, telefon, sklepy internetowe) | plik na Signalu albo — opcjonalnie — skrzynka e-mail (IMAP, tylko odczyt) | ręczne albo automatyczne (e-mail) | PDF z warstwą tekstu odczytujemy bez modelu z obsługą obrazu |
| **Zużycie mediów** | Home Assistant: pomiar energii na 3 fazach w rozdzielni, gazomierz i wodomierz (DESIGN.md, pkt 2.2 i 2.3) | automatycznie | koszty liczone ze stawek (rozdz. 5) |
| **Głos i tekst** | *„Alfred, zapisz: fryzjer 80 zł”*, *„zatankowałem 42 litry, przebieg 123 456”* | ręczne | dla wydatków bez paragonu |

Na później (nie w pierwszej wersji): import wyciągu z banku z pliku CSV — bez zewnętrznych agregatorów bankowych, bo przekazywałyby dane konta firmie trzeciej.

## 3. Przetwarzanie dokumentów

```mermaid
flowchart LR
    S["Signal: zdjęcie, PDF, JSON"] --> Q["Kolejka dokumentów"]
    L["Lidl Plus (API)"] --> Q
    E["E-mail (opcjonalnie)"] --> Q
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

1. **Przyjęcie:** plik trafia do lokalnego magazynu (Newton albo QNAP) z właścicielem (kto przysłał albo czyje konto Lidl Plus) i źródłem. Oryginał zostaje tylko lokalnie.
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
| media | gaz, prąd, woda, internet, telefon | `HOUSEHOLD` |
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
2. **Okno na poprawkę:** nowy paragon (zdjęcie, plik albo import z Lidl Plus) przez pierwsze 12 h widzi tylko wysyłający albo właściciel konta w aplikacji. Potwierdzenie (*„ok”*) udostępnia część wspólną od razu. Długość okna można ustawić osobno dla każdego domownika.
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

## 5. Koszty mediów

| Medium | Zużycie z HA | Koszt |
| :--- | :--- | :--- |
| prąd | kWh z pomiaru 3 faz w rozdzielni | kWh × stawki zmienne (energia i dystrybucja, według strefy taryfy, np. G11 albo G12) + opłaty stałe (abonamentowa, stała sieciowa, mocowa i inne) + VAT |
| gaz | m³ z gazomierza | m³ × współczynnik konwersji kWh/m³ (z faktury) × stawki zmienne (paliwo i dystrybucja) + opłaty stałe + VAT |
| woda | m³ z wodomierza | m³ × (woda + ścieki) + opłata stała |

* **Stawki** zapisujemy z datą obowiązywania. Najprościej: wysłać Alfredowi zdjęcie albo PDF ostatnich faktur za prąd, gaz i wodę — odczyta z nich stawki i opłaty stałe, a domownik je zatwierdzi.
* **Szacunek** dzienny, miesięczny i na cały okres rozliczeniowy, z prognozą do końca okresu.
* **Porównanie z fakturą:** gdy przyjdzie faktura, Alfred zestawia ją z szacunkiem i w razie różnicy koryguje stawki (np. nowy cennik). Wbudowane liczenie kosztów w Home Assistant nie uwzględnia opłat stałych, dlatego Alfred liczy je sam. Wyniki może wystawiać jako czujniki HA do wykresów.
* **Nietypowe zużycie (F2):** przepływ wody w nocy (możliwy wyciek), wzrost stałego poboru prądu, zużycie gazu nietypowe przy danej temperaturze na zewnątrz — gaz zużywa kocioł Viessmann (ogrzewanie podłogowe i ciepła woda, DESIGN.md, pkt 2.3), więc porównanie uwzględnia pogodę.

## 6. Auto: tankowania i serwisy

* **Tankowanie:** paragon ze stacji (zdjęcie albo aplikacja) daje litry, cenę za litr, kwotę i stację. Przebieg domownik podaje głosem albo na Signalu (*„przebieg 123 456”*) albo wysyła zdjęcie licznika — model z obsługą obrazu odczyta liczbę. Jeśli przebiegu brak, Alfred może o niego dopytać.
* **Integracja z HA:** jeśli auto ma aplikację producenta z integracją Home Assistant, przebieg (czasem także poziom paliwa) przychodzi automatycznie i Alfred nie musi o niego pytać.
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
| głos | *„Alfred, zatankowałem czterdzieści dwa litry, przebieg sto dwadzieścia trzy tysiące czterysta pięćdziesiąt sześć.”* → zapis i średnie spalanie |
| Signal, 1. dnia miesiąca | raport: wydatki według kategorii względem poprzedniego miesiąca, media, paliwo |

## 9. Prywatność i kanały

* **Tylko lokalnie:** zdjęcia, skany i pliki paragonów oraz faktur (mogą zawierać np. fragmenty numerów kart). Dopisane do listy `STRICT_LOCAL` w DESIGN.md, pkt 1.2.
* **Prezenty i inne wydatki w sejfie:** okno na poprawkę, okresy prezentowe i zasada „bez śladów” — rozdz. 4.1.
* **Dane zsyntetyzowane** (pozycje, sumy, zestawienia, lista zakupów) mogą trafić do Gemini w zakresie kanału odpowiedzi; dane z sejfu — tylko w zapytaniach właściciela (D1).
* **Kanały publiczne:**
  * zestawienia wydatków wspólnych — w trybach `SOLO_*` i `FAMILY` (przy dzieciach bez pozycji z flagą `HIDE_FROM_CHILDREN`); w pozostałych trybach Alfred odpowiada kanałem prywatnym (*„Wysłałem Ci na zegarek”*, pkt 1.2);
  * wydatki prywatne — na kanale publicznym tylko w trybie `SOLO_<właściciel>`;
  * lista zakupów — pozycje wspólne w trybach `SOLO_*`, `FAMILY` i `RELATIVES`, bez kategorii „zdrowie”; w pozostałych trybach nie jest pokazywana na `E1001` ani czytana na głos.
* **E-mail** (jeśli zostanie dodany): treść wiadomości jest traktowana jak surowe wiadomości (`STRICT_LOCAL`). Alfred bierze z niej tylko faktury w załącznikach i dane do rejestru.
* **Konto Lidl Plus** obsługuje kontener na Galileo z dostępem do internetu tylko do serwerów Lidla. Token odświeżania jest sekretem poza repozytorium.
* **Przechowywanie:** oryginały paragonów i faktur — propozycja: 5 lat (gwarancje, reklamacje, rozliczenia); rejestr wydatków — do usunięcia przez właściciela; kopia zapasowa razem z bazami Alfreda (DESIGN.md, pkt 3.3.G).

## 10. Dane i narzędzia

Tabele (szczegóły w DESIGN.md, pkt 4.2): `expense_documents`, `receipts`, `receipt_items`, `merchants`, `products`, `expenses`, `utility_tariffs`, `utility_periods`, `vehicles`, `vehicle_log`, `shopping_suggestions`.

Narzędzia dla Gemini (DESIGN.md, pkt 4.3): `query_expenses`, `log_expense`, `get_utility_costs`, `log_fuel`, `get_vehicle_stats`, `get_shopping_list`, `update_shopping_list`.

## 11. Zasoby

* **Odczyt zdjęć paragonów:** CPU Newtona, gniazdo 2.
  * Najlepiej ten sam model w tle w wariancie z obsługą obrazu — dochodzi tylko plik `mmproj` (ok. 1 GB). Osobny mniejszy model zająłby ok. 6–10 GB RAM (z 512 GB).
  * Kolejka z niższym priorytetem niż L2 i Wingman; ok. 2–5 min na paragon (do zmierzenia). Przy dużym obciążeniu paragony czekają do nocy.
* **Konektor Lidl Plus:** kontener LXC na Galileo (zwykły Python, działa na starym procesorze).
* **Statystyka zapasów, koszty mediów, raporty:** zwykłe zapytania SQL i kod, bez modeli. GPU nie jest potrzebne.

## 12. Kolejność wdrożenia

Kroki 1–3 należą do etapu 4 planu z DESIGN.md (moduł 13), kroki 4–5 — do etapu 5.

1. Paragony ze zdjęć i JSON z Biedronki na Signalu, rejestr wydatków, kategorie i zakresy, potwierdzenia i poprawki.
2. Koszty mediów (stawki z faktur), raport miesięczny.
3. Lista zakupów w HA, sugestie i ostrzeżenia o zapasach, dopisywanie głosem.
4. Lidl Plus (automatyczny import), tankowania i serwisy.
5. Dodatki: e-mail, strefy sklepów z listą na telefonie, historia cen, budżety kategorii.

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

## 14. Pytania

1. Z jakich aplikacji sklepów korzystacie (Lidl Plus, Moja Biedronka, inne) i na czyich kontach?
2. Czy dodać pocztę e-mail (IMAP, tylko odczyt) jako źródło faktur?
3. Kto jest dostawcą prądu, gazu i wody i jaka jest taryfa prądu (np. G11, G12)? Czy za wodę płacicie dostawcy, czy zarządcy budynku? Najprościej będzie wysłać Alfredowi zdjęcia ostatnich faktur.
4. Jakie auto (albo auta)? Czy ma aplikację producenta z integracją Home Assistant (przebieg, poziom paliwa)?
5. Czy domyślne zakresy z rozdz. 4 pasują (co wspólne, co prywatne)?
6. Czy lista zakupów ma być w Home Assistant, czy w innej aplikacji (np. Bring!, Google Keep)?
7. Czy chcecie miesięczne budżety kategorii z ostrzeżeniem po przekroczeniu?
8. Okresy prezentowe (rozdz. 4.1): czy Alfred ma brać daty urodzin, imienin i rocznicy z kalendarza, czy je wpiszecie? Czy 4 tygodnie przed okazją i okno na poprawkę 12 h pasują?
