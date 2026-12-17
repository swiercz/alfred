# Przegląd i usprawnienia (DESIGN.md v2.21, stan na 16.12)

> Przegląd całego [DESIGN.md](../DESIGN.md), [DESIGN-domofon.md](../DESIGN-domofon.md), [DESIGN-wydatki.md](../DESIGN-wydatki.md), dokumentów w `docs/` i danych planu mieszkania. Cztery perspektywy: spójność dokumentu, prywatność i bezpieczeństwo, architektura i niezawodność, nowe funkcje i wygoda. Każde ustalenie jest sprawdzone w tekście; numery linii dotyczą DESIGN.md v2.21. Liczby oznaczone „szac.” to szacunki do potwierdzenia pomiarem. Fakty prawne to wskazówki, nie porada prawna. Poprzedni przegląd ([przeglad-calosci.md](przeglad-calosci.md)) jest już uwzględniony w dokumencie.

## Decyzje Przemka (16–17.12, wpisane do DESIGN.md v2.22–2.28)

| Punkt | Decyzja |
| :--- | :--- |
| P1 | Rozpoznawanie twarzy na Dahua zostaje. Sąsiedzi są Obcymi, bez powiązania z tożsamością, chyba że są częstymi gośćmi. Dahua nie ma mikrofonu. |
| P2 | Nagrania Reolinka i Tapo z dźwiękiem w QVR Pro (z kopią na Newtonie) to osobny proces i zostają. Mikrofony kamer będą źródłami dźwięku dla Alfreda, w pokoju Romka do poleceń i ciągłej transkrypcji; Tapo daje też pojedyncze klatki do identyfikacji osób (etap 1). |
| P4 | Romek nie zostaje sam dłużej niż kilka minut — bez osobnego stanu i alertów. |
| P5 | Dodatkowe czujniki dymu — na razie nie. |
| P6 | Alfreda wywołują tylko osoby z listy: dostęp pełny (Przemek, Marta) i podstawowy (np. siostra: proste polecenia i wiedza ogólna). Pamięć domu (L1–L3) głosem tylko dla Przemka i Marty. Dostęp podstawowy bez zamka i alarmu. Gość prosi o tryb prywatny domownika. |
| P7 | Plan Google AI Ultra. Według dokumentacji Antigravity plan ten nie obejmuje wywołań z własnych programów, więc Alfred potrzebuje płatnego Gemini API albo projektu Google Cloud (DESIGN.md, sekcja 6 pkt 12) — decyzja odłożona. Wysyłanie danych z sejfów w zadaniach w tle — nadal otwarte. |
| P8 | Poprawione: scenariusze 21, 23 i 24 bez rozmów telefonicznych, nowy test negatywny 25 (DESIGN-wydatki.md v0.6). |
| W3 | Zastąpione planem Przemka (DESIGN.md, sekcja 5): przygotowanie → śledzenie i identyfikacja z podglądem na planie → głos (polecenia HA i wiedza ogólna) → ciągła transkrypcja i pamięć → pełna funkcjonalność → kontekst mówcy → zdarzenia niewerbalne. Rozwiązuje to też S2 i S6. |
| W11 | UPS już jest: w schowku (QNAP i sieć) i w serwerowni (Newton). |
| S9, S13, S23 | Poprawione (zgoda Marty na pomysły z rozmów, nieaktualny odsyłacz, fazy domofonu D0–D2). |
| W5, U-c (17.12) | Wyświetlacze e-ink i Ulanzi wyłączone z projektu Alfreda (e-ink: pogoda i kalendarz co 15 min). Alfred publikuje neutralny status — bez imion i treści — w MQTT, Home Assistant i webhookach (DESIGN.md pkt 3.3.K); Ulanzi pokazuje go poza projektem. |
| N5, N6 (17.12) | Pominięte: kocioł pracuje w trybie pogodowym i utrzymuje stałą temperaturę; ogrzewanie, CWU i grzałka w łazience działają niezależnie od Alfreda (DESIGN.md v2.25–2.26). Alfred tylko włącza i wyłącza tryb `HOLIDAY` w Home Assistant, który obniża temperaturę w mieszkaniu i w zasobniku CWU podczas dłuższych nieobecności. W N1, N13, N16 i N17 odpada część dotycząca ogrzewania i grzałki, a w N18 nastawy temperatur zastępuje włączenie `HOLIDAY`. W P3 i S16 odpada przykład z limitem grzałki. |
| N4 (17.12) | Częściowo w DESIGN.md v2.27: poprawka ostatniego polecenia (*„nie, w sypialni”*) w ramach autopoprawek ze słownikiem domu (F26). „Cofnij” i rozróżnialne dźwięki potwierdzeń — nadal do decyzji. |
| W1 (17.12), GPU | Wariant B (DESIGN.md v2.28): całe rozpoznawanie mowy na CPU (Parakeet, drugie przejście Canary), polecenia rozpoznawane bez modelu językowego, GPU dla małego modelu językowego w tle. Częstotliwość L2 — nadal do decyzji ([optymalizacja.md](optymalizacja.md)). |
| W10 (17.12), Tracker | Śledzenie osób i rozpoznawanie tożsamości jako system niezależny od Alfreda, we własnej maszynie wirtualnej na przypiętych rdzeniach gniazda 1 (DESIGN.md v2.28, [DESIGN-tracker.md](../DESIGN-tracker.md)); alerty `INTRUSION` i z sypialni przez Home Assistant działają bez Alfreda. |

Pozostałe punkty czekają na decyzje albo na wdrożenie.

## 0. Najważniejsze wnioski

1. **Dwa ryzyka prawne leżą poza Alfredem.**
   - Rozpoznawanie twarzy kamerą Dahua na korytarzu kamienicy to przetwarzanie danych biometrycznych osób trzecich (RODO, art. 9).
   - Mikrofony w kamerach mogą nagrywać dźwięk w rejestratorze przez 7 dni. To omija zasadę „L1 tylko w RAM, 5 min”, tryb prywatny i zakaz zapisu rozmów telefonicznych (P1, P2).
2. **Twarde blokady istnieją tylko w kodzie Alfreda.** Omijają je:
   - szybka ścieżka przez rozpoznawanie intencji w Home Assistant,
   - token HA,
   - Modbus TCP,
   - tablet-kiosk,
   - zwykła aplikacja HA.

   Blokady trzeba powtórzyć w HA i w PLC (P3).
3. **Bezpieczeństwo Romka.**
   - Nie ma stanu „dziecko bez dorosłego”.
   - Nie ma alertu, gdy dziecko otwiera drzwi balkonowe albo wejściowe.
   - Nie ma czujników dymu w pokoju Romka i w sypialni. Jedyny czujnik wisi w salonie, a drzwi Romka są w nocy zamknięte (P4, P5).
4. **Dwa cele są nieosiągalne na obecnym sprzęcie bez zmian w projekcie.**
   - L2 co 15–30 s z modelu w tle o szybkości 6–12 tokenów/s nie nadąży: 400 tokenów to 33–67 s.
   - Dżingiel w ≤ 1 s wymaga szybszego rozpoznawania poleceń.

   Rozwiązania nie wymagają zakupu GPU (W1, W2).
5. **Plan wdrożenia jest ciężki dla jednej osoby.** Pierwsza odpowiedź głosowa pojawia się dopiero po etapach 0–3, a najbardziej ryzykowne założenia (CPU, opóźnienia, polskie rozpoznawanie mowy) są sprawdzane na końcu. Propozycja: 1–2 tygodnie pomiarów, potem „szkielet” z jednym węzłem audio (W3).
6. **Operacje.** Brakuje:
   - monitoringu niezależnego od Newtona,
   - kopii z określoną dopuszczalną utratą danych i czasem przywrócenia (RPO/RTO) oraz testami odtwarzania,
   - opisu startu Newtona po restarcie (Tang, VPN, GPU),
   - UPS,
   - procedury wdrożeń i wycofywania zmian (W6, W7, W11, W12, W15).
7. **18 nowych funkcji** (sekcja 4). Najwięcej dadzą:
   - kontrola domu przy wyjściu i na noc,
   - jedno zbiorcze podsumowanie spraw zamiast wielu powiadomień,
   - „cofnij” i słowne potwierdzenia,
   - planer ogrzewania, który zna bezwładność pętli,
   - ciepła łazienka na prysznic.
8. **Spójność.** 25 rozbieżności, m.in.:
   - kolejność reguł „sejf” i `known_to`/`hidden_from`,
   - tablet przy gościach,
   - informacja o nasłuchu dla gości (U17) dopiero w etapie 5,
   - testy pomysłów na prezenty (F22) oparte na rozmowach telefonicznych.

   Większość można poprawić bez Twoich decyzji (sekcja 6).

## 1. Pilne decyzje (P0)

### P1. Rozpoznawanie twarzy na Dahua (RODO, art. 9)
- **Problem:**
  - Kamera obejmuje część wspólną kamienicy, więc wyłączenie „do celów czysto osobistych lub domowych” nie działa. DESIGN.md przyznaje to w l. 232.
  - Żeby rozpoznać domowników i zarejestrowanych gości, system musi policzyć szablon twarzy każdego, kto podejdzie pod drzwi: kuriera, sąsiada. To dane biometryczne z art. 9. Według wytycznych EDPB 3/2019 (przykład hotelu rozpoznającego gości VIP) taka identyfikacja wymaga wyraźnej zgody wszystkich nagrywanych.
  - DESIGN-domofon.md (l. 82) rozszerza rozpoznawanie na każdego, kto podejdzie pod drzwi po wywołaniu z domofonu.
- **Propozycja:**
  - Na Dahua tylko wykrywanie osoby i nagranie zdarzenia (maska prywatności, 72 h), bez szablonów twarzy.
  - Tożsamość przy wejściu brać z Nuki (czyj odcisk palca lub kod), z telefonów domowników i z kamery tabletu już w mieszkaniu.
  - Tabliczka informacyjna (art. 13, pełna klauzula pod kodem QR) i zgoda wspólnoty.
  - Rejestr czynności przetwarzania (monitoring ciągły nie jest „sporadyczny”) i sposób obsługi żądań dostępu do nagrań i ich usunięcia.
  - Przy wątpliwościach — konsultacja z prawnikiem.
- **Decyzja:** czy rezygnujemy z rozpoznawania twarzy na Dahua. Zmieni to opis w pkt 2.2 (l. 369) i DESIGN-domofon.md.

### P2. Mikrofony w kamerach
- **Problem:**
  - Reolink Duo 2V ma mikrofon i domyślnie nagrywa dźwięk razem z obrazem; Tapo i wiele modeli Dahua też. Rejestrator może więc trzymać 7 dni dźwięku z salonu i 72 h z korytarza, czyli rozmów sąsiadów.
  - DESIGN.md nigdzie nie mówi o dźwięku z kamer (l. 58, 232).
- **Propozycja:**
  - W pkt 1.9 dopisać zasadę „nagrania i podgląd z kamer bez dźwięku”.
  - Dźwięk wyłączyć w samych kamerach, nie tylko w rejestratorze, i sprawdzić, że strumienie nie mają ścieżki audio.
  - Dodać test do samokontroli (F17).
- **Decyzja:** czy Tapo ma służyć jako niania z dźwiękiem na żywo, bez zapisu.

### P3. Blokady także w HA i PLC, nie tylko w Alfredzie
- **Problem:**
  - Szybka ścieżka (l. 535: „wbudowane rozpoznawanie intencji Home Assistant”) wykonuje akcję w samym HA, z pominięciem SafetyPolicy.
  - Zamek wystawiony do Assist (potrzebny do „zamknij drzwi”) można też odblokować głosem; do sprawdzenia w bieżącej wersji HA.
  - Token HA nie ma zakresów uprawnień, a Modbus TCP nie ma uwierzytelniania.
  - Tablet-kiosk przy drzwiach to zalogowany klient HA w zasięgu dziecka, gościa i fachowca.
  - Limit czasu grzałki (l. 133) i blokada windy projektora (l. 141) działają tylko w Alfredzie. Obchodzi je aplikacja HA, włącznik ścienny, awaria Alfreda albo powrót zasilania (gniazdka Zigbee często same się wtedy włączają).
- **Propozycja:**
  - Z HA brać tylko rozpoznanie zdania (biblioteka `hassil` i zdania HA w orkiestratorze), a wykonanie zawsze przez SafetyPolicy.
  - Nuki, alarmu i domofonu nie wystawiać do Assist ani MCP. „Zamknij drzwi” jako skrypt zawierający tylko `lock.lock`.
  - Strażnik w HA: `unlock`, `open`, rozbrojenie albo otwarcie klatki wywołane przez użytkownika Alfreda lub kiosku → natychmiastowe ponowne zamknięcie i alert krytyczny.
  - Modbus TCP tylko z adresu HA, bez możliwości rozbrojenia przez Modbus.
  - Kiosk jako osobny użytkownik HA, bez uprawnień administratora i bez kafelków zamka, alarmu i domofonu.
  - Limit grzałki w HA albo w samym urządzeniu: wyłączone przywracanie stanu po zaniku zasilania, wyłączenie przy przegrzaniu łazienki. Blokada windy w PLC.
  - W pkt 1.4 rozdzielić działania autonomiczne od wykonywanych na polecenie:
    - autonomicznie tylko światło, powiadomienia i temperatura w dozwolonych zakresach;
    - ruch mechaniczny, źródła ciepła i zamek — tylko na wyraźne polecenie dorosłego, który jest w domu.
- **Decyzja:** czy rozbrajacie alarm z aplikacji HA. Jeśli tak, blokadę rozbrojenia przez Modbus trzeba zrobić inaczej.

### P4. Dziecko bez dorosłego
- **Problem:**
  - Tryb `INTRUSION` włącza się, „gdy w mieszkaniu nie ma nikogo znanego”, a Romek liczy się jako osoba znana. Gdy rodzic zejdzie do piwnicy, a do mieszkania wejdzie obca osoba, tryb zmieni się tylko na `STRANGERS`, bez alertu.
  - Błąd śledzenia śpiącego Romka może skończyć się propozycją pełnego uzbrojenia alarmu (l. 497).
  - Tracker widzi, że dziecko bez dorosłego wychodzi na balkon albo na klatkę, ale nic z tym nie robi.
- **Propozycja:**
  - Przy alertach i uzbrajaniu liczyć tylko znanych dorosłych.
  - Stan „dziecko bez dorosłego”: alert do obojga rodziców, bez automatyki „nikogo nie ma” i bez propozycji pełnego uzbrojenia.
  - Alert w etapie 1, gdy dziecko (`is_child`, także dzieci gości) bez dorosłego w pobliżu:
    - otwiera drzwi balkonowe,
    - stoi przy otwartych drzwiach wejściowych,
    - jest przy grzejącej płycie.

    Wtedy wibracja na zegarkach i krótki komunikat tam, gdzie jest najbliższy dorosły. Alfred nigdy nie mówi wtedy do dziecka.
- **Decyzja:** kto dostaje alerty i jakie mają być progi.

### P5. Dym w nocy i reakcja na alarm
- **Problem:**
  - Jedyny czujnik dymu wisi w salonie obok klimatyzatora, ok. 3,2 m od płyty, więc przy smażeniu możliwe są fałszywe alarmy.
  - Drzwi Romka są w nocy zamknięte, a sypialnia jest za szkłem.
  - F1 nic nie mówi o klimatyzacji (rozprowadza dym), zamku ani windzie.
- **Propozycja:**
  - Czujniki dymu zgodne z EN 14604, najlepiej połączone ze sobą (np. Aqara, orientacyjnie 150–250 zł za sztukę), w pokoju Romka i w sypialni lub biurze. Dopisać je do otwartej kwestii nr 4.
  - F1 przy dymie: wyłączyć klimatyzację, zatrzymać windę projektora, nie zamykać Nuki, w nocy zapalić wszystkie światła.
- **Decyzja:** zakup czujników.

### P6. Tryb prywatny dla każdego dorosłego
- **Problem:**
  - Pkt 1.1 (l. 33) i U17 (l. 104) obiecują tryb prywatny na prośbę gościa. Jednocześnie bramka tożsamości odrzuca każde „Alfred…” wypowiedziane przez gościa (l. 23 i 529), więc gość sam go nie włączy.
  - Transkrypcja trwa też wtedy, gdy w pobliżu nie ma dorosłego domownika: dziadkowie lub niania z Romkiem, fachowiec sam w mieszkaniu. Nikt nie może wtedy wywołać Alfreda, więc taki zapis nie ma celu.
- **Propozycja:**
  - Polecenia, które tylko ograniczają nasłuch („Alfred, tryb prywatny”, „Alfred, nie słuchaj”), przyjmować od każdego dorosłego głosu, bez weryfikacji. Odwołać je może osoba, która je wydała, albo wyjście gości.
  - Fizyczny przycisk Zigbee na stole (ok. 30–70 zł), przycisk wyciszenia w Jabrze i ikona na Ulanzi.
  - Bez transkrypcji L1 i L2 w strefach bez dorosłego domownika (cały tryb `CARETAKER`) i bez transkrypcji wypowiedzi osób obcych.
- **Decyzja:** zgoda na ten wyjątek.

### P7. Gemini i inne usługi w chmurze
- **Problem:**
  - DESIGN.md nie mówi, czy plan Gemini API jest płatny. W bezpłatnym planie Google może wykorzystywać przesyłane treści do ulepszania usług.
  - Także w płatnym planie zapytania są przechowywane przez pewien czas do wykrywania nadużyć. Przy wbudowanym wyszukiwaniu Google zapisuje cały prompt, razem z kontekstem domu. Okresy przechowywania trzeba sprawdzić w aktualnych warunkach. ElevenLabs bez planu Enterprise zapisuje historię tekstów.
  - Zadania w tle w Gemini — porządkowanie pamięci, raporty (l. 196), redakcja podpowiedzi Wingmana (l. 115) — wysyłają dane z sejfów bez zapytania właściciela. To narusza D1 (l. 70).
- **Propozycja:**
  - Tylko płatny plan API.
  - W pkt 1.2 opisać, jak długo dane zostają w chmurze (Gemini, ElevenLabs).
  - Wyszukiwanie jako osobne wywołanie, bez kontekstu domu, z zapytaniem zbudowanym lokalnie i sprawdzonym przez `egress_guard`.
  - Zadania w tle wysyłane do chmury dostają tylko dane `HOUSEHOLD`, a sejfy porządkuje model lokalny.
  - Odpowiedzi z sejfu mówione lokalnym głosem Piper już w MVP (F14); historia ElevenLabs kasowana przez API.
- **Decyzja:** płatny plan; czy wiadomość, którą Alfred sam wysyła właścicielowi, liczy się jako jego zapytanie.

### P8. Testy pomysłów na prezenty a rozmowy telefoniczne
- **Problem:** scenariusze 21, 23 i 24 w DESIGN-wydatki.md (rozdz. 14, l. 296–299) zakładają wyciąganie pomysłów z rozmów telefonicznych. DESIGN.md tego zabrania (l. 227: „żaden fragment wideorozmowy ani rozmowy telefonicznej w L1, L2 i L3”). Agent budujący system według testów zbudowałby transkrypcję telefonów. To mój błąd z v2.18.
- **Propozycja:**
  - Przepisać scenariusze na rozmowę z osobą obecną w mieszkaniu.
  - Dodać test negatywny: rozmowa telefoniczna → nic w L1, L2, L3 ani w `gift_ideas`.
- **Decyzja:** nie, chyba że telefon ma być wyjątkiem.

## 2. Wykonalność i architektura (P1)

### W1. Model w tle nie nadąży z L2
Na gnieździe 2 jeden model MoE ok. 30B/A3B (6–12 tokenów/s, l. 583) ma robić naraz:
- L2 dla każdej strefy rozmowy co 15–30 s,
- Wingmana,
- klasyfikację faktów, streszczenia i briefingi,
- `context:snapshot`,
- paragony.

Przepisanie 400 tokenów L2 trwa 33–67 s. Do tego dochodzi wczytanie promptu: szac. 4–20 s.

Propozycja:
- L2 jako krótkie przyrosty (≤ 60–80 tokenów) co 60–90 s mowy albo przy zmianie tematu, scalane co ok. 5 min. Natychmiastowe odświeżenie z najwyższym priorytetem po słowie „Alfred”.
- `context:snapshot` składany zwykłym kodem, bez modelu.
- Kolejka priorytetów przed `llama-server`: odświeżenie po wywołaniu > Wingman > L2 > streszczenia > paragony. Zadania niższe są przerywane; 2–4 równoległe sloty i pamięć promptu.
- Opcja: polecenia też przez Parakeet na CPU, a GPU (dziś bezczynne > 99% czasu) dla modelu 3–4B do klasyfikacji i przyrostów L2.

**Decyzja:** częstotliwość L2 i przydział GPU.

### W2. Budżet opóźnień rozpisany na etapy
Pkt 1.9 podaje tylko cele końcowe. Szacunek dzisiejszej ścieżki:
- whisper liczy domyślnie pełne okno 30 s: 0,8–1,5 s na RX 5500 XT;
- dżingiel po lokalnym poleceniu przychodzi po ok. 1,6–2,4 s (cel 1,0 s);
- pierwsze słowo z Gemini po ok. 2,5–3,4 s (cel 2,0 s).

Proponowany budżet, mierzony dla każdej wypowiedzi:

| Etap | Budżet |
| :--- | :--- |
| wykrycie końca wypowiedzi | ≤ 0,35 s |
| rozpoznanie polecenia | ≤ 0,3 s |
| klasyfikacja | ≤ 0,1 s |
| kontekst i filtr wyjściowy | ≤ 0,05 s |
| pierwszy token Gemini | ≤ 0,8 s |
| synteza mowy | ≤ 0,35 s |
| odtwarzanie | ≤ 0,1 s |

Jak to osiągnąć:
- whisper z oknem przyciętym do długości nagrania (`audio_ctx`) albo Parakeet na CPU (szac. 0,1–0,3 s);
- rozpoznawanie mowy od słowa „Alfred”, weryfikacja mówcy równolegle;
- osobne cele dla tur z narzędziami i dla mediatora; drugi komunikat postępu po ok. 3 s.

### W3. Plan wdrożenia: pomiary, szkielet, mniejsze MVP
- **Problem:**
  - MVP to moduły 1–10 (l. 909): tracker z kalibracją Reolinka, 7 czujników mmWave, 6 węzłów audio, bramka tożsamości, router i TTS. Dla jednej osoby to miesiące, zanim Alfred pierwszy raz odpowie.
  - Kalendarze (moduł 12, etap 4) są potrzebne już w MVP (`context:snapshot`, fact-check, sygnał „zajęty” w module 7).
  - Minimum dla gości z U17 (ikona, informacja, tryb prywatny) jest dopiero w etapach 3 i 5, a nasłuch rusza w etapie 2.
- **Propozycja:**
  - **Etap 0a (1–2 tygodnie pomiarów):**
    - `llama-bench` na gnieździe 2;
    - czas i jakość rozpoznawania mowy (WER) na 50 prawdziwych poleceniach;
    - pierwszy token Gemini i pierwszy dźwięk ElevenLabs z Newtona;
    - opóźnienie i jitter VPN;
    - liczba klatek na sekundę YOLO na CPU;
    - test resetu GPU (W7).
  - **Szkielet:** jeden węzeł (Jabra przy stole) → „Alfred” → rozpoznanie polecenia → Gemini → głos. Kanał publiczny na stałe jak w `GUESTS`, sprawy prywatne tylko na Signal, F1 w HA.
  - Dopiero potem tracker (najpierw kamera), pilotaż mmWave i kolejne węzły.
  - Ikona, informacja na E1001 i tryb prywatny jako warunek włączenia nasłuchu (moduł 6). Konektory kalendarza w module 7 lub 9.
  - MVP z 6 trybami: `AWAY`, `SOLO_*`, `FAMILY`, `GUESTS` (na razie zamiast `RELATIVES` i `CARETAKER`), `STRANGERS`, `INTRUSION`.
  - Wingman w MVP tylko z prostych reguł; L2 tylko dla salonu.
  - Router Gemini z 2 poziomami (szybki i mocny), model zastępczy przy błędzie albo przekroczeniu czasu, miesięczny limit kwoty.
  - Każdy moduł z 3–5 mierzalnymi kryteriami odbioru, np. moduł 6: najwyżej 1 fałszywe wybudzenie na dobę w 72 h nagrań, WER poleceń ≤ 10%.
- **Decyzja:** zakres MVP.

### W4. Potwierdzenia i powtórzenia wywołań narzędzi
- **Problem:**
  - Parametr `confirmed` (l. 805) ustawia sam model, więc potwierdzenia nikt nie egzekwuje.
  - Gemini potrafi wysłać to samo wywołanie dwa razy. Przejście na model zastępczy w środku tury powtarza już wykonane narzędzia. Skutek: podwójne `log_expense`, `save_memory` czy `update_shopping_list`.
- **Propozycja:**
  - Narzędzia zmieniające stan zwracają `pending_action_id`. Orkiestrator wykonuje akcję dopiero po potwierdzeniu przez tę samą zweryfikowaną osobę w ciągu 60 s.
  - Klucz idempotencji z tury, narzędzia i argumentów (Redis, 10 min) oraz ograniczenia UNIQUE w bazie.
  - Wspólny format błędów; kody błędów nie mogą zdradzać istnienia wpisów w sejfie.
  - Limity: HA ≤ 2 s, najwyżej 4 kroki i 8 s na turę. Wersja zestawu narzędzi zapisywana w dziennikach.

### W5. Ekrany e-ink pokazują tylko treści bezpieczne przy obcych
- **Problem:**
  - E1001 i E1002 pobierają obraz z Larapapera co pewien czas, zwykle nie częściej niż co minutę, a samo odświeżenie trwa sekundy. Treści nie da się więc wycofać w ≤ 1 s (l. 79).
  - Kurier w drzwiach zobaczy treść z trybu `FAMILY`, a E1002 bywa w kadrze wideorozmowy.
  - Po awarii Newtona ostatni obraz zostaje na stałe.
- **Propozycja:**
  - Na e-papierze tylko treści bezpieczne w `GUESTS` i `STRANGERS`: godzina, pogoda, MPK, śmieci, neutralny stan domu.
  - Treści zależne od trybu tylko na Ulanzi i tablecie.
  - Bez sygnału życia od Alfreda HA przełącza ekrany na neutralne.
  - Tryb jako klucz z numerem wersji: po ponownym połączeniu odbiorca odczytuje aktualny stan, zamiast liczyć na zdarzenia pub/sub.

### W6. Monitoring niezależny od Newtona
- **Problem:**
  - F17 to sama lista rzeczy do pilnowania, bez metryk i progów.
  - Alarm idzie przez to, co ma być pilnowane (Signal, powiadomienia z VM). Gdy Newton padnie, nikt się o tym nie dowie.
- **Propozycja:**
  - Prometheus albo VictoriaMetrics z Grafaną i Alertmanagerem na Newtonie.
  - Metryki:
    - p50/p95 etapów ścieżki krytycznej,
    - fałszywe wybudzenia,
    - odsetek niepewnych tożsamości,
    - opóźnienie L2,
    - kolejki,
    - straty strumieni audio.
  - „Czujnik martwego człowieka”: HA na QNAP-ie co 30 s sprawdza sygnał życia Newtona i alarmuje Przemka powiadomieniem z aplikacji HA; Newton tak samo pilnuje QNAP-a.
  - Panel „Zdrowie Alfreda” w HA (zielony / żółty / czerwony), dla Marty prosta ikona stanu.
  - Raport stanu od etapu 0, nie od 5.
  - Za zgodą mówiącego polecenie „Alfred, zgłoś błąd” zapisuje lokalnie na 7 dni dźwięk, transkrypcję i przebieg ostatniej tury.

### W7. Start Newtona po restarcie
- **Problem:**
  - Odblokowanie dysków przez Tang zależy od samego QNAP-a, bez UPS.
  - Nie wiadomo, gdzie po stronie Politechniki kończy się VPN.
  - Karta RX 5500 XT przekazana do VM ma znany problem z resetem: restart VM potrafi zawiesić kartę do restartu całego serwera.
  - Nie opisano zasad dla zdalnego zarządzania płytą Supermicro (IPMI/BMC), którego konsola i nośniki wirtualne pozwalają podmienić system.
- **Propozycja:**
  - Host Proxmox bez danych osobowych. Pule VM odblokowywane po starcie przez `clevis` z dwoma serwerami Tang (QNAP oraz Wyse albo Brix; wystarczy jeden). Najlepiej Clevis wymagający jednocześnie TPM2 i Tang.
  - Router w mieszkaniu przyjmuje tunel tylko z adresów Politechniki.
  - BMC w odizolowanej sieci zarządzania albo wyłączony.
  - Moduł `vendor-reset` i test „10 restartów VM” w etapie 0a. Spisana kolejność startu.
  - Alert przy każdym restarcie i odblokowaniu Newtona.
- **Decyzja:** czy płyta ma IPMI; gdzie kończy się VPN; co szyfrujemy.

### W8–W18. Pozostałe usprawnienia techniczne

| Nr | Temat | Problem | Propozycja |
| :--- | :--- | :--- | :--- |
| W8 | Satelity ESPHome | Komponent `voice_assistant` obsługuje jednego odbiorcę przez API. HA i Alfred rywalizowałyby o strumień, więc „zapas przez Assist” (l. 628) nie jest gotowym zapasem. Wi-Fi w kamienicy gubi pakiety, a ramki nie mają znaczników czasu do arbitrażu. | Jeden właściciel dźwięku: własny firmware wysyła surowy dźwięk z numerami ramek i czasem do `audio_gateway`. Bufor wyrównujący opóźnienia, metryki węzła i automatyczny restart. Kabel, gdzie się da. **Decyzja:** wariant. |
| W9 | Percepcja | Tę samą rozmowę w salonie słyszą 4 węzły. Bez arbitrażu także dla L1 transkrypcja to ok. 4× więcej pracy i zdublowane wpisy. Brak obsługi mowy nakładającej się. Dekodowanie obrazu z Reolinka i YOLO na CPU to szac. 8–13 rdzeni. | Jedna transkrypcja na wypowiedź. Fragmenty z nakładającą się mową oznaczane „mówca niepewny”. Detekcja na strumieniu pomocniczym; dekodowanie wideo sprzętowe na RX 5500 XT. Tabela budżetu klatek i rdzeni. |
| W10 | NUMA | Przypięcie do gniazda 2 wewnątrz VM nie działa, jeśli Proxmox nie odwzoruje NUMA 1:1. Generowanie w llama.cpp może wtedy stracić szac. 30–50%. | VM z `numa: 1` i przypięciem rdzeni. Lepiej dwie VM: czasu rzeczywistego (gniazdo 1, z GPU) i LLM (gniazdo 2). Restart modelu nie dotyka wtedy ścieżki krytycznej. |
| W11 | UPS i QNAP | QNAP skupia HA z MCP, rejestrator, Jellyfina, Tang i kopie. Zanik prądu grozi uszkodzeniem bazy HA i macierzy oraz blokuje start Newtona. | UPS ok. 1000 VA (szac. 400–700 zł) dla QNAP-a, routera, switcha, Brixa i Wyse; QNAP jako serwer NUT. Jellyfin bez transkodowania. Kopie HA poza QNAP-em. **Decyzja:** zakup. |
| W12 | Kopie zapasowe | Kopia raz na dobę: do 24 h utraty danych. Bez testów odtwarzania. Kopie nie obejmują stanu `signal-cli` (klucze numeru Alfreda), sesji mostków, konfiguracji HA i ESPHome ani modelu słowa „Alfred”. Nie wiadomo, gdzie leży klucz kopii. | Ciągła archiwizacja WAL (pgBackRest albo WAL-G): utrata ≤ 5 min, przywrócenie ≤ 4 h. Co miesiąc automatyczne odtworzenie na tymczasowej VM. Klucz kopii offline (menedżer haseł i papier), znany obojgu dorosłym. **Decyzja:** RPO/RTO. |
| W13 | Retencja i „L1 tylko w RAM” | Nic nie egzekwuje terminów. L1 trafia na dysk przez swap, zrzuty pamięci, migawki VM z RAM i gadatliwe logi. Usunięte wiersze zostają w WAL i w kopiach przez 30 dni, a git w `brain/` trzyma usuniętą treść na zawsze — „bez śladów” (l. 103) jest dziś nieprawdą. | Proces retencji sterowany tabelą zasad; miesięczne partycje. VM bez swapu (albo z szyfrowanym), bez zrzutów pamięci i migawek z RAM. Dane osób (zwłaszcza zdrowie Romka) w bazie, nie w `brain/`. Uczciwy opis: „w bazie od razu, w kopiach najpóźniej po 30 dniach”. |
| W14 | Kolejka zadań | Nie określono kolejki ani jej priorytetów. Cron na Galileo uruchamiający zadania na Newtonie wiąże oba hosty: gdy któryś nie działa, zadania przepadają. | Jedna trwała kolejka w PostgreSQL na Newtonie: priorytety, zastępowanie przestarzałych zadań L2, ponowienia, kolejka nieudanych. Harmonogram na Newtonie. Galileo tylko zapisuje do tabeli wejściowej. |
| W15 | Wdrożenia i wersje | Przypięte są tylko wersje Gemini. Brak wersji modeli lokalnych, migracji bazy, procedury aktualizacji HA i Proxmoksa oraz wycofywania. Przy jednym administratorze nieplanowana aktualizacja to najbardziej prawdopodobna przyczyna awarii. | Ansible i kontenery z przypiętymi wersjami. Sumy kontrolne modeli w repozytorium. Jedno polecenie do wdrożenia i jedno do wycofania. Migracje testowane na odtworzonej kopii. Miesięczne okno aktualizacji. Wersja promptu i narzędzi w dziennikach. |
| W16 | Testy i ewaluacja | Brak zbiorów testowych dla rozpoznawania mowy, słowa „Alfred”, weryfikacji mówcy i trybów. Rzetelny pomiar „≤ 1 fałszywe wybudzenie na dobę” wymaga ≥ 7 dób nagrań. Brak testowego HA, więc narzędzia byłyby testowane na prawdziwej windzie projektora. | Zbiór poleceń i rozmów domowników (za zgodą, poza gitem). Fałszywe wybudzenia mierzone na ≥ 100 h radia, TV i podcastów odtwarzanych przez Denona w pustym pokoju. Ok. 150 wzorcowych dialogów sprawdzanych automatycznie przy każdej zmianie promptu. Testowe HA w Dockerze z tymi samymi encjami; tryb „na sucho” dla `ha_mcp_call`. **Decyzja:** zgody na nagrania testowe. |
| W17 | Schemat bazy | Jedna kolumna `VECTOR(n)` nie zmieści głosu (192 wymiary) i twarzy (512). Bez wersji modelu wektory po aktualizacji modelu przestaną pasować. `messages_archive` bez UNIQUE na identyfikatorze wiadomości z platformy, więc mostki po ponownym połączeniu tworzą duplikaty. Brak wymiaru wyklucza indeks wektorowy. | Osobne tabele dla każdej modalności z `model_id`. Stały wzorzec z rejestracji; dostosowanie profilu z limitem odchylenia. Ograniczenia UNIQUE i zapis przez upsert. **Decyzja:** czy przechowywać próbki biometryczne do ponownego wyliczenia profili. |
| W18 | Koszty | Brak modelu kosztów. Szac.: Gemini 10–20 USD/mies., ElevenLabs ok. 22 USD/mies., prąd Newtona 24/7 2,2–3,5 MWh rocznie (2,5–4 tys. zł, jeśli płacicie za prąd w serwerowni). Jawna pamięć podręczna Gemini przy tak małym ruchu kosztuje więcej, niż oszczędza. | Stały początek promptu (persona, zasady, stałe zestawy narzędzi) dla darmowej pamięci podręcznej. Limity tokenów rozumowania. Nagrane lokalnie powtarzalne zwroty. Oszczędzanie energii CPU. Ewentualnie kontenery Galileo na Newtonie (−60–90 W). **Decyzja:** kto płaci za prąd. |

## 3. Prywatność i bezpieczeństwo (P1–P2)

| Nr | Temat | Problem | Propozycja |
| :--- | :--- | :--- | :--- |
| Z1 | Galileo jako strefa niezaufana | „Tylko odczyt” to cecha kodu, nie poświadczeń: sesje WhatsApp, Messengera i Signala pozwalają pisać w imieniu Przemka. Na Galileo działa najbardziej ryzykowny kod (nieoficjalne mostki, poczta od obcych), a jego dyski nie są szyfrowane. | Szyfrowanie dysków (Clevis/Tang). Osobny kontener i osobne sekrety dla każdego konektora. Newton sam pobiera dane; Galileo nie ma kluczy SSH do Newtona ani dostępu do jego bazy. Alert na każde nowe urządzenie połączone z kontem. |
| Z2 | Polecenia przez Signal | Domownika rozpoznaje się po numerze, więc każde urządzenie połączone z kontem Przemka (także archiwizujące na Galileo) może wydać polecenie „jako Przemek”. Brak zasad na zmianę klucza i wygaśnięcie numeru Alfreda. | Polecenia tylko z głównych telefonów domowników. Po zmianie klucza polecenia zablokowane do weryfikacji osobiście. PIN blokady rejestracji. Numer Alfreda stale aktywny. Wiadomości od innych nadawców odrzucane bez przetwarzania modelem. |
| Z3 | Port Dahua na korytarzu | Kabel kamery kończy się w części wspólnej: laptop podpięty w jej miejsce trafia do sieci kamer, a stamtąd do QNAP-a (HA z tokenem Nuki, kopie). | Port przełącznika z przypięciem MAC albo 802.1X. Sieć kamer bez prawa inicjowania połączeń. Zdarzenie „Dahua offline” jako alert bezpieczeństwa. Aktualne oprogramowanie, P2P i UPnP wyłączone. |
| Z4 | Pochodzenie i zakres treści | Znacznik „niezaufane” ginie, gdy treść przejdzie do L2, L3, wydatków czy notatek kalendarza; potem wraca do kontekstu jako zaufana (prompt injection). Historia dialogu nie jest filtrowana według kanału, więc tura z Signala może wrócić w odpowiedzi na głos. | Etykieta pochodzenia i zakresu przy każdym fragmencie kontekstu, dziedziczona jako najniższa ze źródeł. Historia dialogu osobno dla każdego kanału. W powiadomieniach tylko lokalne adresy. Zgoda „na głos” nie znosi `hidden_from` obecnych osób. |
| Z5 | Filtr wyjściowy | Filtr porównuje z L1 (5 min), a L2 i streszczenia żyją 24 h. Polska odmiana i parafraza psują dopasowanie 8 słów. | Zakaz cytatów sprawdzany już przy tworzeniu L2, na formach podstawowych słów (np. Morfeusz), z progiem ok. 5–6 słów. Przez 24 h w RAM solone skróty n-gramów (bez tekstu). Zestaw testów z parafrazami. |
| Z6 | Sejfy bez szyfrowania — zabezpieczenia zastępcze | Dziennik dostępów rejestruje tylko odczyty przez narzędzia Alfreda; zapytanie przez `psql` nie zostawia śladu. Jeden brakujący warunek w zapytaniu ujawnia cudzy sejf. Uprawnienie `calendar.readonly` daje dostęp do wszystkich kalendarzy Marty. | Row-Level Security w PostgreSQL (zakres, `known_to`, `hidden_from`), rola aplikacji bez możliwości ich ominięcia. `pgaudit` na tabelach sejfów dla pozostałych ról; zestawienie z łańcuchem skrótów na Signal Marty. Węższy zakres OAuth (do sprawdzenia). |
| Z7 | L2, obecność, spory | W `FAMILY` każdy domownik ma dostęp do L2 także z rozmów, w których nie uczestniczył. Nie określono, jak długo trzymana jest historia obecności. Cichy fact-check tylko dla jednego z małżonków w ich sporze łamie symetrię z U6. | L1 i L2 tylko dla uczestników rozmowy. Obecność jako stan bieżący i agregaty, retencja ≤ 72 h. Fact-check w sporze domowników do obojga albo do nikogo. **Decyzja:** tak. |
| Z8 | Profile gości | Stały profil twarzy i głosu gościa powstaje na słowo domownika, bez wiedzy tej osoby. `forget` usuwa tylko biometrię, a fakty L3, `known_to` i pomysły na prezenty zostają. | Stały profil tylko po poinformowaniu osoby i zapisaniu jej zgody (za dziecko — rodzic); domyślnie profil na czas wizyty. Kolumna `subject_ids` w L3; `forget` usuwa kaskadowo. **Decyzja:** tak. |
| Z9 | Faktury i kody QR | Ukryta warstwa tekstu w PDF może dać QR na konto oszusta, choć dokument wygląda poprawnie. Porównanie z historią nie działa dla nowego dostawcy. | Numer konta i kwota z dwóch źródeł (tekst PDF i OCR wyrenderowanej strony); przy różnicy bez QR. Nowy odbiorca albo zmiana konta: QR dopiero po weryfikacji innym kanałem. Dla firm sprawdzenie pary NIP–konto w wykazie podatników VAT (API MF). |
| Z10 | Sekrety i repozytorium | Brak spisu sekretów, rotacji, 2FA dla paneli (Proxmox, HA, QNAP) i procedury po kradzieży QNAP-a albo telefonu. Repozytorium z adresem (l. 5), planem kamer i opisem luki w alarmie ma kopię na GitHubie. | Spis sekretów z procedurą unieważnienia. Panele tylko przez VPN z 2FA. Szyfrowany wolumen nagrań na QNAP-ie, bez myQNAPcloud. Nagrania testowe poza gitem. **Decyzja:** czy usunąć z repozytorium nazwę ulicy. |

## 4. Nowe funkcje

Ochrona dziecka jest w P4. Ceny są orientacyjne. Żadna funkcja nie wymaga GPU.

| Nr | Funkcja | Co daje | Koszt | Etap |
| :--- | :--- | :--- | :--- | :--- |
| N1 | **Kontrola domu: „wychodzę”, „ostatni wychodzi”, „dobranoc”** | Po wyjściu ostatniej osoby Alfred gasi światła i multimedia, wyłącza grzałkę i klimatyzację, a pętle F–H przełącza na profil „nikogo nie ma”. Problemy pokazuje jedna karta na zegarku: *„Drzwi balkonowe otwarte · płyta pobiera 1,8 kW · [Uzbrój]”*. Zastępuje to osobną propozycję uzbrojenia. *„Alfred, wychodzę”* → jedno zdanie przy drzwiach. *„Dobranoc”* → zamknięcie Nuki, propozycja uzbrojenia częściowego, światło nocne. | 0 zł; opcjonalnie kontaktrony na okna (4 × 60–80 zł) | 1 (reguły HA), 5 (karta, E1001) |
| N2 | **Jedno zbiorcze podsumowanie i limit powiadomień** | Niepilne pytania trafiają do jednego numerowanego podsumowania na Signalu o wybranej porze (odpowiedź *„1 tak, 3 nie”*): *„zapisać ustalenie?”*, potwierdzenia paragonów, sugestie zakupów, zadania z grup, raport samokontroli. *„Alfred, mniej powiadomień”*; kategorie 3 razy zignorowane same przechodzą na rzadsze. Sprawy pilne omijają limit. | mały | 4 |
| N3 | **Niepewna tożsamość: odpowiedź na kanał prywatny zamiast odmowy** | Dziś przy samym głosie Alfred ma tylko `ha_mcp_call` (l. 795), więc pytanie o kalendarz kończy się odmową. Propozycja: pytania wykonywać, ale odpowiedź wysyłać tylko na zegarek lub Signal osoby o rozpoznanym głosie. Akcje zmieniające stan potwierdzane dotknięciem na zegarku. Polecenia *„Alfred, to ja”* (ponowna identyfikacja) i *„kim jestem?”*. | mały | 3 |
| N4 | **„Cofnij”, poprawki i słowne potwierdzenia** | *„Alfred, cofnij”* przywraca stan sprzed ostatniej akcji tej osoby, do ok. 5 min wstecz (światła, sceny, klimatyzacja, lista zakupów). Nigdy nie cofa uzbrojenia ani wysłanych wiadomości. *„Nie, w sypialni”* poprawia ostatnie polecenie. Gdy urządzenia nie widać z miejsca mówiącego albo rozpoznanie jest niepewne, zamiast dżingla krótkie *„Zgaszone w sypialni”*. Cztery rozróżnialne dźwięki: zrobione / błąd / na zegarek / nie zrozumiałem. | mały | 3 |
| N5 | **Planer ogrzewania, który zna bezwładność pętli** | Lokalny model cieplny dla każdej pętli, uczony z czujników Aqara i stanu zaworów. Pętle A–E (jastrych) grzeją z wyprzedzeniem kilku godzin i są obniżane najwyżej o ok. 1 °C. Pętle F–H (2 cm) można realnie obniżać i włączać 30–60 min przed potrzebą, np. biuro tylko w dni pracy. Uwzględnia prognozę pogody i gości z kalendarza. *„Jutro wstaję o 5:30”* → *„Sypialnia i łazienka będą ciepłe na 5:30”*. Opcjonalnie szybkie dogrzanie salonu klimatyzatorem w tańszej strefie G13 (szac. 0,16–0,25 zł za kWh ciepła wobec ok. 0,31–0,34 z gazu; nigdy w zimowym szczycie). Plan liczy Alfred, wykonuje HA — ogrzewanie działa też bez Newtona. | 0 zł | dane od 0–1, sterowanie 5 |
| N6 | **Łazienka ciepła na prysznic, suszenie po nim** | *„Za 20 minut kąpiel Romka”*, *„idę pod prysznic”* → grzałka włącza się 20–30 min wcześniej, a w sezonie grzewczym tylko wtedy, gdy brakuje ponad 1 °C. Po prysznicu, przy wilgotności powyżej 75% i gdy ktoś jest w domu, grzałka do 60 min suszy ręczniki i ściany; E1001 przypomina *„uchyl drzwi łazienki”*. Bez historii pojedynczych pryszniców. | 0 zł (istniejące gniazdko Aqara) | 3, 5 |
| N7 | **Tryb nocny: światło na drogę i czuwanie przy Romku** | W nocy wstanie z łóżka zapala kinkiet Hue na 1–3% i światło do łazienki; oczka fi60 o 3:00 rażą. Gdy Romek w nocy wstaje (M3), rodzic wyznaczony na tę noc dostaje cichą wibrację i zapala się światło na drodze. W nocy Alfred mówi szeptem albo na zegarek, a w dzień dopasowuje głośność do hałasu. Kot niczego nie zapala. | opcjonalnie lampki nocne 50–150 zł za punkt | 3 (rozszerzenie F4), 5 |
| N8 | **Wprowadzenie domowników i odkrywanie funkcji** | 15-minutowa sesja na tablecie: twarz, próbki głosu, zgody opisane prostym językiem, Signal i zegarek, 5 poleceń do wypróbowania. Przez 2 tygodnie Alfred raz tłumaczy nietypowe zachowania (*„odpowiedziałem na zegarek, bo jest gość”*). *„Co umiesz?”* podaje 3 rzeczy pasujące do pokoju i pory. Raz w tygodniu jedna propozycja automatyzacji z nawyków. | mały | 0–1, 3, 5 |
| N9 | **Płyta włączona bez nadzoru** | Płyta grzeje, a w aneksie od 10 min nikogo nie ma → krótki komunikat dla osoby, która gotowała. Po 20 min albo gdy nikogo nie ma w domu → powiadomienie do obojga z przyciskiem [Pokaż płytę]. *„Czy wyłączyłam płytę?”* na Signalu. Przy alarmie dymu kontekst: *„przy płycie jest Marta”*. | 0 zł (pomiar 3 faz i kamera) albo licznik Modbus na obwodzie płyty, 150–450 zł z montażem | 1, 5 (razem z F2) |
| N10 | **Sceny dla stref oczek i „światło tutaj”** | 24 oczka w salonie podzielone na strefy: przedpokój i korytarz, aneks, jadalnia, RTV. Sceny „kino”, „kolacja”, „gotowanie”, „goście”; *„zapamiętaj to jako kolacja”*. *„Alfred, światło tutaj”* / *„zgaś tu”* według pozycji mówiącego. Po filmie winda projektora nie jest odmawiana, tylko odkładana: *„podjedzie za ok. 3 min”*. | 0 zł | 3, 5 |
| N11 | **Stan Alfreda i „dlaczego milczałeś?”** | Widżet HA na telefonie i zegarku: *„Cicho: rozmowa przy biurku”*, *„Tryb prywatny do 22:00”*. *„Alfred, dlaczego milczałeś?”* daje powód na kanale prywatnym. *„Alfred, nie mam rozmowy”* odwołuje błędne wykrycie rozmowy zdalnej, np. gdy ktoś mówił do kota. | mały | 3, 5 |
| N12 | **Aktualność danych** | Każde narzędzie zwraca datę odczytu; Alfred wspomina o niej, gdy to ważne: *„19,5 °C — ale czujnik milczy od 3 h”*. Nieaktualny czujnik wypada z automatyki. Fakty L3 mają termin ważności według kategorii (rozmiary ubranek Romka 4–6 mies., stany przejściowe 7 dni); przeterminowane nie zasilają Wingmana. | mały | 3, 4 |
| N13 | **Rytuały wieczorne i poranne** | *„Jeszcze 10 minut bajki”* → Ulanzi pokazuje Romkowi księżyc z paskiem odliczania; na zero pauza TV i scena „piżamka”. Rano: ciepłe pomieszczenia na godzinę pobudki (N5, N6), na Ulanzi i E1001 *„wyjście do przedszkola za 10 min”*, budzik wibracyjny, gdy druga osoba jeszcze śpi. Dziecko dostaje sygnał wizualny zamiast słyszeć *„Alfred mówi nie”*. | mały | 3, 5 |
| N14 | **Powietrze w łazience i biurze bez okien** | Godziny z wilgotnością powyżej 70% po prysznicach i ryzyko pleśni (raz w tygodniu, w N2). Biuro po wideorozmowie, nigdy w trakcie: *„CO₂ 1700 ppm — przewietrz przez sypialnię”*. Przy smogu *„przewietrz przez drzwi”* zamiast *„otwórz okno”*. | 2–3 czujniki CO₂ (NDIR), 150–300 zł za sztukę | 5 |
| N15 | **Pralka i zmywarka w tańszej strefie G13** | *„Kiedy włączyć zmywarkę?”* → *„Tańsza strefa od 21:00 — ustaw opóźniony start na 2 h”*. Alfred tylko podpowiada, nie steruje sprzętem AGD. Koniec cyklu ogłasza osobie, która włączyła urządzenie (nie w nocy i nie podczas rozmów). Wirowanie pralki za ścianą pokoju Romka poza pierwszą godziną jego snu. | 2 gniazdka z pomiarem, 50–120 zł za sztukę | 4–5 |
| N16 | **Kot** | *„Alfred, kot nakarmiony”* (albo przycisk przy misce) → *„Czy kot jadł?”* → *„Tak, o 7:10, karmił Przemek”*. Kot zostawiony na balkonie po zamknięciu drzwi albo w schowku, gdy rusza pralka → ostrzeżenie. W `AWAY` minimalna temperatura dla kota. | przycisk 30–70 zł | 5 |
| N17 | **Goście: przygotowanie wizyty i karta gościa** | Z wpisu w kalendarzu Alfred 3–4 h wcześniej lekko przykręca pętle C–E (ludzie grzeją, a jastrych reaguje z opóźnieniem), a przed przyjściem gości włącza scenę „goście”. E1001 pokazuje kod QR do sieci dla gości i krótką informację o nasłuchu. *„To Tomek”* domyślnie zakłada profil tylko na czas wizyty (Z8). | sieć dla gości w routerze | 4–5 |
| N18 | **Wyjazd i powrót** | *„Wyjeżdżamy do niedzieli 18:00”* → pętle F–H na 16–17 °C, A–E na ok. 18 °C, ciepła woda 50 °C (z przegrzewaniem przeciw Legionelli), grzanie przed powrotem z wyprzedzeniem z modelu N5. Opcjonalnie symulacja obecności. Opiekun kota z oczekiwanym oknem wizyt. Po powrocie jedno podsumowanie. | mały | 5 |

## 5. Uwagi do istniejących funkcji (wygoda)

1. **„Wysłałem Ci na zegarek” zdradza, że temat jest drażliwy** (l. 75, 546). Przy Marcie to zdanie sygnalizuje, że w sejfie Przemka jest coś na ten temat — wbrew zasadzie „bez śladów” z DESIGN-wydatki (rozdz. 4.1). Zamiast tego neutralny dźwięk i wibracja. Na zegarek warto też kierować zwykłe długie odpowiedzi (listy, linki), żeby samo przekierowanie niczego nie zdradzało.
2. **Wingman może wibrować do 20 razy na godzinę** (l. 121: „1 powiadomienie na 3 minuty”). Propozycja: limit na wizytę (np. 3 na godzinę, 6 na wieczór), próg pewności, a reszta w podsumowaniu po wyjściu gości.
3. **Ulanzi pokazuje imiona na kanale publicznym** (l. 251, 636: „Przemek: rozmowa”), także przy obcych, choć w `STRANGERS` obowiązuje zasada „bez imion” (l. 88). Lepiej neutralnie, np. ikona albo „Rozmowa w biurze — ciszej”; imię tylko w `FAMILY`.
4. **Gość nie włączy trybu prywatnego** — zob. P6.
5. **Sam dżingiel ukrywa pomyłki rozpoznania mowy** (l. 47) — zob. N4.

## 6. Spójność dokumentu

Te poprawki nie wymagają decyzji, chyba że zaznaczono inaczej.

| Nr | Gdzie | Co poprawić |
| :--- | :--- | :--- |
| S1 | 1.2 pkt 6 (l. 100–102), tabela trybów (l. 87), 4.3 (l. 801) | Jedna reguła pierwszeństwa. `hidden_from` obowiązuje na każdym kanale, także na zegarku i Signalu. Fakt z sejfu z listą `known_to` można powiedzieć publicznie tylko wtedy, gdy wszyscy obecni są na liście; dziś przykład z U13 przeczy zasadzie „sejfy zablokowane w `GUESTS`”. |
| S2 | 1.2 pkt 7 (l. 104) i sekcja 5 | Minimum z U17 (ikona, E1001, tryb prywatny) jako warunek włączenia nasłuchu w module 6, a nie w etapach 3 i 5 (W3). |
| S3 | 1.2 pkt 3 (l. 74), słownik (l. 941), 4.3 | Tablet jest kanałem prywatnym z ograniczeniem z U15 (przy gościach tylko `HOUSEHOLD`). W 4.3 rozdzielić „zegarek i Signal” od „tabletu”. |
| S4 | F1 (l. 277), 3.3.C, dane.js | „Komunikat we wszystkich pomieszczeniach” jest niemożliwy: w łazience i pokoju Romka nie ma głośników Alfreda. Dopisać, czym alarm tam dociera (syrena czujnika, lampy). |
| S5 | 1.10 (l. 245, 254) | W czasie wideorozmowy Wyse nie wysyła dźwięku, więc Newton nie wykryje jej końca. Wyse wysyła tylko flagi wykrywania mowy, a po „Alfred” sam fragment polecenia. Koniec rozmowy także po wyjściu osoby z biura. |
| S6 | sekcja 5 (l. 909 i 889) | Konektory kalendarza wcześniej niż w etapie 4 (W3). |
| S7 | 3.1 (l. 426–427), 3.3.E, 4.2 (l. 776) | Schemat 3.1 pomija konektory Lidl Plus i poczty. Źródła briefingu (pogoda, MPK, śmieci) nie są na liście dozwolonych adresów. `egress_log.destination` nie ma Google Calendar. |
| S8 | 1.2 (l. 85) i 4.1 (l. 740) | Tryb `FAMILY` oznacza samych domowników, a kategoria `family` — Rodzinę. Kategorię przemianować na `relative`. |
| S9 | 1.13 (l. 309), sekcja 6 pkt 8, DESIGN-wydatki | Pomysły na prezenty z rozmów pod nieobecność kupującego opisane jako włączone, choć zgoda Marty jest otwarta. Zapisać: „domyślnie wyłączone do zgody Marty”. |
| S10 | F18 (l. 287) i moduł 13; DESIGN-wydatki rozdz. 7 | Ostrzeżenia o kosztach raz w etapie 4, raz w etapie 5. Sugestie zakupów zakładają historię z Lidl Plus, a jej import jest w etapie 5. |
| S11 | 3.2 krok 4 (l. 535), 1.8 | W aktywnym dialogu ścieżka lokalna też potwierdza słowem z bufora („Zrobione”), nie tylko dżinglem (1.1, l. 48). |
| S12 | 1.9 (l. 231–232), 3.3.G, sekcja 6 | Do otwartych kwestii: RODO dla Dahua (P1), retencja archiwum i paragonów, miejsce kopii i serwera Tang, zgoda Marty na nasłuch i biometrię (U1) jako warunek modułów 2 i 6. |
| S13 | sekcja 6 pkt 7 (l. 925) | Usunąć nieaktualne „(poczta — nr 15)”. |
| S14 | 1.11 (l. 264) i 4.3 (l. 804) | Zajętość służbowa: „jak `HOUSEHOLD`” w 1.11 wobec „tylko Przemek, `SOLO_*` i `FAMILY`” w 4.3. Ujednolicić po decyzji z sekcji 6 pkt 7. |
| S15 | 1.2 (l. 86), 4.3 (l. 801) | W `RELATIVES` i `CARETAKER` dopuścić fakty, których `known_to` obejmuje wszystkich obecnych; dziś bardziej zaufany tryb jest bardziej restrykcyjny niż `GUESTS`. |
| S16 | 1.5 (l. 149), F13 | „Polecenia spoza domu według zasad `AWAY`” nic nie mówi, bo `AWAY` opisuje kanały publiczne. Potrzebna lista poleceń dozwolonych zdalnie (np. grzałka: „tylko gdy ktoś jest w domu”). |
| S17 | 1.12 (l. 273) | U3, U4 i U11 nie występują w tekście, choć zdanie twierdzi, że wszystkie uwagi są wpisane. |
| S18 | 1.3 (l. 115), 1.8 (l. 216), F6 vs 1.7 (l. 195) | Redakcja Wingmana i briefingu: tabela 1.7 ustawia Gemini jako domyślne, a tekst — model lokalny z Gemini opcjonalnie. Wybrać jeden wariant (P7 przemawia za lokalnym). |
| S19 | 1.1, 1.6 (l. 168), 3.2 | „mmWave w każdym pomieszczeniu” — poza schowkiem i balkonem (bilans osób i kontaktron). |
| S20 | słownik / 3.3.C | Tabela mapowań: M1–M7 → pomieszczenia, A1–A6 → identyfikatory węzłów (`tablet_entrance`…), strefy (`pokoj_dziecka`) → identyfikatory pomieszczeń planu (`dziecko`). |
| S21 | 2.2 (l. 377) i 3.3.C (l. 629) | „HA Assist Satellite” na tablecie nie wysyła dźwięku w sposób ciągły do `audio_gateway`. W 3.3.C zostawić Assist najwyżej jako zapas. **Decyzja:** wpis w sekcji 2. |
| S22 | docs/czujniki-mmwave.md, plan-mieszkania-analiza.md | „Zalecany” znaczy raz 5, raz 7 czujników. Nieaktualne klasy S3/S4. Wiersz biura przeczy DESIGN (zestaw głośnomówiący). |
| S23 | DESIGN-domofon.md | Etapy 0–2 domofonu mylą się z etapami 0–6 planu. Przemianować na „Faza D0–D2”. |
| S24 | różne (l. 76, 488/743, 138/823, 104/525) | Ujednolicić nazwy: `apartment:mode`, `unknown` w `identity_status`, nazwy usług HA dla blokady Nuki, jedna nazwa trybu awaryjnego, „wskaźnik nasłuchu” vs „sygnał wywołania”. |
| S25 | 1.13 (l. 300–317), 4.2, sekcja 8 | Wydatki opisane w trzech miejscach, co już dało rozbieżności (S9, S10). Skrócić 1.13 do zasad z odsyłaczem. Historię zmian 2.8–2.18 przenieść do `docs/historia-zmian.md` (dziś jest dłuższa niż sekcje 5–7 razem). |

## 7. Pominięte celowo

- **Tryb podstawowy bez Newtona** (Assist z lokalnym rozpoznawaniem mowy na QNAP-ie) — brak internetu i VPN wyłączyłeś z zakresu. Do wzięcia, jeśli zmienisz zdanie.
- **Szyfrowanie sejfów** — decyzja: nie teraz. Zamiast niego Row-Level Security i `pgaudit` (Z6).
- **Zakup GPU** — odłożony. Najwięcej dałby kolejno: czasowi rozpoznawania poleceń, lokalnemu modelowi 7–8B (klasyfikacja, przyrosty L2, zapas bez Gemini) i percepcji. Już dziś warto przenieść dekodowanie obrazu z kamer na sprzętowy dekoder RX 5500 XT.

## 8. Pytania

1. Dahua bez rozpoznawania twarzy — tylko wykrycie osoby i nagranie zdarzenia (P1)?
2. Wyłączamy dźwięk we wszystkich kamerach? Czy Tapo ma działać jako niania z dźwiękiem na żywo (P2)?
3. Czujniki dymu w pokoju Romka i w sypialni lub biurze oraz alerty „dziecko bez dorosłego” — kto je dostaje (P4, P5)?
4. Tryb prywatny włączany przez każdego dorosłego, plus przycisk na stole (P6)?
5. Gemini — płatny plan API (P7)?
6. MVP: zaczynamy od 1–2 tygodni pomiarów i szkieletu z jednym węzłem (W3)?
7. UPS dla szafy w schowku (W11)?
8. Które nowe funkcje (N1–N18) wpisać i do których etapów?
9. Czy usunąć nazwę ulicy z repozytorium (Z10)?
10. Fakty do uzupełnienia:
    - które kanały Kincony T16M sterują którymi oczkami i czy oczka są ściemniane;
    - moc grzałki i czy w łazience jest wentylator wyciągowy;
    - dostęp do gniazdek pralki i zmywarki;
    - po której stronie świata są okna;
    - czy płyta Newtona ma IPMI i gdzie po stronie Politechniki kończy się VPN;
    - kto płaci za prąd w serwerowni.
