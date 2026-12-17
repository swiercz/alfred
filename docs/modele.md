# Modele decyzyjne, predykcyjne i inne — gdzie mają sens w Alfredzie

> Analiza do DESIGN.md v2.24 (17.12). Propozycja — nic z tego nie jest jeszcze wpisane do DESIGN.md.
>
> **Optymalizacja obliczeń (17.12):** jak tańsze mechanizmy — reguły, wyszukiwanie, osadzenia i małe klasyfikatory — odciążają Qwena i Gemini w każdym przepływie: [optymalizacja.md](optymalizacja.md).
>
> **Ogrzewanie pominięte (decyzje z 17.12):** kocioł Viessmann pracuje w trybie pogodowym i utrzymuje w mieszkaniu stałą temperaturę. Ogrzewanie, CWU i grzałka w łazience działają niezależnie od Alfreda, który tylko włącza i wyłącza tryb `HOLIDAY` w Home Assistant (DESIGN.md v2.26) — bez modeli cieplnych i planowania ogrzewania.

## 0. W skrócie

**Tak, warto — to jedna z największych dźwigni w tym projekcie.** Dziś Alfred ma trzy rodzaje „inteligencji”:
- reguły (`SafetyPolicy`, silnik trybów),
- lokalny model językowy w tle (Qwen MoE na CPU),
- Gemini w chmurze.

Brakuje warstwy klasycznych modeli:
- **probabilistycznych** — kto jest kim i gdzie, z jaką pewnością;
- **predykcyjnych** — obecność, zużycie, zapasy, nawyki;
- **małych klasyfikatorów** — szybkie, częste decyzje.

Te modele są:
- **tanie** — działają na CPU w milisekundach, bez tokenów;
- **lokalne** — `STRICT_LOCAL` nie stanowi dla nich problemu;
- **przewidywalne** — mają skalibrowane prawdopodobieństwa i jawne progi, które można testować i audytować.

Model językowy powinien być interfejsem i rozumowaniem w trudnych przypadkach, a nie silnikiem każdej decyzji. Przy okazji odciąża to model w tle, który według przeglądu nie nadąża z L2 i Wingmanem ([przeglad-usprawnienia.md](przeglad-usprawnienia.md), W1).

## 1. Zasady

1. **Twarde reguły zostają regułami.** Blokady (pkt 1.4), zgody i zasady prywatności to jawne tabele decyzyjne z testami, nigdy model uczony.
2. **Model proponuje albo stroi w dozwolonych granicach.** Akcje z fizycznym skutkiem (np. światło, klimatyzacja) mieszczą się w zakresach z pkt 1.4. Wszystko inne to propozycja do potwierdzenia.
3. **Prawdopodobieństwa skalibrowane, koszty asymetryczne.** Decyzja minimalizuje oczekiwany koszt: ujawnienie sejfu przy obcym kosztuje nieporównanie więcej niż niepotrzebne przełączenie odpowiedzi na zegarek. Każda decyzja trafia do dziennika razem z prawdopodobieństwem.
4. **Zrozumiałość ważniejsza od ostatniego procenta trafności.** Regresja logistyczna, drzewa decyzyjne, proste modele fizyczne. Alfred musi umieć odpowiedzieć na „dlaczego?”.
5. **Mało danych — to jedno gospodarstwo.** Start od rozsądnych założeń i reguł, powolne uczenie (aktualizacja bayesowska, uczenie przyrostowe), zawsze z bezpiecznym zachowaniem zapasowym.
6. **Modele nawyków to profil osoby.** Są `STRICT_LOCAL`, powstają za zgodą tej osoby i opierają się na agregatach, nie na surowych zdarzeniach. Mają terminy przechowywania i są widoczne oraz usuwalne w panelu prywatności (F16: *„co o mnie wiesz?”*). Nie służą do pytań o to, gdzie i z kim był drugi dorosły — tylko „czy jest teraz w domu”.
7. **Mało modeli, każdy z kartą.** Karta opisuje cel, dane, metryki, retencję i wersję. Każdy model ma rejestr wersji, testy na zapisanych danych i monitoring dryfu w samokontroli (F17).
8. **Obliczenia mieszczą się na CPU Newtona.** Uczenie klasycznych modeli trwa sekundy lub minuty, odpowiedź — milisekundy. GPU nie jest potrzebne.

## 2. Modele decyzyjne (decyzje przy niepewności)

| Gdzie | Co robi | Zysk |
| :--- | :--- | :--- |
| **Tożsamość i tryb mieszkania** (pkt 1.2, 1.6; od DESIGN.md v2.28 w Trackerze — [DESIGN-tracker.md](../DESIGN-tracker.md)) | Dla każdego śladu rozkład prawdopodobieństwa tożsamości, łączony bayesowsko z twarzy, głosu, sylwetki, wyglądu, Nuki, telefonów i bilansu osób (ograniczenie: nikt nie pojawia się poza drzwiami). Tryb i nakładki wybiera reguła minimalnego oczekiwanego kosztu z histerezą. | Formalizuje U2 („dwa poziomy pewności”) i regułę „zaostrza ≤ 1 s, łagodzi po 2 min”. Progi są jawne, np. dane `HOUSEHOLD` na głos dopiero przy P(wszyscy słuchacze dozwoleni) ≥ 0,99, sejf ≥ 0,999. |
| **Kanał odpowiedzi** (pkt 1.2) | Ta sama decyzja: kto usłyszy odpowiedź (tracker i zasięg głośnika) → głos albo zegarek. | Mniej pomyłek przy granicy pomieszczeń i uchylonych drzwiach. |
| **Kiedy przerwać** (Wingman, powiadomienia) | Model użyteczności: wartość × pilność − koszt przerwania (rozmowa, sen, wideorozmowa, goście). Wagi ustawione ręcznie, potem strojone z reakcji (odrzucone, zignorowane). | Mniej irytujących wibracji; zbiorcze podsumowanie z przeglądu (N2) wynika z tego modelu. |
| **Router modeli** (pkt 1.7) | Mały klasyfikator złożoności polecenia: lokalnie, szybki model, Neon czy Carbon i jaki poziom. Uczony lokalnie na własnych dziennikach: czy odpowiedź wystarczyła, czy trzeba było ponowić. | Mniej tokenów i niższe opóźnienie niż reguły ustawione na sztywno. |
| **Gemini Decisions API** (opcja, chmura) | Według dokumentacji: pytania tak/nie, wybór i ocena w skali, ze skalibrowanymi prawdopodobieństwami, bez tokenów wyjściowych, ok. 120–170 ms. Tylko dla danych, które i tak mogą trafić do chmury (bieżące polecenie, L2, streszczenia) — jako druga opinia, gdy lokalny klasyfikator nie jest pewny. | Szybkie, tanie decyzje strukturalne bez parsowania tekstu. Wymaga płatnego Gemini API (sekcja 6 pkt 12). |

## 3. Modele predykcyjne

| Gdzie | Model | Zysk |
| :--- | :--- | :--- |
| **Obecność i powroty** (za zgodą) | Prawdopodobieństwo obecności dla pory i dnia tygodnia (tygodniowy histogram, kalendarz). | Kontekst gotowy wcześniej, „ostatni wychodzi”, przypomnienia przy wyjściu (F9). |
| **Zapasy** (F21) | Dla każdego produktu model odstępów między zakupami i ilości (z sezonowością) → prawdopodobieństwo, że produkt się kończy. | Trafniejsze i tańsze niż model językowy; podaje pewność. |
| **Koszty i zużycie** (F2, F19) | Regresja: gaz w zależności od stopniodni, prąd od pory i strefy G13. Reszty z regresji wykrywają anomalie. | Prognoza rozliczenia i ostrzeżenia bez fałszywych alarmów przy mrozie. |
| **Sen Romka** (F4) | Przewidywana pora zasypiania z M3 i wieczornego rytuału; tylko bieżące agregaty. | Ciche godziny bez ręcznego włączania. |
| **Obciążenie Newtona** (pkt 1.9, F17) | Prognoza obciążenia przy wielu osobach. | Percepcja zwalnia wcześniej, a ścieżka krytyczna nie traci czasu. |

## 4. Małe klasyfikatory (lokalne, milisekundy)

| Gdzie | Co rozpoznaje | Zysk |
| :--- | :--- | :--- |
| **Szybka ścieżka** (etap 2) | Intencja i parametry polecenia po polsku (np. mały model na bazie HerBERT albo fastText z regułami i zdaniami HA). | Dżingiel w ≤ 1 s bez modelu językowego i bez chmury. |
| **Rozmowa zdalna** (pkt 1.10) | Cechy: jedna osoba w pomieszczeniu, monolog z pauzami, dźwięk z laptopa, zajętość w kalendarzu. | Mniej fałszywych wykryć niż sama „zasada osoby samotnej” (np. mówienie do kota). |
| **Tematy wrażliwe** (filtr wyjściowy) | Zdrowie, finanse, konflikty → kierowane do modelu lokalnego zamiast do Gemini. | Dodatkowa warstwa do filtra 8 słów (B10 z przeglądu). |
| **Kandydaci do L3 i Wingmana** (etap 3) | Czy wypowiedź zawiera fakt wart zapamiętania albo powód do podpowiedzi. | Filtr przed modelem w tle — model językowy dostaje kilka procent wypowiedzi zamiast wszystkich (W1). |
| **Kategorie wydatków** (F18) | Pozycja paragonu → kategoria; uczony na Waszych poprawkach. | Po kilkuset pozycjach trafniejszy i tańszy niż model językowy; model językowy tylko dla niepewnych. |
| **Czynności z pozy** (etap 5) | Mały model sekwencyjny na punktach szkieletu: siedzi, je, gotuje, leży. | Opis mówcy w L1 bez modelu językowego. |
| **Zdarzenia** (etap 6) | Model stanów (HMM) albo reguły na zdarzeniach trackera → *„Przemek wchodzi do biura”*, *„kolacja”*. | Zwięzły dziennik zamiast setek przejść. |

## 5. Inne rodzaje modeli

- **Graf wiedzy dla L3.** Osoby, relacje, miejsca, wydarzenia i fakty z `known_to` i `hidden_from` w PostgreSQL, z wektorami do wyszukiwania. Łączenie tożsamości („Kasia” = „Katarzyna Nowak”) ułatwia *„co o mnie wiesz?”* i kaskadowe usuwanie (Z8 z przeglądu).
- **Bandyci kontekstowi** — później i tylko do wyborów o niskim ryzyku, np. dżingiel czy słowo, pora podsumowania. Uczenie ze wzmocnieniem nie powinno sterować urządzeniami: danych jest za mało, a koszt błędu realny.

## 6. Gdzie modeli nie używać

- W twardych blokadach, zgodach, regułach prywatności i decyzji o zaostrzeniu trybu — tu tylko jawne reguły z progami.
- Do przewidywania zachowań dziecka poza ciszą nocną.
- Do wnioskowania o drugim dorośle („gdzie była”, „z kim rozmawiała”) — tylko stan bieżący i bezpieczeństwo.

## 7. Kolejność (propozycja)

1. **Etap 1:** bayesowska fuzja tożsamości i obecności z regułą kosztów — fundament prywatności.
2. **Etap 2:** lokalny klasyfikator poleceń — cel opóźnienia i mniej tokenów.
3. **Etap 3:** filtry przed modelem w tle: kandydaci do L3 i Wingmana, tematy wrażliwe, rozmowa zdalna.
4. **Etap 4:**
   - prognozy zużycia i zapasów;
   - model użyteczności powiadomień;
   - router modeli;
   - opcjonalnie Decisions API.
5. **Etapy 5–6:** czynności z pozy i segmentacja zdarzeń; bandyci kontekstowi — na końcu, jeśli w ogóle.

## 8. Co zmieniłoby się w DESIGN.md (po akceptacji)

- **Nowy pkt 3.3.L** „Modele decyzyjne, predykcyjne i klasyfikatory” — zasady z rozdz. 1 i tabela modeli.
- **Pkt 1.6:** tożsamość jako prawdopodobieństwo, progi decyzji dla kanałów i trybów.
- **Pkt 1.7:** router oparty na klasyfikatorze; Decisions API jako opcja.
- **Pkt 1.8 i 3.2:** filtry przed modelem w tle.
- **Pkt 4.2:** tabele `models` (rejestr i karty modeli) i `model_decisions` (decyzja, prawdopodobieństwo, wersja, z retencją).
- **Sekcja 5:** przypisanie modeli do modułów.

## 9. Pytania

1. Czy wpisać to do DESIGN.md?
2. Modele nawyków (obecność, powroty, sen Romka) — tak, za zgodą każdej osoby, czy na razie bez nich?
3. Gemini Decisions API — rozważamy jako drugą opinię w chmurze (tylko dane zsyntetyzowane), gdy zapadnie decyzja o rozliczeniu Gemini API?
4. Co z predykcji najpierw: zapasy czy koszty?
