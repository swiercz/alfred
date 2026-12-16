# Plan mieszkania a Alfred: kamera, mikrofony, strefy

> **Źródło:** plan w PDF (str. 1: wymiary i przeznaczenie pomieszczeń; str. 2: meble, a czerwona gwiazdka oznacza kamerę Reolink 180°). „Góra / dół / lewo / prawo” odnoszą się do rzutu: góra to ściana z drzwiami wejściowymi. Odległości szacuję ze skali wymiaru „270”, więc mogą się różnić od rzeczywistych o ok. 15%.
>
> Fakty z planu wpisałem do [DESIGN.md, pkt 2.2](../DESIGN.md). Poniższej analizy i propozycji tam nie wpisywałem.
>
> **Aktualizacja:** kamera widzi zlew i płytę indukcyjną, więc nie trzeba jej obracać. Reolink wisi na wysokości 280 cm, sypialnia z biurem ma 20 m², znane jest miejsce tabletu, a kamera Dahua wisi poza mieszkaniem, na korytarzu kamienicy. Rozmieszczenie czujników mmWave opisałem w osobnym pliku: [czujniki_mmwave.md](czujniki-mmwave.md).
>
> **Aktualizacja 2 (15.12, wieczorem):** w biurze nie ma zestawu głośnomówiącego, a ciągły nasłuch ma działać w salonie, biurze i sypialni. Aktualna propozycja węzłów audio: [mikrofony.md](mikrofony.md).

![Plan z urządzeniami i czujnikami](img/plan_urzadzenia.png)

## 1. Strefy: co widzi kamera, co słyszą mikrofony

Kamera wisi pod sufitem (280 cm) na narożniku ściany przy stole jadalnym i patrzy po przekątnej salonu na szafę przy wejściu. Widzi całą zabudowę kuchenną, łącznie z płytą indukcyjną. Poza kadrem są drzwi balkonowe, balkon i prawa strona stołu tuż przy kamerze.

| Strefa (proponowana nazwa) | Reolink | Twarze w obrazie | Mikrofon dziś | Co dodać |
| :--- | :--- | :--- | :--- | :--- |
| `przedpokoj_wejscie` | ✅ ok. 6 m | od przodu przy wchodzeniu, ale za małe, żeby pewnie rozpoznać | tablet (planowany) | Dahua na korytarzu kamienicy widzi osoby przy drzwiach (wychodzące od przodu); kontaktron na drzwiach wejściowych |
| `korytarz` (drzwi do pokoju dziecka, biura, schowka) | ✅ 6–7 m, widać tylko dojścia | plecy przy wchodzeniu do pokoi, przód przy wychodzeniu (daleko) | tablet, daleko | kontaktrony na drzwiach |
| `salon_rtv` | ✅ 3–5 m | z boku lub od tyłu (siedzący patrzą na RTV) | Alexa, której Alfred nie może użyć jako mikrofonu (pytanie Q1 z poprzedniej analizy) | własny mikrofon Alfreda przy RTV zamiast Alexy |
| `stol_jadalny` | ✅ lewa strona i szczyt 1–1,5 m; prawa strona tuż przy kamerze, na krawędzi obrazu | **od przodu po lewej stronie**, z ukosa u szczytu; to najlepsze miejsce w mieszkaniu do rozpoznawania twarzy | **brak** (tablet ok. 5 m) | zestaw kilku mikrofonów rozpoznający kierunek głosu, nad stołem (z dala od klimatyzatora) |
| `aneks_kuchenny` | ✅ cała zabudowa: lodówka, zlew i płyta indukcyjna (potwierdzone) | z boku lub od tyłu | brak (tablet 4–5 m) | ten sam mikrofon co przy stole; ewentualnie czujnik obecności mmWave |
| `balkon` | ❌ | – | – | kontaktron na drzwiach balkonowych (już jest) |
| `lazienka` | ❌ | – | – | kontaktron drzwi i czujnik wilgotności; czujnik mmWave (M4) |
| `schowek` | ❌ | – | – | kontaktron (bezpieczeństwo szafy sterowniczej) i czujnik temperatury |
| `pokoj_dziecka` | ❌ | – | – | kontaktron drzwi; czujnik mmWave (M3) |
| `biuro` | ❌ | – | zestaw głośnomówiący podłączony do Wyse | czujnik mmWave; kontaktron drzwi |
| `sypialnia` | ❌ | – | Alexa (Q1); mikrofon z biura 2–3 m dalej, za szkłem | czujnik mmWave; kontaktron na drzwiach przesuwnych |

**Potwierdzone:** kamera widzi płytę indukcyjną, więc obracać jej nie trzeba.

## 2. Wnioski dla Alfreda

1. **Przy stole jadalnym nie ma żadnego mikrofonu.** A to tam toczą się kolacje z gośćmi, czyli główne sytuacje dla mediatora i Wingmana. Tablet przy wejściu jest ok. 5 m od stołu, a Alexy nie da się użyć. Proponuję zestaw mikrofonów z usuwaniem echa i rozpoznawaniem kierunku głosu (np. ReSpeaker XVF3800). Można go powiesić nad stołem (na suficie). Nie na ścianie przy kamerze: tam, nad narożnikiem stołu, wisi klimatyzator, którego wentylator zagłuszałby mowę. Kamera i tak jest tuż obok, więc przy stole najłatwiej będzie ustalić, która osoba mówi.
2. **Szklana ścianka sprawia, że sypialnia i biuro to dla dźwięku i światła jedno pomieszczenie.** Mikrofon na biurku jest 2–3 m od łóżka. Skutki:
   - zasady prywatności sypialni (z poprzedniej analizy: U5) muszą obejmować też urządzenie w biurze;
   - wideorozmowy z biura (F15) słychać w sypialni;
   - nocne włączenie kinkietów Hue w biurze obudzi śpiącego.

   Potrzebny jest kontaktron na drzwiach przesuwnych i czujnik obecności w sypialni.
3. **Do sypialni można wejść tylko przez biuro.** Droga jest zawsze ta sama: korytarz (widoczny dla kamery) → biuro → sypialnia. Kontaktron na drzwiach przesuwnych i czujniki mmWave po obu stronach szkła wystarczą, żeby rejestr obecności (U10) wiedział, kto jest w sypialni.
4. **Kamera dobrze widzi przejścia między pomieszczeniami, ale nie ich wnętrza.** Widzi drzwi wejściowe i dojścia do wszystkich pomieszczeń prywatnych. Jedyne niewidoczne przejście prowadzi na balkon, a tam kontaktron już jest. To dobra podstawa rejestru obecności.
5. **Twarze kamera rozpozna głównie przy wejściu i przy stole.** Osoby na narożniku widzi z boku lub od tyłu, w kuchni od tyłu, a twarze przy wejściu są małe (Dahua na korytarzu kamienicy widzi od przodu osoby wychodzące). Dlatego tożsamość musi „iść” za śledzoną osobą. Przykład: jeśli do biura weszła tylko Marta, to wychodząca osoba też jest Martą. Jeśli weszły dwie osoby, trzeba rozstrzygnąć po głosie albo przy następnym ujęciu twarzy. Warto to zapisać jako wymaganie dla modułu śledzenia osób.
6. **Przeliczanie obrazu z kamery na współrzędne (x, y) na planie.** Wymiary z planu dają punkty odniesienia: narożniki szafy przy wejściu, szafki RTV i stołu oraz krawędzie futryn. Duo 2V skleja obraz z dwóch obiektywów, więc jedno proste przekształcenie perspektywy nie wystarczy. Trzeba skalibrować każdy obiektyw osobno albo zbudować siatkę punktów do przeliczania. To temat do sekcji 3.
7. **W schowku (3,1 m²) stoją QNAP, router i PLC.** Warto mierzyć tam temperaturę i wiedzieć, kiedy ktoś otwiera drzwi (F17).

## 3. Odczyt planu do sprawdzenia

| Element | Jak to odczytałem |
| :--- | :--- |
| Drzwi wejściowe | w górnej ścianie, między szafą 135×66 a łazienką; otwierane na zewnątrz (potwierdzone) |
| Pokój dziecka | wejście z korytarza, obok schowka |
| Biuro | wejście przez drzwi w skośnej ścianie od korytarza; brak okna |
| Sypialnia | wejście tylko przez biuro (drzwi przesuwne w szklanej ściance); okno w ścianie zewnętrznej |
| Łazienka | wejście z przedpokoju; na planie bez okna; prysznic walk-in w prawej części (potwierdzone) |
| Salon 46,5 m² | obejmuje aneks i przedpokój. W DESIGN.md było 52 m², zmieniłem na 46,5 m². Czy 52 m² nie obejmowało też schowka i balkonu? 46,5 + 3,1 + 2,9 ≈ 52,5 |
| Sypialnia + Biuro | 20 m² (potwierdzone) |

## 4. Pytania

1. Kamera Dahua i tablet: odpowiedziane (Dahua wisi poza mieszkaniem, na korytarzu kamienicy). E1001: odpowiedziane — półka ścienna po prawej stronie drzwi wejściowych (patrząc od mieszkania).
2. Płyta i zlew: odpowiedziane, kamera widzi oba.
3. Wysokość Reolinka: 280 cm.
4. Klimatyzator AUX: odpowiedziane. Wisi pod sufitem na środku ściany pod kamerą, nad narożnikiem stołu.
5. Czujniki mmWave w pokoju dziecka i w łazience: propozycja w [czujniki_mmwave.md](czujniki-mmwave.md).
6. Czy dodać plan do repozytorium (pliki PNG w `docs/` i link w DESIGN.md)? Mogę zamienić strony PDF na PNG narzędziami wbudowanymi w macOS. Potrzebuję tylko ścieżki do pliku. Uwaga: repozytorium jest też na GitHubie (`swiercz/alfred`). Plan mieszkania, rozmieszczenie kamer, ich martwe pola i opis alarmu powinny być tylko w repozytorium prywatnym.
