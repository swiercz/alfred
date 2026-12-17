# DESIGN DOCUMENT: Tracker — śledzenie osób i rozpoznawanie tożsamości (niezależnie od Alfreda)

**Wersja:** 0.1 (propozycja; „Tracker” to nazwa robocza)  
**Data:** 2026-12-17  
**Powiązania:** [DESIGN.md](DESIGN.md) — pkt 1.2 (tryby mieszkania), 1.6 (kategorie osób, śledzenie i identyfikacja), 1.9, 3.2 krok 1, 3.3.A, 3.3.L, 4.1, 4.2, sekcja 5 (etap 1, moduły 4–6); [docs/czujniki-mmwave.md](docs/czujniki-mmwave.md); [docs/modele.md](docs/modele.md); [docs/optymalizacja.md](docs/optymalizacja.md) (rozdz. 5.5)

---

## 1. Cel i zakres

Tracker na bieżąco wie, kto i gdzie jest w mieszkaniu. Śledzi każdą osobę (a także kota i robota), przypisuje jej tożsamość i pilnuje, żeby tożsamość szła za śladem (*sticky identity*). Działa samodzielnie — także wtedy, gdy Alfred jest wyłączony, restartowany albo aktualizowany. Alfred, Home Assistant i podgląd na planie mieszkania są jego odbiorcami.

| Należy do Trackera | Zostaje w Alfredzie |
| :--- | :--- |
| fuzja śladów z czujników mmWave i kamer, kalibracja kamer | nasłuch, rozpoznawanie mowy i wektor głosu wyliczany z każdej wypowiedzi |
| analiza obrazu z klatek kluczowych: osoby, poza, twarze, wygląd | tryb mieszkania jako zasady dla kanałów publicznych (DESIGN.md pkt 1.2) z nakładkami `REMOTE_AUDIENCE` i trybem prywatnym |
| rozpoznawanie twarzy, sylwetki i wyglądu; dopasowanie głosu na podstawie wektorów od Alfreda | decyzje, odpowiedzi, automatyka, Wingman, pamięć L1–L3 |
| ponowna identyfikacja, bilans osób, kot i robot | profil osoby potrzebny tylko Alfredowi: formy imienia, rodzaj gramatyczny, dostęp głosowy, forma zwracania się, powiadomienia |
| rejestr tożsamości (imię, kategoria, `is_child`, termin usunięcia) i biometria | — |
| klasa obecności (osoby z jakich kategorii są w domu) i `CHILDREN_PRESENT` | — |
| alerty: osoba nierozpoznana pod nieobecność domowników albo przy uzbrojonym alarmie (`INTRUSION`), człowiek w sypialni przy uzbrojonym alarmie | komunikaty głosowe o tych alertach (gdy Alfred działa) |
| podgląd na żywo na planie mieszkania | — |

**Dlaczego osobno:**
- **niezawodność:** awaria, restart albo aktualizacja Alfreda nie wyłącza śledzenia, alertów ani obecności w Home Assistant;
- **bezpieczeństwo:** biometria jest w jednym miejscu, za wąskim interfejsem — Alfred nie przechowuje wektorów twarzy ani głosu;
- **wydajność:** Tracker ma własne, przypięte rdzenie, więc analiza obrazu i ścieżka krytyczna Alfreda nie zabierają sobie mocy;
- **rozwój:** etap 1 to samodzielny system, który można zbudować, zmierzyć i używać, zanim powstanie Alfred.

## 2. Wejścia

- **Czujniki mmWave** (M1–M7, [docs/czujniki-mmwave.md](docs/czujniki-mmwave.md)): ślady $(x, y)$ prosto z czujników (natywne API ESPHome albo MQTT), bez pośrednictwa Home Assistant. Z łazienki tylko „zajęta / wolna”.
- **Kamery** (RTSP, klatki kluczowe; zasady z DESIGN.md pkt 1.6):
  - Reolink Duo 2V (salon): osoby, poza, twarze, wygląd;
  - Tapo (pokój Romka): pojedyncze klatki do identyfikacji;
  - Dahua (korytarz kamienicy): twarze wyłącznie przy naszych drzwiach;
  - kamera tabletu: klatki z aplikacji tabletu, gdy ktoś stoi przed ekranem.
- **Home Assistant** (zdarzenia): Nuki (także to, kto otworzył, jeśli integracja to podaje), kontaktrony, czujki PIR z PLC, stan alarmu, obecność telefonów domowników, przycisk dzwonka, domofon, stan robota Xiaomi, stan TV.
- **Alfred (opcjonalnie):** wektory głosu z wypowiedzi — bez dźwięku — z węzłem, czasem i, jeśli węzeł go podaje, kierunkiem głosu. Gdy Alfred nie działa, Tracker działa bez głosu.

## 3. Przetwarzanie

Zasady śledzenia i identyfikacji opisuje DESIGN.md (pkt 1.6 i 3.2, krok 1). W skrócie:
- **Fuzja śladów:** filtr Kalmana i przypisanie detekcji do śladów. Przejścia między pomieszczeniami wykrywają strefy przy drzwiach w czujnikach mmWave; kontaktrony i PIR są sygnałami pomocniczymi.
- **Tożsamość jako prawdopodobieństwo:** dla każdego śladu rozkład tożsamości łączony z twarzy, głosu, sylwetki, wyglądu, Nuki, telefonów i bilansu osób ([docs/modele.md](docs/modele.md), rozdz. 2). Odbiorcy dostają tożsamość, kategorię, pewność i status (`confirmed` / `uncertain`).
- **Ponowna identyfikacja:** co ok. 30 s dla śladu widocznego dla kamery i po zdarzeniach grożących zamianą śladów (minięcie się, zasłonięcie, wejście do pomieszczenia).
- **Bilans osób, kot i robot, łazienka tylko jako strefa, mniej klatek przy wielu osobach** — jak w DESIGN.md.
- **Oszczędna analiza obrazu:** dekodowanie tylko klatek kluczowych, bramka ruchu, bramka jakości twarzy; pełna analiza przez kilka sekund po zdarzeniu ([docs/optymalizacja.md](docs/optymalizacja.md), rozdz. 5.5).
- **Rejestr tożsamości:** nowa osoba jest Obcym, dopóki jej twarz lub głos nie pasują do rejestru albo Przemek lub Marta nie przypiszą jej kategorii (przez Alfreda albo w panelu Trackera).

## 4. Wyjścia i interfejsy

Każdy odbiorca ma własny klucz i zakres danych.

| Interfejs | Dla kogo | Co zawiera |
| :--- | :--- | :--- |
| **Strumień stanu** (WebSocket albo gRPC w sieci Newtona) | Alfred, podgląd na planie | ślady `TrackedEntity` (DESIGN.md pkt 4.1): rodzaj, tożsamość, kategoria, `is_child`, pewność, strefa, pozycja, czynność, czas ostatniego potwierdzenia |
| **Zdarzenia** | Alfred | wejście do pomieszczenia i wyjście z niego, przyjście do mieszkania i wyjście, potwierdzenie albo utrata tożsamości, minięcie się, kot i robot |
| **Zapytania** | Alfred | kto jest w strefie; kto stoi przed tabletem (z oceną, czy to żywa osoba, i czy ktoś stoi z tyłu); dopasowanie głosu: wektor, węzeł i czas → osoba, pewność, ślad |
| **Rejestr tożsamości** | Alfred (narzędzie `manage_person`), panel Trackera | rejestracja osoby (twarz, głos, sylwetka), kategoria i `is_child`, „zapomnij” — tylko Przemek i Marta |
| **Klasa obecności** | Alfred, Home Assistant | wartości jak tryby z DESIGN.md pkt 1.2 (`AWAY` … `INTRUSION`) oraz `CHILDREN_PRESENT`; zaostrza się w ≤ 1 s, łagodzi po ok. 2 min spójnych danych |
| **MQTT i Home Assistant** (MQTT Discovery) | automatyzacje, panele | `tracker/online` (ostatnia wola MQTT), `tracker/health`, klasa obecności, obecność domowników (w domu / poza domem), liczba osób w pomieszczeniach, alerty — bez współrzędnych i bez tożsamości gości i obcych |
| **Podgląd na planie** | Przemek i Marta | warstwa „Osoby” w interaktywnym planie: położenie, tożsamość i jej pewność, kot i robot, klasa obecności; w sieci domowej albo przez VPN |

## 5. Alerty bez udziału Alfreda

- **`INTRUSION`** (osoba nierozpoznana, gdy w domu nie ma nikogo znanego albo gdy alarm jest uzbrojony) i **człowiek w sypialni przy uzbrojonym alarmie** (luka bez czujki PIR, czujnik M1): Tracker publikuje zdarzenie, a automatyzacja w Home Assistant wysyła powiadomienia krytyczne na telefony i zegarki Przemka i Marty. Działa także bez Alfreda; gdy Alfred działa, dodaje komunikat zgodny z trybem.
- **Po restarcie Trackera** ślady w pomieszczeniach mają status „nieznany”: klasa obecności jest najbardziej restrykcyjna, ale bez `INTRUSION` (DESIGN.md, krok 1 pkt 4).

## 6. Dane i prywatność

- Wszystkie dane Trackera są `STRICT_LOCAL`. Maszyna Trackera nie ma dostępu do internetu.
- **Ślady** są tylko w pamięci (RAM). **Dziennik zdarzeń** jest minimalny: propozycja 24 h, bez pozycji. Alfred przenosi zdarzenia do L1 i L2 według własnych zasad (etap 6).
- **Biometria** jest tylko w bazie Trackera (osobna baza i hasła, rozdz. 7). Retencja jak w DESIGN.md pkt 1.9: wektor wyglądu w obrębie dnia lub wizyty, obcy 24 h, zarejestrowani goście 12 miesięcy. Przy każdym wektorze zapisana jest wersja modelu (W17 z przeglądu).
- **Dostęp:** zapytania o drugiego dorosłego dotyczą tylko stanu bieżącego, nie historii ([docs/modele.md](docs/modele.md), rozdz. 6). W Home Assistant historia encji z obecnością w pomieszczeniach jest wyłączona z zapisu (recorder).
- **Kopie zapasowe** bazy Trackera: szyfrowane, krzyżowo na QNAP-ie, jak bazy Alfreda (DESIGN.md pkt 3.3.G).

## 7. Schemat danych

- `identities`: `(person_id PK, identity_key UNIQUE, display_name, category ['resident'|'family'|'guest'|'stranger'], is_child BOOLEAN, created_by, created_at, last_seen_at, delete_after)` — `delete_after`: Obcy 24 h od ostatniego widzenia, zarejestrowani goście 12 miesięcy. Ten sam `person_id` jest kluczem profilu osoby w Alfredzie (DESIGN.md pkt 4.2); usunięcie osoby w Trackerze usuwa też jej profil w Alfredzie.
- `biometric_profiles`: `(profile_id PK, person_id FK, modality ['face'|'voice'|'body'|'appearance'], model_id, embedding VECTOR, valid_until, source, updated_at)` — osobny indeks dla każdej modalności (wektory mają różne wymiary); `appearance` ważny w obrębie dnia lub wizyty; profil głosu Romka odnawiany co ok. 3 miesiące.
- **Konfiguracja** (wersjonowana): strefy, czujniki, kamery i ich kalibracja, miejsca kota, stacja robota — w tych samych współrzędnych co plan mieszkania ([docs/plan](docs/plan/)).

## 8. Wdrożenie

- Osobna maszyna wirtualna na Newtonie (`VM-Tracker`), przypięta do części rdzeni gniazda 1 (propozycja 6–8 rdzeni, do zmierzenia), z własnym PostgreSQL (rejestr i biometria) i Redisem (stan bieżący).
- Bez GPU: obraz dekodowany na CPU (klatki kluczowe). Nowa karta graficzna, gdy się pojawi, może trafić do tej maszyny (DESIGN.md pkt 3.3.A).
- Startuje sama, bez Alfreda. Ma własną samokontrolę, status w MQTT, wersje modeli i konfiguracji oraz osobne aktualizacje.

## 9. Awarie

| Co nie działa | Co się dzieje |
| :--- | :--- |
| Alfred | Tracker działa dalej: obecność w HA, alerty i podgląd na planie bez zmian; brakuje tylko dopasowania głosu |
| Tracker | Alfred przyjmuje najbardziej restrykcyjny tryb (nie wie, kto słucha) i nie przyjmuje poleceń głosowych z węzłów (nie zweryfikuje mówcy). Działają „naciśnij i mów” (tożsamość z telefonu, jak na Signalu) i Signal. HA widzi `tracker/online = offline`; alarm działa normalnie w PLC |
| kamera albo czujnik | niższa pewność tożsamości, więcej śladów „niepewnych”, więc bardziej restrykcyjna klasa obecności |
| VPN między mieszkaniem a serwerownią | Tracker nie dostaje danych z mieszkania, a HA widzi `tracker/online = offline` (W6 z przeglądu) |

## 10. Testy i odbiór

- Symulator śledzonych osób (także kota i robota) i nagrane sekwencje z czujników i kamer.
- Kryteria z DESIGN.md (etap 1): zamiana tożsamości po minięciu się wykryta i poprawiona w ≤ 10 s; bilans osób zgodny przez tydzień; kot i robot nie zmieniają klasy obecności; alert `INTRUSION` w scenariuszach testowych.
- Testy prywatności: Dahua nie rozpoznaje osób, które tylko przechodzą korytarzem; Home Assistant nie dostaje współrzędnych ani tożsamości gości i obcych.

## 11. Etapy i pytania

**Etap 1 projektu** (DESIGN.md, moduły 4–6) buduje Trackera w całości: czujniki mmWave, kamery, tożsamość, klasa obecności, alerty przez HA, MQTT i podgląd na planie. Od etapu 2 Alfred jest jego odbiorcą (strumień stanu, dopasowanie głosu, rejestr tożsamości).

**Pytania:**
1. „Tracker” to nazwa robocza — zostaje czy wolisz inną?
2. Kod w osobnym repozytorium czy w katalogu repozytorium Alfreda?
3. Czy Home Assistant ma dostawać pomieszczenie, w którym jest domownik (np. do automatyzacji światła), czy tylko „w domu / poza domem” i liczbę osób w pomieszczeniach?
