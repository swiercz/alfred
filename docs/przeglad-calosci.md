# Przegląd całego DESIGN.md (stan po zmianach z 15.12)

> **Zakres:** cały [DESIGN.md](../DESIGN.md) po dzisiejszych zmianach (sekcja 1 przebudowana, pkt 2.2 uzupełniony o rzut, czujniki i plany).
>
> **Priorytety:** `P0` — sprzeczność albo luka, która zablokuje implementację lub zepsuje główną funkcję · `P1` — ważne usprawnienie · `P2` — dopracowanie.
>
> **Status (15.12, wersja 2.9):** odpowiedzi na pytania z rozdz. 6 i poprawki z rozdz. 1–3 są już w [DESIGN.md](../DESIGN.md) (historia zmian w sekcji 8). Mikrofony: [mikrofony.md](mikrofony.md). Punkty, które pozostały otwarte, przeniosłem do sekcji 6 DESIGN.md.

## 0. Najważniejsze wnioski

1. **Sekcje 3–5 opisują jeszcze stary projekt** i w wielu miejscach przeczą sekcjom 1–2: stare tryby, brak kategorii osób, Gemini 2.5, Qwen na GPU robiący L2, Alexa jako mikrofon, Dahua w salonie, L3 „całkowicie zablokowane” przy gościach. Agent, który będzie budował system według sekcji 5, zbuduje stary system. → rozdz. 1
2. **Alfred prawie nie ma własnych mikrofonów.** W salonie, jadalni, kuchni i sypialni są tylko Alexy, a z Alexy nie da się pobrać dźwięku do Alfreda. Mikrofonem jest tylko planowany tablet przy wejściu i zestaw w biurze. Bez tego nie zadziała główna funkcja: rozmowa, mediator, Wingman. → rozdz. 2.1
3. **Nigdzie nie określono kalendarzy**, a korzysta z nich wiele funkcji: Wingman, briefing, wykrywanie spotkań w pkt 1.10, narzędzie `get_calendar_events`. Kalendarz służbowy może podlegać tym samym ograniczeniom pracodawcy co komputer służbowy. → rozdz. 2.2
4. **Zwierzę albo robot sprzątający zepsułyby śledzenie osób.** Czujnik mmWave widzi je jak człowieka. Alfred uzna je za Obcego i przełączy mieszkanie w najsurowszy tryb. → rozdz. 2.3
5. **Brakuje kilku zabezpieczeń:** ochrony przed wstrzykiwaniem poleceń (teraz synteza wiadomości trafia do Gemini, który sam wywołuje narzędzia), pełnej listy twardych blokad, ochrony sejfu Marty przed administratorem repozytorium i zasad dla nagrań z kamer. → rozdz. 2 i 4
6. **Z dzisiejszych decyzji wynikają drobne, ale ważne uzupełnienia:** co robić, gdy skończą się limity wszystkich modeli Gemini albo ElevenLabs, przypinanie wersji modeli, Nuki jako źródło tożsamości, tryb opiekuna, w którym nikt nie może wywołać Alfreda. → rozdz. 3

## 1. Sprzeczności między sekcjami (P0)

| Miejsce | Co jest teraz | Z czym jest sprzeczne | Co zmienić |
| :--- | :--- | :--- | :--- |
| [2.1](../DESIGN.md), [3.3.A](../DESIGN.md) | Qwen na GPU robi klasyfikację, sanityzację, kompresję L2 i analizę Wingmana | pkt 1.8: L2 i Wingman w tle na CPU, GPU tylko do zamiany mowy na tekst i krótkich klasyfikacji | poprawić przydział GPU; dopisać lokalny model do zadań w tle na drugim gnieździe CPU |
| [2.1](../DESIGN.md) (Athlon) | „harmonogramy porannych briefingów i zadania wsadowe” | briefingi generuje model na Newtonie | Athlon tylko uruchamia zadania według harmonogramu; sam modeli nie uruchomi (brak AVX) |
| [3.1](../DESIGN.md) (schemat) | Dahua w salonie, mmWave jako „przyszłe”, Qwen na GPU robi L2 | 2.2, 1.6, 1.8 | przerysować schemat |
| [3.2 krok 1](../DESIGN.md), [4.1](../DESIGN.md) | 4 tryby; `role: resident / guest` | pkt 1.2 (9 trybów i 2 nakładki), pkt 1.6 (kategorie, `is_child`, pewność tożsamości) | nowe wartości i pola |
| [3.2 krok 2](../DESIGN.md), [4.1](../DESIGN.md) | wybór mikrofonu spośród `alexa_rtv` i `alexa_bedroom`; AEC odejmuje dźwięk Denona | Alexa nie może być mikrofonem Alfreda; brak sygnału wzorcowego z Denona | poprawić po decyzji o mikrofonach (rozdz. 2.1) |
| [3.2 krok 3](../DESIGN.md) | `guest:*`, `resident:child` | pkt 1.6: `family:`, `guest:`, `stranger:`, `resident:romek` | nowe identyfikatory |
| [3.2 krok 4](../DESIGN.md) | wtrącenie „po 0 ms”; Qwen składa kontekst w < 200 ms; pliki `brain/` ładowane według trybu mieszkania | pkt 1.9 (cele opóźnień), 1.8 (kontekst przygotowany w tle), 1.2 (kanał prywatny ma dostęp do sejfu zawsze) | przepisać krok |
| [3.2 krok 5](../DESIGN.md) | `gemini-2.5-flash/pro`; L3 i wiadomości odłączone przy gościach; mediator analizuje L1 + L2 | pkt 1.7 (Argon/Neon/Carbon), 1.2 (ograniczenia tylko na kanałach publicznych), 1.1 (do chmury tylko synteza) | przepisać krok |
| [3.3.B](../DESIGN.md) | L3 „całkowicie zablokowane w GUESTS”; `FTS5`; „3-letnie dziecko” | pkt 1.2 pkt 3; w PostgreSQL nie ma `FTS5`; Romek | poprawić; wyszukiwanie: `tsvector` + rozszerzenie BM25 + słownik polski |
| [4.2](../DESIGN.md) | tabele `users`, `known_guests`; `subject_type` tylko resident / guest; brak zakresów `RELATIVES` i `HIDE_FROM_CHILDREN` | pkt 1.6, pkt 1.2 pkt 6 | jeden rejestr osób z kategorią i `is_child`; nowe zakresy widoczności; tabele na dziennik wysyłek i zużycie Gemini |
| [4.3](../DESIGN.md) | dostępność narzędzi według trybów mieszkania | pkt 1.2 pkt 3 (o dostępie decyduje kanał) | kolumna „kanał publiczny / prywatny”; `manage_guest_profile` → `manage_person` z kategoriami |
| [5](../DESIGN.md) | plan wdrożenia bez nowych elementów | pkt 1.6–1.10 | nowe moduły: czujniki mmWave i łączenie śladów, rejestr osób, wybór modelu Gemini i limity, filtr na wyjściu, tryb rozmowy, gotowy kontekst, model w tle, lokalna obsługa prostych poleceń, testy scenariuszy prywatności |
| [nagłówek](../DESIGN.md) | wersja 2.8, 14.12 | dzisiejsze zmiany | wersja 2.9, data 15.12, historia zmian |

**Propozycja:** przepisać sekcje 3–5 jako następny krok. Będą wtedy spójne z sekcjami 1–2.

## 2. Luki w sprzęcie i integracjach

### 2.1. Mikrofony (P0)
Alexa wysyła dźwięk tylko do chmury Amazona i nie da się z niej pobrać dźwięku do Alfreda. W praktyce Alfred słyszy dziś tylko przy wejściu (tablet, jeszcze planowany) i w biurze. Proponuję trzy lokalne zestawy mikrofonów z usuwaniem echa i rozpoznawaniem kierunku głosu (np. ReSpeaker XVF3800 albo Home Assistant Voice):
- **nad stołem jadalnym, na suficie** — kolacje, mediator, Wingman. Nie na ścianie przy kamerze, bo tam wisi klimatyzator;
- **przy RTV, zamiast Alexy** — jeśli da się doprowadzić do niego dźwięk z Denona, usunie też odgłosy filmów;
- **w sypialni, zamiast Alexy** — tylko słowo wybudzające, bez zapisu rozmów.

### 2.2. Kalendarze (P0)
Trzeba ustalić, skąd Alfred bierze kalendarze (Google, iCloud, firmowy Exchange) i czy wolno mu czytać służbowy. Jeśli pracodawca na to nie pozwala, bezpiecznym wyjściem jest sama informacja „zajęty / wolny”, bez tytułów spotkań, np. z subskrypcji kalendarza. Tytuły spotkań służbowych nie powinny trafiać do Gemini, nawet jako synteza.

### 2.3. Zwierzęta i robot sprzątający (pytanie)
Czujnik mmWave nie odróżni psa, kota ani odkurzacza od człowieka. Jeśli coś takiego jest w domu, Alfred zobaczy „obcą osobę”. Tryb mieszkania przełączy się wtedy na najsurowszy i Alfred przestanie mówić. Rozwiązania: strefy wykluczone (np. trasa i stacja odkurzacza), odfiltrowanie małych lub nisko poruszających się obiektów w tych czujnikach, które to potrafią, i potwierdzenie obecności kamerą tam, gdzie ona widzi.

### 2.4. Czujniki bezpieczeństwa (P1)
Brakuje czujników dymu, czadu i zalania. Najważniejszy jest czujnik czadu w kotłowni (kocioł gazowy) oraz czujniki zalania pod zmywarką, pralką i w kotłowni. Do tego pilne alarmy, które działają w każdym trybie (funkcja F1 z analizy sekcji 1).

### 2.5. Nagrania z kamer (P1)
Dokument nie mówi, czy Reolink i Dahua nagrywają (karta SD, rejestrator, chmura producenta) ani jak długo. To też dane objęte STRICT_LOCAL. Trzeba ustalić:
- czy kamery w ogóle nagrywają, a jeśli tak, to gdzie i jak długo;
- czy chmura Reolinka i Dahua jest wyłączona;
- kto ma dostęp do nagrań;
- jak długo przechowywać nagrania z korytarza kamienicy (część wspólna budynku).

### 2.6. Sieć (P1)
Kamery, czujniki mmWave i inne urządzenia IoT powinny być w osobnej sieci (VLAN) bez dostępu do internetu. Dziś dokument mówi tak tylko o Tapo. Maszyna wirtualna Alfreda powinna łączyć się wyłącznie z listą dozwolonych usług (Gemini, ElevenLabs). Warto to dopisać do wymagań bezpieczeństwa w pkt 1.9.

### 2.7. Kopie zapasowe (P2)
Brakuje zasad kopii zapasowych bazy (L3, archiwum wiadomości, rejestr osób) i plików `brain/`. Kopie powinny być szyfrowane. Trzeba też ustalić, jak usunięcie danych na życzenie domownika dotyczy kopii.

### 2.8. Luka w alarmie w sypialni (P1)
W analizie czujników mmWave zaproponowałem rozwiązanie: gdy alarm jest uzbrojony, a czujnik M1 wykryje ruch w sypialni, Alfred wysyła alert na zegarki. Warto to dopisać do designu, bo przewodowej czujki w sypialni nie będzie.

## 3. Uzupełnienia wynikające z dzisiejszych decyzji (P1)

1. **Ostatni krok po wyczerpaniu limitów wszystkich modeli Gemini.** Odpowiada wtedy model lokalny na Newtonie: krócej i prościej. Domownik dostaje informację, że Alfred działa w trybie oszczędnym.
2. **Zapasowy głos.** Gdy skończy się limit ElevenLabs albo usługa nie działa, Alfred mówi lokalnym głosem Piper. Są polskie głosy, a Piper działa na CPU Newtona.
3. **Wersje modeli Gemini.** Warto przypiąć konkretne wersje i sprawdzać w odpowiedzi, który model faktycznie odpowiedział. Argon jest przekierowywany na Carbon, więc koszt i zachowanie mogą się zmienić bez ostrzeżenia. Do tego mały zestaw testów po polsku, uruchamiany przy każdej zmianie modelu: persona, mówienie od ogółu do szczegółu, dżingiel, zasady prywatności.
4. **Nuki jako źródło tożsamości.** Zamek zapisuje, czyj odcisk palca albo kod otworzył drzwi. To mocny sygnał przy wejściu, zanim kamery rozpoznają twarz. Trzeba sprawdzić, czy integracja z Home Assistant przekazuje tę informację.
5. **Tryb opiekuna (`CARETAKER`).** Gdy z Romkiem zostają dziadkowie albo niania, nikt nie może wywołać Alfreda. Rozwiązania: krótka lista poleceń dla zaufanej rodziny (światło, muzyka, minutnik) albo polecenia wysyłane przez rodziców z Signala.
6. **Alarm a śledzenie osób.** Alfred wie, kto jest w domu. Przy uzbrajaniu może więc wybrać tryb nocny albo pełny. Gdy wszyscy wyjdą, może zaproponować uzbrojenie na zegarku. Może też ostrzec, że sypialnia nie ma czujki.
7. **Gotowy kontekst a zmiana trybu.** Jeśli tryb mieszkania zmienił się po ostatnim odświeżeniu kontekstu, ścieżka krytyczna stosuje bardziej restrykcyjny z dwóch.
8. **Obciążenie przy imprezie.** Przy wielu osobach analiza obrazu i ponowna identyfikacja powinny działać rzadziej, żeby nie zabrać CPU odpowiedziom. Warto zapisać te limity w pkt 1.9.
9. **Wideorozmowa przy dwóch osobach w biurze.** Gdy Marta siedzi przy drugim biurku, zasada osoby samotnej nie zadziała. Zostają kalendarz, głos z głośników komputera i ręczne włączenie, więc fizyczny przycisk na biurku jest tu najpewniejszy.

## 4. Wciąż otwarte z wcześniejszych analiz

| Punkt | Temat | Dlaczego warto wrócić |
| :--- | :--- | :--- |
| U14 | sejf Marty w repozytorium git | Przemek jako administrator może go przeczytać, a historia gita zachowuje każdy sekret |
| U19 | pełna lista twardych blokad | brak blokad: otwierania przez domofon (jeśli zintegrowany), wyłączania linii alarmu, wyłączania czujek i kamer, zakresów temperatur, windy projektora przed wystygnięciem |
| U20 | wstrzykiwanie poleceń | wiadomości od obcych osób i wypowiedzi gości mogą zawierać polecenia; synteza trafia teraz do Gemini, który sam wywołuje narzędzia |
| U21 | kanał tekstowy dla Marty | Signal jest podłączony tylko do konta Przemka. Do sprawdzenia: wiadomości w *Note to Self* zwykle nie wywołują powiadomienia |
| U6, U7, U8 | mediator, dygresje, polszczyzna | spory osobiste, limit dygresji, wołacz i rodzaj gramatyczny |
| U17 | informowanie gości o nasłuchu | takt i kwestie prawne |
| F1–F17 | nowe funkcje | proponuję do pierwszej wersji: F1 (pilne alarmy), F3 (dziennik zdrowia Romka), F6 (poranny briefing), F7 (podsumowanie grup przedszkolnych), F11 (komunikaty w pomieszczeniu adresata), F16 (panel prywatności) |

## 5. Sam dokument (P2)

- **Wersja i historia zmian:** nagłówek nadal mówi o wersji 2.8 z 14.12. Proponuję 2.9 i krótką historię zmian na końcu.
- **Słownik pojęć:** L1–L3, kanał publiczny i prywatny, tryby, kategorie, *sticky identity*, ścieżka krytyczna. Ułatwi pracę agentowi, który będzie budował system.
- **Rejestr decyzji:** dzisiejsze ustalenia z uzasadnieniem, np. w `docs/decyzje.md`: do chmury tylko synteza, ograniczenia tylko na kanałach publicznych, śledzenie mmWave, kategorie osób, routing Gemini, brak oprogramowania na komputerze służbowym, sypialnia bez czujki PIR.
- **Lista otwartych kwestii** w samym dokumencie, żeby nie ginęły w rozmowach.
- **Nazwa serwera:** dopisać „Newton” w pkt 2.1.

## 6. Pytania

1. Czy kupujemy lokalne mikrofony (nad stołem, przy RTV, w sypialni) i co dalej z Alexami?
2. Jakie kalendarze ma czytać Alfred i czy wolno mu sięgać do służbowego, choćby tylko po informację o zajętości?
3. Czy macie zwierzę albo robota sprzątającego?
4. Czy kamery nagrywają, a jeśli tak, to gdzie i jak długo? Czy są połączone z chmurą producenta?
5. Czy mam teraz przepisać sekcje 3–5 pod nowe wymagania?
