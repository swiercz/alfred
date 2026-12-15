# Mikrofony i głośniki Alfreda: propozycja zakupu

> **Na podstawie:** odległości z rzutu mieszkania (dokładność ok. ±0,3 m), wymagań z [DESIGN.md](../DESIGN.md) (pkt 1.1, 1.8, 1.9, 1.10) i cen z polskich sklepów (grudzień 2026). Ceny są orientacyjne, przed zakupem trzeba je sprawdzić.

![Propozycja węzłów audio](img/schemat_audio.png)

## 1. W skrócie

- **Stół jadalny:** mikrofon konferencyjny **Jabra Speak2 40** (ok. 430–450 zł) i używany mini-PC pod blatem, np. **Dell Wyse 5070**, taki sam jak w biurze (ok. 250–400 zł). Dobrze zbiera rozmowę przy stole i ma głośnik, z którego Alfred odpowiada. Usuwa echo sprzętowo, ma przycisk wyciszenia i jest odporny na zachlapanie (IP64).
- **Aneks kuchenny, szafka RTV i sypialnia:** satelity **Home Assistant Voice** (Preview Edition, ok. 299 zł za sztukę). Słowo „Alfred” wykrywają w samym urządzeniu i dopiero po nim wysyłają dźwięk.
- **Koszt:** ok. 1,6–1,75 tys. zł. Wariant oszczędny kosztuje ok. 1,1–1,3 tys. zł.
- **Alexy:** nie mogą być mikrofonami Alfreda, bo dźwięk z nich trafia tylko do chmury Amazona. Mogą zostać do muzyki albo ustąpić miejsca satelitom.

## 2. Dwa rodzaje węzłów

| Rodzaj | Co robi | Gdzie |
| :--- | :--- | :--- |
| **ciągły** | wysyła do Newtona każdą wykrytą mowę (po wycięciu ciszy), z której powstają L1 i L2; wykrywa słowo „Alfred”; odtwarza odpowiedzi | tablet przy wejściu, stół, biuro |
| **tylko słowo wybudzające** | do słowa „Alfred” niczego nie wysyła; potem wysyła polecenie i odtwarza odpowiedź | aneks, RTV, sypialnia |

Dlaczego węzeł przy RTV nie słucha rozmów cały czas:
- zapisywałby do L1 dialogi z filmów;
- usunięcie dźwięku z telewizora wymaga sygnału wzorcowego z Denona, a strefa Zone 2 w AVR-X2800H powtarza źródła HDMI tylko jako 2-kanałowe PCM. Filmy i PS5 często grają wielokanałowo, więc taki sygnał byłby zawodny.

W kuchni przeszkadza szum gotowania i okapu, a w sypialni najważniejsza jest prywatność.

## 3. Odległości (z rzutu)

| Od środka stołu do | Odległość | Wniosek |
| :--- | :--- | :--- |
| najdalszego krzesła | ok. 1,2 m | mikrofon konferencyjny na stole słyszy wszystkich siedzących |
| płyty indukcyjnej | ok. 3,0 m | poza zasięgiem mikrofonu na stole; kuchnia potrzebuje własnego węzła |
| zlewu | ok. 3,9 m | j.w. |
| telewizora | ok. 4,8 m | strefa RTV potrzebuje własnego węzła |
| tabletu przy wejściu | ok. 6 m | tablet obsługuje tylko przedpokój |

Jedno urządzenie nie pokryje strefy otwartej. Stół, przy którym toczą się rozmowy z gośćmi, potrzebuje najlepszego mikrofonu. Kuchni i RTV wystarczą tańsze satelity.

## 4. Stół: porównanie

| Opcja | Cena | Zalety | Wady |
| :--- | :--- | :--- | :--- |
| **Jabra Speak2 40** (USB) — **rekomendacja** | ok. 430–450 zł | 4 mikrofony z kształtowaniem wiązki; pełny dupleks, więc można przerwać Alfredowi w pół zdania; wyrównywanie głośności głosów; głośnik 50 mm; IP64; działa na Linuksie bez sterowników (USB Audio Class) | zbiera głos do 2,3 m (dla stołu 200×105 wystarczy, dla kuchni nie); kabel ma 80 cm, więc host musi być pod blatem albo potrzebny jest aktywny przedłużacz USB; nie podaje kierunku głosu |
| EMEET Luna (USB i Bluetooth) | ok. 230–300 zł | najtańsza | słabszy dźwięk i wykonanie; bateria i Bluetooth są zbędne przy pracy 24/7 |
| ReSpeaker XVF3800 (USB, Seeed) | ok. 270–300 zł + głośnik | procesor XMOS: usuwanie echa z sygnałem wzorcowym, kształtowanie wiązki, kierunek głosu, zasięg do 5 m; można go zawiesić pod sufitem nad stołem, bez kabla na stole | trzeba złożyć samemu (obudowa, głośnik, okablowanie); spod sufitu jest ok. 1,6 m do głów, więc stosunek głosu do szumu jest gorszy niż ze stołu; blisko klimatyzatora |
| Home Assistant Voice na stole | ok. 299 zł | nie potrzebuje hosta | tylko 2 mikrofony; standardowe oprogramowanie nie wysyła dźwięku w sposób ciągły (trzeba napisać własne); słabszy przy wielu mówcach |

**Dlaczego Jabra:** jest zaprojektowana dokładnie do tego, czego potrzebuje Alfred — zbierania głosu kilku osób siedzących wokół stołu. Za ok. 150–200 zł więcej niż najtańsza opcja daje wyraźnie lepszą jakość i odporność na zalanie. Przycisk wyciszenia widać, więc goście wiedzą, że to mikrofon, i mogą go wyłączyć. Stan przycisku host może odczytać przez USB (do sprawdzenia) i pokazać na Ulanzi.

**Host przy stole:** używany Dell Wyse 5070 z procesorem J4105, taki sam jak w biurze. Oba węzły mają wtedy ten sam system i to samo oprogramowanie (`edge_audio_daemon`: `Silero VAD`, `openWakeWord`, bufor wtrąceń i dżingli). Na Allegro kosztuje ok. 250–400 zł. Raspberry Pi 5 z 4 GB RAM kosztuje dziś ok. 555 zł, więc wychodzi drożej. Mini-PC można przykręcić pod blatem. Potrzebne jest gniazdko, a najlepiej także kabel sieciowy (zamiast Wi-Fi).

## 5. Satelity: aneks, RTV, sypialnia

**Home Assistant Voice (Preview Edition)** od Nabu Casa:
- **sprzęt:** ESP32-S3 i procesor dźwięku XMOS XU316 (usuwa echo własnego głośnika, tłumi szum, wyrównuje głośność), 2 mikrofony, głośnik, wyjście 3,5 mm, pierścień LED i fizyczny wyłącznik mikrofonu;
- **oprogramowanie:** ESPHome, otwarte;
- **słowo wybudzające:** wykrywane w urządzeniu (`microWakeWord`). Własny model słowa „Alfred” trzeba wytrenować na próbkach syntetycznych z polskich głosów i na nagraniach domowników.

| Miejsce | Gdzie postawić | Uwagi |
| :--- | :--- | :--- |
| aneks (A4) | blat między zlewem a płytą albo szafki górne, z dala od okapu | minutniki i polecenia przy gotowaniu |
| RTV (A5) | szafka RTV, obok Alexy albo zamiast niej | przy włączonym TV fałszywe wybudzenia ogranicza weryfikacja mówcy (pkt 1.1); cel: ≤ 1 na dobę (pkt 1.9) |
| sypialnia (A6) | przy łóżku | tylko słowo wybudzające; wyłącznik mikrofonu na noc albo dla gości |

**Połączenie z Alfredem:** preferowana jest własna konfiguracja ESPHome. Po słowie wybudzającym wysyła dźwięk prosto do bramki audio Alfreda na Newtonie. Zapasowo satelita może działać przez Assist w Home Assistant (protokół Wyoming). Sygnał „słucham” (LED) zapala się tylko wtedy, gdy przy satelicie tracker widzi Przemka lub Martę. Dzięki temu urządzenie nie reaguje na gości ani na Romka.

**Alternatywa:** ReSpeaker XVF3800 z XIAO ESP32-S3 (ok. 300–350 zł). Ma 4 mikrofony i podaje kierunek głosu, ale działa na oprogramowaniu społeczności. Warto po nią sięgnąć, jeśli 2 mikrofony okażą się za słabe, np. przy pracującym okapie.

## 6. Biuro i wejście (bez zakupów)

- **Biuro:** Dell Wyse i obecny zestaw głośnomówiący wystarczą. W trakcie rozmowy zdalnej węzeł działa jak satelita, czyli wykrywa tylko słowo „Alfred” (pkt 1.10).
- **Wejście:** planowany tablet Xiaomi Pad 7. Echo usuwa system Android (tryb komunikacji głosowej). Węzeł jest ciągły.

## 7. Koszt

| Wariant | Skład | Koszt |
| :--- | :--- | :--- |
| **zalecany** | Jabra Speak2 40 + Dell Wyse 5070 (używany) + 3 × Home Assistant Voice | ok. 1 580–1 750 zł |
| oszczędny | EMEET Luna + Dell Wyse 5070 + 2 × Home Assistant Voice (RTV, sypialnia; bez kuchni) | ok. 1 080–1 300 zł |
| rozbudowa później | ReSpeaker XVF3800 przy RTV z sygnałem z Denona, jeśli to się uda (wtedy narożnik też może być węzłem ciągłym) | + ok. 300–400 zł |

## 8. Co to zmienia w DESIGN.md

- Alexy wypadają z arbitrażu mikrofonów. Nowe węzły to `tablet_entrance`, `table_dining`, `office`, `kitchen`, `rtv` i `bedroom`.
- **Echo:**
  - każdy węzeł sprzętowo usuwa echo własnego głośnika;
  - głos Alfreda, który słyszą inne węzły, jest odrzucany na podstawie znacznika czasu odtwarzania i profilu głosu Alfreda.
- **TV:** węzeł RTV nie zapisuje rozmów, więc dialogi z filmów nie trafiają do L1.
- **Pojemność:** do 6 strumieni naraz (3 węzły ciągłe i 3 satelity po słowie wybudzającym). Dotąd w pkt 1.9 były 4.
- Wpisane w pkt 2.2 (jako planowane) oraz w pkt 3.2 i 3.3.C.

## 9. Pytania

1. Czy przy stole jest gniazdko? Czy da się doprowadzić kabel sieciowy pod blat?
2. Co z Alexami: zostają do muzyki czy wymieniamy je na satelity?
3. Po której stronie łóżka postawić satelitę w sypialni?
4. Kuchnia: satelita na blacie czy na szafkach górnych? Gdzie jest okap?
