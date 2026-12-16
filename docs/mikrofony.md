# Mikrofony i głośniki Alfreda: propozycja zakupu (wersja 2)

> **Co się zmieniło względem wersji 1** (po odpowiedziach z 15.12):
> - ciągły nasłuch ma działać co najmniej w salonie oraz w sypialni i biurze (D3);
> - w biurze nie ma żadnego zestawu głośnomówiącego (Q10);
> - dźwięk z Denona można doprowadzić do urządzenia, które stoi na szafce RTV (Q2);
> - Amazon Echo może być co najwyżej głośnikiem (Q1);
> - Brix jest wolny (Q11);
> - łącze w mieszkaniu ma 300 Mb/s w górę (Q7).
>
> **Aktualizacja (15.12, 19:15):** przy stole jest gniazdko; Brix ma 2 porty USB i jest cichy; sygnał z Denona przez konwerter — tak, jeśli niczego nie uszkodzi i nie pogorszy dźwięku z kolumn (warunki w rozdz. 3).
>
> **Aktualizacja (16.12):** mikrofony kamer też są źródłami dla Alfreda — Reolink w salonie (pomocniczo) i Tapo w pokoju Romka (tylko słowo „Alfred” i polecenia, bez ciągłej transkrypcji); nagrania kamer z dźwiękiem w QVR Pro są osobnym procesem (DESIGN.md pkt 1.9 i 3.3.C).
>
> Odległości pochodzą z rzutu mieszkania (dokładność ok. ±0,3 m), a ceny z polskich sklepów (grudzień 2026). Ceny są orientacyjne. Wymagania: [DESIGN.md](../DESIGN.md), pkt 1.1, 1.8–1.10 i 3.3.C.

![Propozycja węzłów audio](img/schemat_audio.png)

## 1. W skrócie

- **Wszystkie węzły słuchają w sposób ciągły i wysyłają dźwięk do Newtona.** Wykrywanie mowy i słowa „Alfred” działa centralnie, na Newtonie: jeden model i jedna konfiguracja dla wszystkich węzłów. Sześć strumieni po ok. 256 kb/s to ok. 1,5 Mb/s, czyli przy 300 Mb/s w górę bez znaczenia.
- **Łazienka** nie ma mikrofonów. **W pokoju Romka** mikrofon kamery Tapo służy tylko do poleceń (np. *„Alfred, zgaś światło”*), bez ciągłej transkrypcji.
- **Mikrofony kamer** (A7 — Reolink w salonie, A8 — Tapo w pokoju Romka) dają dźwięk ze strumienia RTSP, bez zakupu sprzętu. Mają węższe pasmo (8–16 kHz), opóźnienie strumienia i nie usuwają echa, a odpowiedź gra najbliższy głośnik Alfreda albo zegarek. Jakość do sprawdzenia w etapie 0 i 2.
- **Amazon Echo** może być co najwyżej głośnikiem i tylko przez lokalne połączenie (Bluetooth albo wejście liniowe), nigdy przez komunikaty Alexy.

| Węzeł | Gdzie | Sprzęt | Cena |
| :--- | :--- | :--- | :--- |
| A1 | wejście | tablet Xiaomi Pad 7 (planowany) | — |
| A2 | stół jadalny | Jabra Speak2 40 + Raspberry Pi Zero 2 W pod blatem | ok. 430–450 zł + ok. 160 zł (zestaw z zasilaczem) |
| A3 | biuro, na biurku między stanowiskami | Jabra Speak2 40 + Dell Wyse na półce (już jest) | ok. 430–450 zł |
| A4 | aneks | Home Assistant Voice | ok. 299 zł |
| A5 | szafka RTV | ReSpeaker XVF3800 (USB, z obudową) + Brix (już jest, 2 porty USB) + karta dźwiękowa USB z wejściem liniowym + konwerter z wyjścia głośnikowego z izolacją transformatorową + mały głośnik przy macierzy | ok. 300 zł + 60–150 zł + 50–150 zł + 30–150 zł |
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

- **Host:** Brix w szafce RTV. Ma 2 porty USB — jeden na macierz XVF3800, drugi na kartę dźwiękową z wejściem liniowym — i jest cichy. Potrzebuje jeszcze kabla sieciowego.
- **Jak działa usuwanie echa:** XVF3800 usuwa z mikrofonów to, co dostaje jako sygnał wzorcowy przez USB. Ma dwa kanały wzorcowe:
  - lewy — głos Alfreda, który gra z małego głośnika podłączonego do macierzy;
  - prawy — dźwięk z kanału centralnego Denona, niepodłączony do żadnego głośnika.
  
  Do sprawdzenia przy uruchamianiu: konfiguracja dwukanałowego sygnału wzorcowego w XVF3800.
- **Dlaczego kanał centralny:** w filmach i serialach prawie wszystkie dialogi idą przez kanał centralny, a to one najbardziej przeszkadzają — budzą Alfreda i trafiałyby do transkrypcji. Muzykę i efekty z kolumn przednich tłumią kształtowanie wiązki i tłumienie szumu, a głosy z telewizora i tak są odrzucane, bo nie należą do żadnej śledzonej osoby. Jeśli to nie wystarczy, zostaje usuwanie echa programowo na Newtonie z kanałami FL, C i FR (wtedy potrzebna jest karta z 3–4 wejściami).
- **Dlaczego nie Zone 2:** wyjście Zone 2 powtarza źródła HDMI tylko jako PCM 2.0. Trzeba by przestawić telewizor i PS5 na stereo, a to pogorszyłoby dźwięk kina domowego.
- **Konwerter jest bezpieczny i nie zmienia dźwięku z kolumn, jeśli spełnia trzy warunki:**
  1. **Izolacja transformatorowa** między wejściem głośnikowym a wyjściem liniowym. Wtedy nic nie łączy masy komputera z wyjściem wzmacniacza. W niektórych wzmacniaczach na zacisku „−” jest napięcie, a nie masa — bez izolacji połączenie z masą komputera mogłoby uruchomić zabezpieczenie albo uszkodzić wzmacniacz. Izolacja usuwa też ryzyko przydźwięku z pętli masy.
  2. **Wysoka impedancja wejściowa**, co najmniej ok. 1 kΩ. Kolumna ma 4–8 Ω, więc konwerter pobiera poniżej 1% prądu: wzmacniacz tego nie odczuje, a dźwięk z kolumn się nie zmieni.
  3. **Regulacja poziomu wyjścia.** Przy dużej głośności na zaciskach głośnikowych jest kilkadziesiąt woltów, więc poziom trzeba ustawić tak, żeby karta dźwiękowa nie przesterowała.
- **Podłączenie:** przy wyłączonym amplitunerze, równolegle do zacisków kanału centralnego w Denonie — cienkimi przewodami razem z istniejącymi albo przez wtyki bananowe z otworem z tyłu. Przewodów głośnikowych nie trzeba przecinać, a całość da się w każdej chwili odłączyć.
- **Efekt:**
  - węzeł przy RTV słucha w sposób ciągły;
  - dialogi z filmów nie trafiają do L1;
  - słowo „Alfred” działa przy włączonym telewizorze.

## 4. Stół i biuro: Jabra Speak2 40

- **Zalety:**
  - 4 mikrofony z kształtowaniem wiązki;
  - pełny dupleks — można przerwać Alfredowi w pół zdania;
  - wyrównywanie głośności głosów i głośnik 50 mm;
  - odporność na zachlapanie (IP64) i przycisk wyciszenia, który widzą goście;
  - działa na Linuksie bez sterowników (USB Audio Class).
- **Wady:** zbiera głos do 2,3 m (dla stołu i biurka wystarczy). Ma kabel 80 cm, więc host musi stać blisko.
- **Stół:** Raspberry Pi Zero 2 W pod blatem — tani, mały i cichy. Przetwarzanie odbywa się na Newtonie, więc wystarczy mu przekazywać dźwięk. Gniazdko przy stole jest, a Wi-Fi wystarczy.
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

1. ~~Gniazdko przy stole~~ — jest.
2. ~~Brix~~ — 2 porty USB, cichy. Czy ma Bluetooth? (Przyda się tylko wtedy, gdy Echo przy RTV ma grać głos Alfreda.)
3. ~~Denon~~ — konwerter z izolacją transformatorową na kanale centralnym (rozdz. 3).
4. Jakie modele Echo stoją przy RTV i w sypialni (czy mają wejście liniowe)?
5. Kuchnia: satelita na blacie czy na szafkach górnych? Gdzie jest okap?
