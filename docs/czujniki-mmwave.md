# Czujniki mmWave: rozmieszczenie w całym mieszkaniu

> **Na podstawie:** planu z Twoimi oznaczeniami (zlew, płyta indukcyjna, tablet), wysokości Reolinka (280 cm) i opisu ścian działowych. Kamera Dahua wisi poza mieszkaniem, na korytarzu kamienicy, więc nie ma jej na schemacie.
>
> **Schemat jest przybliżony**, przerysowany z PDF w skali ok. 1,7 cm na piksel. Dla kontroli: powierzchnia salonu na schemacie wychodzi 45,4 m², a na planie 46,5 m².
>
> Nowe fakty (20 m², zlew i płyta, wysokość kamery, położenie tabletu i kamery Dahua, materiały ścian, czujki PIR i kontaktrony) wpisałem do [DESIGN.md, pkt 2.2](../DESIGN.md). Jest tam już wymaganie wobec czujników mmWave (lokalne śledzenie pozycji), ale bez liczby i rozmieszczenia.

![Proponowane rozmieszczenie czujników mmWave](img/schemat_mmwave.png)

## 1. W skrócie

- **Całe mieszkanie pokrywa 7 czujników mmWave** (M1–M7). Wybrany wariant: pełny (Q3: „chcę pokryć całe mieszkanie”). Propozycja modeli — rozdz. 4a.
- **W schowku i na balkonie mmWave nie ma sensu.** W schowku wentylatory QNAP-a i routera dawałyby fałszywą obecność, bo radar reaguje na każdy poruszający się element. Balkon jest na zewnątrz, za szybą. W schowku wystarczy czujnik temperatury, a balkon obsługuje kontaktron na drzwiach balkonowych — oba już są.
- Można zacząć od mniejszej liczby:

| Wariant | Czujniki | Co daje |
| :--- | :--- | :--- |
| Minimum | M1, M2, M3, M4 (4 szt.) | wszystkie pomieszczenia, których nie widzi żadna kamera |
| Zalecany | + M6 (5 szt.) | do tego to, czego nie widzi Reolink (okolica drzwi balkonowych), oraz liczenie osób w kuchni i jadalni niezależnie od kamery |
| **Pełny — wybrany** | + M5, M7 (7 szt.) | całe mieszkanie także przy wyłączonych kamerach, np. gdy goście poproszą o tryb prywatny (U17) |

## 2. Rozmieszczenie

| Czujnik | Gdzie | Wysokość i kierunek | Co obejmuje | Na co uważać |
| :--- | :--- | :--- | :--- | :--- |
| **M1 Sypialnia** | ściana zewnętrzna nad wezgłowiem łóżka | ok. 1,6–1,8 m; skierowany w stronę ściany z pokojem dziecka, lekko w dół | łóżko (każdą stronę osobno) i resztę sypialni | przez szkło widzi biuro, a na końcu zasięgu skraj pokoju dziecka; te obszary trzeba wykluczyć strefami |
| **M2 Biuro** | narożnik przy regale 70×50 | ok. 2,0 m; po przekątnej, w stronę drzwi do biura | oba stanowiska przy biurku (każde osobno), drzwi do biura, drzwi przesuwne | przez szkło widzi sypialnię, a przez ścianę z dziurawki część pokoju dziecka; trzeba je wykluczyć |
| **M3 Pokój dziecka** | narożnik przy drzwiach, na ścianie z dziurawki | co najmniej 1,8 m (poza zasięgiem dziecka); po przekątnej, w stronę łóżka i okna | łóżko, biureczko, podłogę | ściana z dziurawki jest za czujnikiem; skraj wiązki wchodzi do sypialni lub biura oraz do schowka, więc trzeba je wykluczyć; kabel schowany w listwie |
| **M4 Łazienka** | ściana g-k od strony salonu, od wewnątrz łazienki, w jej dolnej części, nad umywalką (ok. 2 m od prysznica walk-in) | ok. 2,0–2,2 m; w stronę ścian zewnętrznych | całą łazienkę | ściana g-k jest za czujnikiem; skraj wiązki obejmuje przedpokój przy drzwiach łazienki, więc trzeba go wykluczyć; montaż z dala od wody; do systemu trafia tylko informacja „zajęta / wolna” |
| **M5 Salon (RTV)** | ściana RTV nad telewizorem | ok. 2,0–2,2 m; w stronę narożnika i stołu | narożnik (także osobę leżącą, którą oparcie częściowo zasłania przed kamerą), środek salonu, lewą stronę stołu | za czujnikiem jest gruba ściana biura |
| **M6 Aneks i jadalnia** | narożnik nad początkiem zabudowy kuchennej, obok lodówki, na ścianie zewnętrznej; uchwyt ustawiony ukośnie | ok. 2,3–2,4 m (nad szafkami); w stronę stołu i drzwi balkonowych, w dół | zlew, płytę, stół z obu stron, drzwi balkonowe, przedpokój przy łazience, a na skraju wejście | za czujnikiem jest ściana zewnętrzna; skraj wiązki sięga dolnej części łazienki (częściowo zasłania ją lodówka), więc trzeba ją wykluczyć; przez szybę drzwi balkonowych może wykrywać osoby na balkonie, do sprawdzenia |
| **M7 Korytarz** | przy końcu szafy przy wejściu, w rogu przy schowku | ok. 2,0 m; w stronę drzwi do pokoju dziecka, biura i schowka | przejścia do pokoi prywatnych | wiązka wchodzi do schowka (wentylatory), pokoju dziecka i biura, więc trzeba je wykluczyć; przydaje się głównie wtedy, gdy kamery są wyłączone |

**Wysokość:** proponuję montaż na ścianach, nie na suficie. Sufit ma ok. 2,8–2,9 m, a np. Aqara FP2 jest przewidziany do montażu sufitowego na wysokości 2,5–2,8 m, więc byłby na granicy zakresu.

## 3. Jak ściany wpływają na radar

| Przegroda | Czy fale radaru przez nią przechodzą | Co z tym robimy |
| :--- | :--- | :--- |
| szklana ścianka między sypialnią a biurem | prawie bez przeszkód (zwykłe szkło) | M1 i M2 widzą się nawzajem. Strefy są obowiązkowe: każdy czujnik liczy tylko swoją część pomieszczenia |
| cegła dziurawka na sztorc (pokój dziecka – sypialnia/biuro) | ściana jest cienka (ok. 9–10 cm z tynkiem), więc częściowo przepuszcza, zwłaszcza fale 24 GHz | M3 jest montowany plecami do tej ściany. M1 i M2 mają ją na końcu zasięgu, więc to, co za nią, wykluczamy strefami |
| płyty g-k (łazienka – salon) | słabo tłumią, zwłaszcza fale 24 GHz | M4 jest montowany plecami do g-k. Czujniki w salonie nie są skierowane na łazienkę, a resztę wiązki wykluczamy strefami |
| grube ściany zewnętrzne | dobrze izolują | przy nich montujemy czujniki (M1, M6), żeby za czujnikiem nie było innego pomieszczenia |

**Zasada:** przez szkło i cienkie ściany radar zawsze coś „widzi”. O tym, w którym pomieszczeniu ktoś jest, decydują strefy zdefiniowane na podstawie pozycji wykrytych osób, a nie sam zasięg czujnika.

## 4. Jakie czujniki wybrać

Czego wymaga Alfred:
- **Praca lokalna, bez chmury (STRICT_LOCAL).** Pozycje osób to surowe dane (klasa S4) i nie mogą wychodzić poza sieć domową.
- **Wykrywanie osoby nieruchomej**: śpiącej, pracującej przy biurku, stojącej pod prysznicem. Samo wykrywanie ruchu nie wystarczy.
- **Strefy definiowane w samym czujniku**, żeby odciąć to, co widać przez szkło i ściany.
- **Współrzędne (x, y)** tam, gdzie dane łączymy z obrazem z kamery, czyli w salonie. W pokojach bez kamer wystarczą strefy.

| Rodzaj czujnika | Zalety | Wady | Gdzie pasuje |
| :--- | :--- | :--- | :--- |
| czujniki z oprogramowaniem ESPHome, łączące radar śledzący osoby (x, y) z radarem wykrywającym osoby nieruchome; np. Everything Presence Pro, Sensy-One S1 Pro / E1 Pro (do sprawdzenia przed zakupem) | działają w pełni lokalnie, współrzędne trafiają do Home Assistant, obsługują strefy, część modeli ma zasilanie przez kabel sieciowy (PoE) | radar śledzący pracuje zwykle na 24 GHz: gorzej wykrywa osoby nieruchome (dlatego jest drugi radar) i łatwiej przechodzi przez g-k | M5, M6, M7 (łączenie danych z kamerą); nadają się też na M1–M3 |
| Aqara FP2 (60 GHz) | dobrze wykrywa osoby nieruchome, śledzi do 5 osób, obsługuje wiele stref, fale 60 GHz słabiej przechodzą przez ściany | lokalnie (przez HomeKit lub Matter) podaje **tylko zajętość stref, bez współrzędnych**; do konfiguracji potrzebna jest aplikacja i chmura Aqara, a domyślnie czujnik jest stale połączony z chmurą | pokoje bez kamer (M1–M4), pod warunkiem że **po konfiguracji odetniesz mu internet** (VLAN dla urządzeń IoT, zasada R6) |

**DESIGN.md:** w pkt 2.2 zapisałem już, że czujniki mmWave muszą podawać pozycje osób lokalnie, a FP2 tego nie robi (współrzędne da się z niego dostać tylko przez chmurę Aqara albo nieoficjalnymi sposobami).

**Łazienka:** wystarczy czujnik, który przekazuje do Home Assistant tylko informację „zajęta / wolna”, bez współrzędnych. To też lepsze dla prywatności. Tu brak współrzędnych w FP2 jest zaletą.

**Przed zakupem wszystkich czujników:** proponuję test na 2–3 sztukach, M1 + M2 (szkło) i M4 (g-k). Warto sprawdzić dwie rzeczy:
- czy strefy skutecznie odcinają sąsiednie pomieszczenie;
- czy czujnik nie „gubi” osoby śpiącej albo stojącej pod prysznicem.

## 4a. Propozycja konkretnych modeli (15.12)

**Rekomendacja: Everything Presence Pro** (Everything Smart Technology) w M1, M2, M3, M5, M6 i M7, a w łazience (M4) prostszy czujnik obecności.

| Cecha | Everything Presence Pro |
| :--- | :--- |
| radary | dwa, 24 GHz: śledzący (Hi-Link LD2450 — do 3 osób ze współrzędnymi $(x, y)$, do ok. 6 m) i wykrywający osoby nieruchome (DFRobot SEN0609) |
| dodatkowo | czujnik ruchu PIR, temperatura, wilgotność, natężenie światła; wyjście przekaźnikowe i styk sabotażowy (np. do linii alarmu) |
| strefy | do 4 stref wykrywania i 2 stref wykluczonych |
| zasilanie i łączność | PoE (802.3af) z Ethernetem albo USB-C z Wi-Fi; Bluetooth (np. jako pośrednik Bluetooth dla Home Assistant) |
| oprogramowanie | ESPHome, działa w pełni lokalnie, bez chmury |
| cena | ok. 67 GBP, czyli ok. 350–450 zł za sztukę z wysyłką z Wielkiej Brytanii (cło i VAT do sprawdzenia) |

**Dlaczego ten model:**
- łączy to, czego Alfred potrzebuje w jednym urządzeniu: współrzędne osób do łączenia z obrazem z kamery i do bilansu osób oraz wykrywanie osoby nieruchomej (śpiącej, pracującej przy biurku);
- PIR daje natychmiastową reakcję na ruch, a radar statyczny pilnuje, żeby osoba nie „znikła”, gdy siedzi bez ruchu;
- PoE oznacza jeden kabel (zasilanie i sieć) i brak obciążenia Wi-Fi. Wymaga switcha PoE albo zasilaczy PoE w schowku. Bez kabla sieciowego czujnik działa z USB-C i Wi-Fi;
- ESPHome i lokalne działanie spełniają `STRICT_LOCAL`.

**Ograniczenia:** radar śledzący obsługuje do 3 osób na czujnik. Przy imprezie podstawą śledzenia w salonie jest kamera (DESIGN.md, pkt 1.6). Czujnik nie odróżni kota od człowieka — robi to tracker (bilans osób, kamera; DESIGN.md, pkt 3.2, krok 1).

**Łazienka (M4):** wystarczy obecność, bez współrzędnych. Propozycja: **Apollo MSR-2** (radar LD2410B wykrywający osoby nieruchome, ESPHome, USB-C, ok. 200 zł). Można też użyć Everything Presence Pro dla jednolitości i przekazywać tylko „zajęta / wolna”.

**Warianty kosztów:**

| Wariant | Skład | Koszt (orientacyjnie) |
| :--- | :--- | :--- |
| zalecany | 6 × Everything Presence Pro + Apollo MSR-2 w łazience | ok. 2,3–2,9 tys. zł |
| oszczędny | Everything Presence Pro w sypialni, biurze i pokoju Romka (M1–M3); w salonie (M5–M7) Apollo MTR-1 (sam radar śledzący LD2450, USB-C, ok. 160–250 zł), bo osoby nieruchome widzi tam kamera; Apollo MSR-2 w łazience | ok. 1,7–2,3 tys. zł |

**Pilotaż przed zakupem wszystkich:** Everything Presence Pro na M1 i M2 (szkło między sypialnią a biurem) oraz czujnik w łazience (ściana g-k). Sprawdzić, czy strefy odcinają sąsiednie pomieszczenie i czy czujnik nie „gubi” osoby śpiącej.

## 5. Kontaktrony, czujki PIR i pozostałe czujniki

- **Kontaktrony** są na drzwiach wejściowych, łazienkowych i balkonowych. Więcej nie trzeba: drzwi wewnętrzne są zwykle lekko uchylone, więc kontaktron i tak nie zarejestrowałby przejścia. Przejścia między pomieszczeniami wykrywają strefy przy drzwiach w czujnikach mmWave.
- **Czujki ruchu PIR systemu alarmowego** (pod sufitem w każdym pokoju, pokrycie ok. 110–120°: w salonie obok Reolinka, w pozostałych pokojach przy drzwiach) można odczytywać przez PLC i wykorzystać jako dodatkowy sygnał ruchu. Szkło nie przepuszcza podczerwieni, a sypialnia nie ma własnej czujki (przewodowej nie będzie), więc przy zamkniętych drzwiach przesuwnych alarm jej nie widzi. Lukę częściowo zapełni M1: gdy alarm jest uzbrojony, a M1 wykryje kogoś w sypialni, Alfred wysyła alert domownikom (to powiadomienie, nie linia alarmu). Alternatywa: bezprzewodowa czujka włączona do alarmu.
- **Czujniki temperatury i wilgotności Aqara** są w każdym pomieszczeniu, także osobno w biurze i w sypialni.
- **Drzwi do pokoju Romka** są zamknięte, gdy Romek śpi. Kontaktron na tych drzwiach byłby prostym sygnałem „Romek śpi” (opcjonalnie).

## 6. Prywatność i bezpieczeństwo montażu

- **Klasy danych:**
  - pozycje osób z czujników mmWave to klasa S4: nie wychodzą poza Newtona i sieć domową;
  - informacje o śnie w sypialni i pokoju dziecka oraz o zajętości łazienki to klasa S3;
  - z łazienki zapisujemy tylko stan „zajęta / wolna”, bez historii pozycji, bo czas i częstotliwość korzystania z łazienki mówią coś o zdrowiu.
- **Sieć:** czujniki w osobnej sieci VLAN dla urządzeń IoT, bez dostępu do internetu. W ESPHome włączone szyfrowanie komunikacji (klucz API).
- **Pokój dziecka:** czujnik i kabel poza zasięgiem dziecka (co najmniej 1,8 m, kabel w listwie albo w ścianie). Luźny kabel przy łóżku dziecka grozi zaplątaniem. Radar mmWave ma bardzo małą moc, ale nie jest medycznym monitorem oddechu.
- **Łazienka:** czujnik poza strefami 0–2 wokół prysznica (strefy mokre według norm instalacji w łazienkach). Prysznic walk-in jest w prawej części łazienki, za szklaną ścianką, a M4 nad umywalką — ok. 2 m od niego. Zasilacz 5 V poza łazienką albo w miejscu, gdzie jest dozwolony.
- **Ruchome przedmioty, które trzeba wykluczyć strefami**, bo radar wziąłby je za ludzi: żaluzje klimatyzatora (wisi pod kamerą nad narożnikiem stołu, w zasięgu M5 i M6), okap, zasłony poruszane nawiewem, robot sprzątający, opuszczany ekran projekcyjny.
- **Zasilanie:** czujnik zasilany przez USB potrzebuje gniazdka albo przewodu w miejscu montażu, ok. 2 m nad podłogą. Jeśli w danym miejscu jest kabel sieciowy, wersja PoE zapewnia przez niego zasilanie i połączenie (bez Wi-Fi).

## 7. Jak to współpracuje z Alfredem

- Dla każdego czujnika zapisujemy, gdzie wisi i w którą stronę patrzy. Dzięki temu pozycje, które podaje, przeliczamy na układ współrzędnych planu, ten sam co dla kamery.
- W salonie moduł śledzenia łączy osoby widziane przez kamerę z osobami wykrytymi przez mmWave w tych samych miejscach. Kto jest kim, ustala kamera i rozpoznawanie głosu.
- W pokojach bez kamer kto jest kim wynika z rejestru obecności (kto przez które drzwi wszedł) i z głosu. Czujnik mmWave mówi tylko, czy ktoś jest w pokoju i w której jego części.
- Przykładowe strefy: „łóżko – lewa / prawa strona”, „biurko – lewe / prawe stanowisko”, „łóżko dziecka”, „narożnik”, „stół”, „aneks”.
- Obciążenie Newtona jest pomijalne: kilka czujników przesyła po kilkanaście odczytów na sekundę.

## 8. Pytania

1. Klimatyzator AUX: odpowiedziane. Wisi pod kamerą nad narożnikiem stołu; jego okolicę wykluczamy strefami w M5 i M6 (zaznaczone na schemacie).
2. Robot sprzątający: odpowiedziane. Jest robot Xiaomi (uruchamiany rzadko) i kot. Oba obsługuje DESIGN.md (pkt 1.6 i 3.2, krok 1); do ustalenia zostało położenie stacji robota i miejsc kota.
3. Wanna czy prysznic w łazience: odpowiedziane. Prysznic walk-in w prawej części łazienki (za szklaną ścianką). M4 nad umywalką jest ok. 2 m od niego, czyli poza strefami mokrymi.
4. Czy w proponowanych miejscach są gniazdka albo kabel sieciowy? Od tego zależy, czy Everything Presence Pro będzie zasilany przez PoE, czy z USB-C. Czy switch w schowku ma PoE?
5. Czy wpisać tę propozycję do DESIGN.md? Strefy `lazienka`, `schowek`, `balkon` i `korytarz` są już w pkt 1.1. Lista czujników trafi do pkt 2.2 po zatwierdzeniu (DESIGN.md, sekcja 6).
