# DESIGN DOCUMENT: HPS (Home Positioning System) — śledzenie osób i rozpoznawanie tożsamości (niezależnie od Alfreda)

**Wersja:** 0.8 (propozycja; obszary w salonie: wejście, salon, RTV, kuchnia; wariant z Dell Wyse do decyzji; na Newtonie w tej samej maszynie co Alfred — własne kontenery Docker Compose, rdzenie 2–6, baza i sieć bez internetu, na razie bez szyfrowania; Newton bez karty graficznej)  
**Data:** 2026-12-21  
**Powiązania:** [DESIGN.md](DESIGN.md) — pkt 1.2 (tryby mieszkania), 1.6 (kategorie osób, śledzenie i identyfikacja), 1.9, 3.2 krok 1, 3.3.A, 3.3.L, 4.1, 4.2, sekcja 5 (etap 1, moduły 4–6); [docs/czujniki-mmwave.md](docs/czujniki-mmwave.md); [docs/modele.md](docs/modele.md); [docs/optymalizacja.md](docs/optymalizacja.md) (rozdz. 5.5)

---

## 1. Cel i zakres

HPS (*Home Positioning System*) na bieżąco wie, kto i gdzie jest w mieszkaniu. Śledzi każdą osobę (a także kota i robota), przypisuje jej tożsamość i pilnuje, żeby tożsamość szła za śladem (*sticky identity*). Działa samodzielnie — także wtedy, gdy Alfred jest wyłączony, restartowany albo aktualizowany. Alfred, Home Assistant i podgląd na planie mieszkania są jego odbiorcami.

| Należy do HPS-u | Zostaje w Alfredzie |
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
- **niezawodność:** awaria, restart albo aktualizacja usług Alfreda nie wyłącza śledzenia, alertów ani obecności w Home Assistant (od 20.12 HPS działa w tej samej maszynie co Alfred, więc zatrzymuje go tylko restart całej maszyny);
- **bezpieczeństwo:** biometria jest w jednym miejscu, za wąskim interfejsem — Alfred nie przechowuje wektorów twarzy ani głosu;
- **wydajność:** HPS ma własne, przypięte rdzenie, więc analiza obrazu i ścieżka krytyczna Alfreda nie zabierają sobie mocy;
- **rozwój:** etap 1 to samodzielny system, który można zbudować, zmierzyć i używać, zanim powstanie Alfred.

## 2. Wejścia

- **Czujniki mmWave** (M1–M7, [docs/czujniki-mmwave.md](docs/czujniki-mmwave.md)): ślady $(x, y)$ prosto z czujników (natywne API ESPHome albo MQTT), bez pośrednictwa Home Assistant. Z łazienki tylko „zajęta / wolna”.
- **Kamery** (RTSP, klatki kluczowe; zasady z DESIGN.md pkt 1.6):
  - Reolink Duo 2V (salon): osoby, poza, twarze, wygląd;
  - Tapo (pokój Romka): pojedyncze klatki do identyfikacji;
  - Dahua (korytarz kamienicy): twarze wyłącznie przy naszych drzwiach;
  - kamera tabletu: klatki z aplikacji tabletu, gdy ktoś stoi przed ekranem.
- **Home Assistant** (zdarzenia): Nuki (także to, kto otworzył, jeśli integracja to podaje), kontaktrony, czujki PIR z PLC, stan alarmu, obecność telefonów domowników, przycisk dzwonka, domofon, stan robota Xiaomi, stan TV.
- **Alfred (opcjonalnie):** wektory głosu z wypowiedzi — bez dźwięku — z węzłem, czasem i, jeśli węzeł go podaje, kierunkiem głosu. Gdy Alfred nie działa, HPS działa bez głosu.

## 3. Przetwarzanie

Zasady śledzenia i identyfikacji opisuje DESIGN.md (pkt 1.6 i 3.2, krok 1). W skrócie:
- **Fuzja śladów:** filtr Kalmana i przypisanie detekcji do śladów. Przejścia między pomieszczeniami wykrywają strefy przy drzwiach w czujnikach mmWave; kontaktrony i PIR są sygnałami pomocniczymi.
- **Tożsamość jako prawdopodobieństwo:** dla każdego śladu rozkład tożsamości łączony z twarzy, głosu, sylwetki, wyglądu, Nuki, telefonów i bilansu osób ([docs/modele.md](docs/modele.md), rozdz. 2). Odbiorcy dostają tożsamość, kategorię, pewność i status (`confirmed` / `uncertain`).
- **Ponowna identyfikacja:** co ok. 30 s dla śladu widocznego dla kamery i po zdarzeniach grożących zamianą śladów (minięcie się, zasłonięcie, wejście do pomieszczenia).
- **Bilans osób, kot i robot, łazienka tylko jako strefa, mniej klatek przy wielu osobach** — jak w DESIGN.md.
- **Oszczędna analiza obrazu:** dekodowanie tylko klatek kluczowych, bramka ruchu, bramka jakości twarzy; pełna analiza przez kilka sekund po zdarzeniu ([docs/optymalizacja.md](docs/optymalizacja.md), rozdz. 5.5).
- **Rejestr tożsamości:** nowa osoba jest Obcym, dopóki jej twarz lub głos nie pasują do rejestru albo Przemek lub Marta nie przypiszą jej kategorii (przez Alfreda albo w panelu HPS-u).

## 4. Wyjścia i interfejsy

Każdy odbiorca ma własny klucz i zakres danych.

| Interfejs | Dla kogo | Co zawiera |
| :--- | :--- | :--- |
| **Strumień stanu** (WebSocket albo gRPC — lokalnie w maszynie) | Alfred, podgląd na planie | ślady `TrackedEntity` (DESIGN.md pkt 4.1): rodzaj, tożsamość, kategoria, `is_child`, pewność, strefa, pozycja, czynność, czas ostatniego potwierdzenia |
| **Zdarzenia** | Alfred | wejście do pomieszczenia i wyjście z niego, przyjście do mieszkania i wyjście, potwierdzenie albo utrata tożsamości, minięcie się, kot i robot |
| **Zapytania** | Alfred | kto jest w strefie; kto stoi przed tabletem (z oceną, czy to żywa osoba, i czy ktoś stoi z tyłu); dopasowanie głosu: wektor, węzeł i czas → osoba, pewność, ślad |
| **Rejestr tożsamości** | Alfred (narzędzie `manage_person`), panel HPS-u | rejestracja osoby (twarz, głos, sylwetka), kategoria i `is_child`, „zapomnij” — tylko Przemek i Marta |
| **Klasa obecności** | Alfred, Home Assistant | wartości jak tryby z DESIGN.md pkt 1.2 (`AWAY` … `INTRUSION`) oraz `CHILDREN_PRESENT`; zaostrza się w ≤ 1 s, łagodzi po ok. 2 min spójnych danych |
| **MQTT i Home Assistant** (MQTT Discovery) | automatyzacje, panele | `hps/online` (ostatnia wola MQTT), `hps/health`, klasa obecności, pomieszczenie każdego domownika (rozdz. 4.1), liczba osób w pomieszczeniach, alerty — bez współrzędnych i bez tożsamości gości i obcych |
| **Podgląd na planie** | Przemek i Marta | warstwa „Osoby” w interaktywnym planie: położenie, tożsamość i jej pewność, kot i robot, klasa obecności; w sieci domowej albo przez VPN |

### 4.1. Pomieszczenia domowników w Home Assistant

Decyzja Przemka (18.12): Home Assistant dostaje pomieszczenie, w którym jest każdy domownik, np. do automatyzacji światła.

- **Encje** (MQTT Discovery): `sensor.hps_przemek_pomieszczenie`, `sensor.hps_marta_pomieszczenie`, `sensor.hps_romek_pomieszczenie`.
  - Wartości: obszary otwartej przestrzeni salonu — `wejscie`, `salon`, `rtv`, `kuchnia` (opis niżej) — oraz pomieszczenia `biuro`, `sypialnia`, `pokoj_dziecka`, `lazienka`, `schowek`, `balkon` i stany `poza_domem`, `nieznane`.
  - Atrybuty: pewność tożsamości i czas wejścia do pomieszczenia.
- **Tylko przy pewnej tożsamości.** Gdy tożsamość jest niepewna (np. po minięciu się osób), encja pokazuje `nieznane`, zamiast zgadywać.
- **Bez migotania:** nowe pomieszczenie jest zgłaszane po krótkiej chwili w nim (propozycja 2–5 s), żeby przejście przez przedpokój nie przełączało automatyzacji.
- **Obszary w salonie** (decyzja z 18.12; granice na planie interaktywnym, widok „Obszary HPS”, dane w `docs/plan/warstwy.json`):

  | Obszar | Co obejmuje |
  | :--- | :--- |
  | `wejscie` | przy drzwiach wejściowych: przedpokój z szafą, tablet, wejście do łazienki |
  | `kuchnia` | aneks kuchenny (lodówka, zlew, płyta) i stół jadalny z krzesłami |
  | `rtv` | szafka RTV z telewizorem, narożnik i stolik |
  | `salon` | reszta pomieszczenia: przejście do pokoju Romka, schowka i biura oraz środek salonu |

  Na granicach obszarów jest pas histerezy ok. 0,3–0,5 m, żeby osoba stojąca na granicy nie przełączała automatyzacji.
- **Goście i obcy** — bez tożsamości, tylko liczba osób w pomieszczeniach i obszarach (`sensor.hps_osoby_<pomieszczenie>`).
- **Bez historii:** encje są wyłączone z zapisu w HA (recorder, a więc także z dziennika zdarzeń). HA zna tylko stan bieżący ([docs/modele.md](docs/modele.md), rozdz. 6).
- **Kto widzi:** aplikacja HA Przemka i Marty; nie panele publiczne (tablet w widoku wspólnym ani inne ekrany widoczne dla gości).

## 5. Alerty bez udziału Alfreda

- **`INTRUSION`** (osoba nierozpoznana, gdy w domu nie ma nikogo znanego albo gdy alarm jest uzbrojony) i **człowiek w sypialni przy uzbrojonym alarmie** (luka bez czujki PIR, czujnik M1): HPS publikuje zdarzenie, a automatyzacja w Home Assistant wysyła powiadomienia krytyczne na telefony i zegarki Przemka i Marty. Działa także bez Alfreda; gdy Alfred działa, dodaje komunikat zgodny z trybem.
- **Po restarcie HPS-u** ślady w pomieszczeniach mają status „nieznany”: klasa obecności jest najbardziej restrykcyjna, ale bez `INTRUSION` (DESIGN.md, krok 1 pkt 4).

## 6. Dane i prywatność

- Wszystkie dane HPS-u są `STRICT_LOCAL`. Usługi HPS-u nie mają dostępu do internetu (zapora w maszynie rozróżnia usługi, DESIGN.md pkt 3.3.G), a jego baza ma osobną rolę i katalog, niedostępne dla usług Alfreda.
- **Ślady** są tylko w pamięci (RAM). **Dziennik zdarzeń** jest minimalny: propozycja 24 h, bez pozycji. Alfred przenosi zdarzenia do L1 i L2 według własnych zasad (etap 6).
- **Biometria** jest tylko w bazie HPS-u (osobna baza i hasła, rozdz. 7). Retencja jak w DESIGN.md pkt 1.9: wektor wyglądu w obrębie dnia lub wizyty, obcy 24 h, zarejestrowani goście 12 miesięcy. Przy każdym wektorze zapisana jest wersja modelu (W17 z przeglądu).
- **Dostęp:** zapytania o drugiego dorosłego dotyczą tylko stanu bieżącego, nie historii ([docs/modele.md](docs/modele.md), rozdz. 6). W Home Assistant historia encji z obecnością w pomieszczeniach jest wyłączona z zapisu (recorder).
- **Kopie zapasowe** bazy HPS-u: szyfrowane, krzyżowo na QNAP-ie, jak bazy Alfreda (DESIGN.md pkt 3.3.G).

## 7. Schemat danych

- `identities`: `(person_id PK, identity_key UNIQUE, display_name, category ['resident'|'family'|'guest'|'stranger'], is_child BOOLEAN, created_by, created_at, last_seen_at, delete_after)` — `delete_after`: Obcy 24 h od ostatniego widzenia, zarejestrowani goście 12 miesięcy. Ten sam `person_id` jest kluczem profilu osoby w Alfredzie (DESIGN.md pkt 4.2); usunięcie osoby w HPS-ie usuwa też jej profil w Alfredzie.
- `biometric_profiles`: `(profile_id PK, person_id FK, modality ['face'|'voice'|'body'|'appearance'], model_id, embedding VECTOR, valid_until, source, updated_at)` — osobny indeks dla każdej modalności (wektory mają różne wymiary); `appearance` ważny w obrębie dnia lub wizyty; profil głosu Romka odnawiany co ok. 3 miesiące.
- **Konfiguracja** (wersjonowana): strefy, czujniki, kamery i ich kalibracja, miejsca kota, stacja robota — w tych samych współrzędnych co plan mieszkania ([docs/plan](docs/plan/)).

## 8. Wdrożenie

- Na Newtonie w tej samej maszynie wirtualnej co Alfred (VM 107, decyzja z 20.12), jako osobne usługi: własne rdzenie (2–6 gniazda 1 i ich drugie wątki — 10 vCPU maszyny; obciążenie do zmierzenia), osobne kontenery Docker Compose (`cpuset` z vCPU 0–9, ochrona pamięci przez `mem_reservation`, `oom_score_adj`), własny PostgreSQL (rejestr i biometria) i Redis (stan bieżący) w osobnym katalogu, montowanym tylko w kontenerach HPS-u, własna sieć Dockera bez internetu (reguły w łańcuchu `DOCKER-USER`); na razie bez szyfrowania dysku (DESIGN.md pkt 3.3.G). Restart całej maszyny zatrzymuje też HPS. Konfiguracja: [docs/newton-przygotowanie.md](docs/newton-przygotowanie.md), rozdz. 3.
- Bez GPU (Newton nie ma dziś karty graficznej): obraz dekodowany na CPU (klatki kluczowe), a modele HPS-u są małe i działają na CPU. Gdy pojawi się karta, pierwszeństwo mają model językowy i rozpoznawanie mowy (DESIGN.md pkt 3.3.A).
- Startuje sama, bez Alfreda. Ma własną samokontrolę, status w MQTT, wersje modeli i konfiguracji oraz osobne aktualizacje.
- **Kod w jednym repozytorium z Alfredem** (decyzja z 18.12): osobny katalog (np. `hps/`), wspólna konfiguracja mieszkania — strefy, czujniki i plan z `docs/plan` jako jedno źródło współrzędnych dla HPS-u i planu interaktywnego — wspólne testy i narzędzia. Wdrażany osobno — własne usługi i aktualizacje.

### 8.1. Czy HPS może działać na Dell Wyse J4105? (do decyzji)

Wyse J4105 stoi w biurze (węzeł audio biura, e-papier). Uruchomienie na nim HPS-u daje dużą zaletę: obecność w Home Assistant, alerty i podgląd na planie działałyby w mieszkaniu także przy awarii VPN albo Newtona.

**Ograniczenia sprzętu:**
- Celeron J4105 ma 4 rdzenie bez AVX. Grafika UHD 600 nie jest obsługiwana przez OpenVINO na GPU (Intel nie wspiera układów Gemini Lake), więc modele obrazu liczą się tylko na CPU: wykrycie osób na klatce to szac. 0,1–0,4 s, zależnie od modelu.
- Sprzętowe dekodowanie wideo (Quick Sync) działa. Zamiast dekodować strumień, można też pobierać zdjęcia na żądanie (Reolink i Dahua mają takie polecenie).
- W biurze nie ma UPS-u, a HPS wysyła alerty.
- Biometria na urządzeniu w mieszkaniu wymaga szyfrowania dysku (z TPM) — urządzenie można ukraść.

| Wariant | Co gdzie | Zalety | Wady |
| :--- | :--- | :--- | :--- |
| **A.** Cały HPS na Newtonie (dziś) | maszyna Alfreda (VM 107), osobne usługi | najwięcej mocy, biometria w serwerowni | przy awarii VPN albo Newtona w domu nie ma obecności ani alertów z HPS-u |
| **B.** Rdzeń w domu, rozpoznawanie na Newtonie (**polecany**) | Wyse: śledzenie z mmWave, tożsamość przypisana do śladów, klasa obecności, pomieszczenia w HA, alerty, podgląd. Newton: analiza obrazu, wektory twarzy, sylwetki i wyglądu, dopasowanie głosu dla Alfreda, biometria | obecność, pomieszczenia i alerty działają bez serwerowni; biometria zostaje w serwerowni; Wyse jest mało obciążony | dwie części do utrzymania; bez Newtona nowe osoby są Obcymi, dopóki nie potwierdzi ich Nuki albo telefon |
| **C.** Cały HPS na Wyse'ie z akceleratorem | Wyse z akceleratorem Coral (USB albo M.2 w gnieździe karty Wi-Fi, ok. 150–450 zł) do wykrywania osób; twarze na CPU | wszystko w domu, Newton wolny | biometria w domu, mniej mocy przy wielu osobach, zakup akceleratora |

**Warunki dla B i C:** 8 GB RAM i dysk SSD w Wyse'ie; mały zasilacz awaryjny dla Wyse'a w biurze (albo przeniesienie do schowka — wtedy węzeł audio biura potrzebuje innego hosta, bo Jabra jest podłączona do Wyse'a); pomiar obciążenia w etapie 1. Alfred na Newtonie korzysta z HPS-u przez VPN — to kilka–kilkanaście milisekund więcej. Kod jest ten sam (kontenery), więc HPS można później przenieść między Wyse'em a Newtonem.

## 9. Awarie

| Co nie działa | Co się dzieje |
| :--- | :--- |
| Alfred | HPS działa dalej: obecność w HA, alerty i podgląd na planie bez zmian; brakuje tylko dopasowania głosu |
| HPS | Alfred przyjmuje najbardziej restrykcyjny tryb (nie wie, kto słucha) i nie przyjmuje poleceń głosowych z węzłów (nie zweryfikuje mówcy). Działają „naciśnij i mów” (tożsamość z telefonu, jak na Signalu) i Signal. HA widzi `hps/online = offline`; alarm działa normalnie w PLC |
| kamera albo czujnik | niższa pewność tożsamości, więcej śladów „niepewnych”, więc bardziej restrykcyjna klasa obecności |
| VPN między mieszkaniem a serwerownią | HPS nie dostaje danych z mieszkania, a HA widzi `hps/online = offline` (W6 z przeglądu) |
| restart maszyny na Newtonie (np. aktualizacja jądra) | HPS i Alfred stoją razem przez ok. 1–2 min (szac.); HA widzi `hps/online = offline`, alarm działa normalnie w PLC — restarty planować |

## 10. Testy i odbiór

- Symulator śledzonych osób (także kota i robota) i nagrane sekwencje z czujników i kamer.
- Kryteria z DESIGN.md (etap 1): zamiana tożsamości po minięciu się wykryta i poprawiona w ≤ 10 s; bilans osób zgodny przez tydzień; kot i robot nie zmieniają klasy obecności; alert `INTRUSION` w scenariuszach testowych.
- Testy prywatności: Dahua nie rozpoznaje osób, które tylko przechodzą korytarzem; Home Assistant nie dostaje współrzędnych ani tożsamości gości i obcych, a encje pomieszczeń domowników nie trafiają do historii.

## 11. Etapy i decyzje

**Etap 1 projektu** (DESIGN.md, moduły 4–6) buduje HPS w całości: czujniki mmWave, kamery, tożsamość, klasa obecności, alerty przez HA, MQTT i podgląd na planie. Od etapu 2 Alfred jest jego odbiorcą (strumień stanu, dopasowanie głosu, rejestr tożsamości).

**Decyzje Przemka (18.12):**
1. Nazwa: **HPS** (*Home Positioning System*).
2. Kod w jednym repozytorium z Alfredem, w osobnym katalogu (rozdz. 8).
3. Home Assistant dostaje pomieszczenie, w którym jest domownik (rozdz. 4.1).
