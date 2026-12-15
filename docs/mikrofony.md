# Mikrofony i głośniki Alfreda: propozycja zakupu (wersja 2)

> **Co się zmieniło względem wersji 1** (po odpowiedziach z 15.12):
> - ciągły nasłuch ma działać co najmniej w salonie oraz w sypialni i biurze (D3);
> - w biurze nie ma żadnego zestawu głośnomówiącego (Q10);
> - dźwięk z Denona można doprowadzić do urządzenia, które stoi na szafce RTV (Q2);
> - Amazon Echo może być co najwyżej głośnikiem (Q1);
> - Brix jest wolny (Q11);
> - łącze w mieszkaniu ma 300 Mb/s w górę (Q7).
>
> Odległości pochodzą z rzutu mieszkania (dokładność ok. ±0,3 m), a ceny z polskich sklepów (grudzień 2026). Ceny są orientacyjne. Wymagania: [DESIGN.md](../DESIGN.md), pkt 1.1, 1.8–1.10 i 3.3.C.

![Propozycja węzłów audio](img/schemat_audio.png)

## 1. W skrócie

- **Wszystkie węzły słuchają w sposób ciągły i wysyłają dźwięk do Newtona.** Wykrywanie mowy i słowa „Alfred” działa centralnie, na Newtonie: jeden model i jedna konfiguracja dla wszystkich węzłów. Sześć strumieni po ok. 256 kb/s to ok. 1,5 Mb/s, czyli przy 300 Mb/s w górę bez znaczenia.
- **Pokój Romka i łazienka** nie mają mikrofonów.
- **Amazon Echo** może być co najwyżej głośnikiem i tylko przez lokalne połączenie (Bluetooth albo wejście liniowe), nigdy przez komunikaty Alexy.

| Węzeł | Gdzie | Sprzęt | Cena |
| :--- | :--- | :--- | :--- |
| A1 | wejście | tablet Xiaomi Pad 7 (planowany) | — |
| A2 | stół jadalny | Jabra Speak2 40 + Raspberry Pi Zero 2 W pod blatem | ok. 430–450 zł + ok. 160 zł (zestaw z zasilaczem) |
| A3 | biuro, na biurku między stanowiskami | Jabra Speak2 40 + Dell Wyse na półce (już jest) | ok. 430–450 zł |
| A4 | aneks | Home Assistant Voice | ok. 299 zł |
| A5 | szafka RTV | ReSpeaker XVF3800 (USB, z obudową) + Brix (już jest) + karta dźwiękowa USB z wejściem liniowym + mały głośnik aktywny; ewentualnie konwerter z wyjść głośnikowych | ok. 300 zł + 60–150 zł + 100–150 zł (+ ok. 50 zł) |
| A6 | sypialnia, półeczka w zagłówku | Home Assistant Voice | ok. 299 zł |
| | | **razem** | **ok. 2,1–2,4 tys. zł** |

## 2. Dlaczego przetwarzanie na Newtonie

- **Wcześniej** mowę i słowo wybudzające wykrywały same urządzenia. Chodziło o oszczędność łącza i o strefy, w których Alfred miał słyszeć tylko polecenia.
- **Teraz** ciągły nasłuch obejmuje prawie całe mieszkanie (D3), a łącze ma 300 Mb/s w górę. Prościej i taniej jest więc wysyłać cały dźwięk do bramki audio na Newtonie.
- **Zalety:**
  - jeden model słowa „Alfred” (formy „Alfred” i „Alfredzie”) zamiast dwóch różnych dla hostów i satelitów;
  - urządzenia w pokojach mogą być proste (Raspberry Pi Zero, ESP32);
  - łatwiejsze aktualizacje i testy.
- **Wyjątek — biuro w trakcie rozmowy zdalnej:** Wyse wstrzymuje wysyłanie dźwięku i sam wykrywa słowo „Alfred” (poufność służbowa, DESIGN.md pkt 1.10).
- **Satelity Home Assistant Voice** obsługują to standardowo: w trybie wykrywania słowa po stronie serwera wysyłają ciągły strumień 16 kHz przez natywne API ESPHome. Alfred łączy się z nimi bezpośrednio (`aioesphomeapi`).

## 3. Szafka RTV: sygnał wzorcowy z Denona

- **Jak działa usuwanie echa:** XVF3800 usuwa z mikrofonów to, co dostaje jako sygnał wzorcowy przez USB. Host (Brix) wysyła do macierzy dwa kanały:
  - lewy — głos Alfreda, który gra z małego głośnika podłączonego do macierzy;
  - prawy — dźwięk z Denona, niepodłączony do żadnego głośnika.
  
  Do sprawdzenia: konfiguracja dwukanałowego sygnału wzorcowego w XVF3800.
- **Skąd wziąć dźwięk z Denona:**

  | Sposób | Zalety | Wady |
  | :--- | :--- | :--- |
  | wyjście Zone 2 (pre-out) w trybie „Source” | bez ingerencji w przewody głośnikowe | źródła HDMI trafiają tam tylko jako PCM 2.0, więc filmy i PS5 z dźwiękiem wielokanałowym nie trafią |
  | **konwerter z wyjść głośnikowych** (high-to-low) na kanałach FL, C i FR — **rekomendacja** | zawsze dokładnie to, co grają kolumny, niezależnie od formatu | trzeba wpiąć konwerter w przewody głośnikowe przy szafce |

- **Efekt:**
  - węzeł przy RTV słucha w sposób ciągły;
  - dialogi z filmów nie trafiają do L1;
  - słowo „Alfred” działa przy włączonym telewizorze.
- **Host:** Brix stoi w szafce RTV. Potrzebuje co najmniej dwóch portów USB (macierz i karta dźwiękowa) i kabla sieciowego. Jeśli jest za głośny albo ma za mało portów — używany Dell Wyse 5070 (ok. 250–400 zł).

## 4. Stół i biuro: Jabra Speak2 40

- **Zalety:**
  - 4 mikrofony z kształtowaniem wiązki;
  - pełny dupleks — można przerwać Alfredowi w pół zdania;
  - wyrównywanie głośności głosów i głośnik 50 mm;
  - odporność na zachlapanie (IP64) i przycisk wyciszenia, który widzą goście;
  - działa na Linuksie bez sterowników (USB Audio Class).
- **Wady:** zbiera głos do 2,3 m (dla stołu i biurka wystarczy). Ma kabel 80 cm, więc host musi stać blisko.
- **Stół:** Raspberry Pi Zero 2 W pod blatem — tani, mały i cichy. Przetwarzanie odbywa się na Newtonie, więc wystarczy mu przekazywać dźwięk. Potrzebne jest zasilanie 5 V przy stole; Wi-Fi wystarczy.
- **Biuro:** Jabra na biurku między stanowiskami, podłączona do Dell Wyse na półce przy biurku. Dlatego Wyse powinien zostać przy biurku, a nie trafić do schowka.
- **Tańsza alternatywa:** EMEET Luna (ok. 230–300 zł), ze słabszym dźwiękiem.

## 5. Aneks i sypialnia: Home Assistant Voice

- **Sprzęt:** ESP32-S3 i procesor dźwięku XMOS XU316 (usuwa echo własnego głośnika, tłumi szum), 2 mikrofony, głośnik, wyjście 3,5 mm, pierścień LED i fizyczny wyłącznik mikrofonu.
- **Aneks:** na blacie między zlewem a płytą albo na szafkach górnych, z dala od okapu.
- **Sypialnia:** na półeczce w zagłówku łóżka, obok Echo. Wyłącznik mikrofonu przydaje się na noc i dla gości.
- **Alternatywa przy hałasie w kuchni:** ReSpeaker XVF3800 z XIAO ESP32-S3 (4 mikrofony, ok. 300–350 zł).

## 6. Echo jako głośnik

- **Wolno:** tylko lokalny dźwięk — przez Bluetooth z pobliskiego hosta (przy RTV: Brix, jeśli ma Bluetooth) albo wejściem liniowym z wyjścia 3,5 mm satelity, jeśli model Echo je ma.
- **Nie wolno:** komunikaty Alexy, bo wtedy tekst odpowiedzi Alfreda trafiałby do Amazona.
- **Do sprawdzenia:** czy usuwanie echa w węźle działa poprawnie, gdy dźwięk gra z Echo z opóźnieniem Bluetooth. Bezpieczniej jest zostawić głośnik węzła jako główny, a Echo jako opcję (np. muzyka, dłuższe odpowiedzi).

## 7. Co to zmienia w DESIGN.md

- Pkt 1.1 i 1.2: ciągły nasłuch w salonie, biurze i sypialni; tryb prywatny na prośbę.
- Pkt 2.2: Wyse na półce przy biurku, brak zestawu głośnomówiącego, Echo co najwyżej jako głośnik, planowane węzły.
- Pkt 3.2 krok 2 i pkt 3.3.C: przetwarzanie na Newtonie, sygnał wzorcowy z Denona, tabela węzłów.
- Pkt 1.9: 6 węzłów z ciągłym nasłuchem; przepustowość łącza wystarcza.

## 8. Pytania

1. Czy przy stole jest gniazdko? Raspberry Pi wystarczy Wi-Fi, ale potrzebuje zasilania.
2. Brix: ile ma portów USB, czy ma Bluetooth i czy jest cichy?
3. Denon: czy wolno wpiąć konwerter w przewody głośnikowe FL, C i FR? A może wystarczy wyjście Zone 2?
4. Jakie modele Echo stoją przy RTV i w sypialni (czy mają wejście liniowe)?
5. Kuchnia: satelita na blacie czy na szafkach górnych? Gdzie jest okap?
