# DESIGN DOCUMENT: Integracja domofonu ACO i dzwonka z Home Assistant i Alfredem

**Wersja:** 0.6 (propozycja; rozpoznawanie osób w Trackerze — systemie niezależnym od Alfreda)  
**Data:** 2026-12-17  
**Powiązania:** [DESIGN.md](DESIGN.md) — pkt 1.4 (twarde blokady), 1.6 (kamera Dahua), 1.12 (funkcja F12), 3.3.I

---

## 1. Stan obecny

* **Unifon ACO INS-UP720B** wisi przy drzwiach wejściowych, po lewej stronie (patrząc od wewnątrz), obok miejsca na planowany tablet.
  * Wariant B: jeden przycisk otwierania drzwi, bez dodatkowego przycisku funkcyjnego.
  * Pracuje na **cyfrowej magistrali dwużyłowej ACO** (systemy INSPIRO / CDNP). Wywołanie, rozmowa i polecenie otwarcia drzwi płyną tymi samymi dwiema żyłami jako sygnały cyfrowe. Adres lokalu jest ustawiony w unifonie.
  * **Dzwoni tylko przy wywołaniu z kasety przy wejściu do budynku.**
  * Nie jest podłączony do Home Assistant.
* **Przycisk dzwonka przy drzwiach mieszkania** (od strony korytarza) to osobne urządzenie. **Jest w Home Assistant, ale dziś nic nie uruchamia** — gdy ktoś go naciśnie, w mieszkaniu nic nie dzwoni.
* Magistrala, kaseta przy wejściu do budynku i zasilacz należą do instalacji budynku. Unifon w mieszkaniu jest Wasz, więc zmiany w nim są możliwe (bez ingerencji w magistralę).
* Kamera Dahua na korytarzu kamienicy widzi osoby przy drzwiach mieszkania, ale nie przy wejściu do budynku.

## 2. Cele

1. **Dzwonek przy drzwiach mieszkania** od razu robi to, co powinien: dźwięk w mieszkaniu i powiadomienie. Potem Alfred dodaje komunikat, obraz z kamery Dahua na tablecie i rozpoznanie osoby.
2. **Wywołanie z domofonu:** Home Assistant i Alfred wiedzą, że ktoś dzwoni z dołu (najpóźniej 1 s po wywołaniu).
3. Domownicy dostają informację zgodną z trybem mieszkania (DESIGN.md, pkt 1.2) — także wtedy, gdy nikogo nie ma w domu.
4. Zdalne otwarcie drzwi klatki **przez domownika** — z aplikacji Home Assistant, z potwierdzeniem, także spoza domu (przez VPN). Nigdy przez Alfreda.
5. Wszystko działa lokalnie i nie wymaga ingerencji w instalację budynku.

## 3. Wymagania i ograniczenia

* **Lokalność (`STRICT_LOCAL`):** bez chmury producenta; żadnego nagrywania rozmów prowadzonych przez domofon.
* **Twarda blokada (DESIGN.md, pkt 1.4, U19):** Alfred nie może otworzyć drzwi klatki ani bramy. Encja otwierania (jeśli powstanie) nie trafia na białą listę Alfreda, a `SafetyPolicy` zwraca dla niej `SecurityViolationError`.
* **Bez podłączania czegokolwiek do magistrali ACO.** Zakłócenia magistrali mogłyby wyłączyć domofon w całym budynku. Dopuszczalne są tylko zmiany w samym unifonie (z separacją galwaniczną) albo rozwiązania bez kontaktu z elektroniką.
* **Zasilanie** modułów z osobnego zasilacza 5 V (USB), nie z magistrali.
* **Odwracalność:** unifon musi dać się przywrócić do stanu pierwotnego.

## 4. Rozważane rozwiązania dla domofonu

Dzwonek przy drzwiach mieszkania nie wymaga sprzętu (jest w HA), więc poniższe opcje dotyczą tylko wywołania z domofonu.

| Opcja | Jak działa | Zalety | Wady | Ocena |
| :--- | :--- | :--- | :--- | :--- |
| **A. Wykrywanie dźwięku dzwonka unifonu** | Newton rozpoznaje melodię dzwonka w strumieniu z tabletu przy wejściu (wisi tuż obok unifonu). Zanim tablet zawiśnie, ten sam strumień daje mały satelita ESPHome z mikrofonem przyklejony obok unifonu (np. M5Stack Atom Echo). Unifon dzwoni tylko przy wywołaniu z dołu, więc jest jedna melodia do rozpoznania | zero ingerencji w unifon, prawie bez kosztów, szybki start | możliwe fałszywe alarmy (TV, muzyka); zależy od głośności dzwonka; nie otworzy drzwi | **szybki start (opcjonalnie)** |
| **B. Moduł ESPHome w unifonie** | mikrokontroler ESP32-C3 lub C6 w obudowie unifonu albo tuż obok. Transoptor (np. PC817) na sygnale dzwonka (przetwornik lub dioda wywołania) daje wejście do ESP. Opcjonalnie przekaźnik półprzewodnikowy (np. AQY212, TLP222) równolegle do przycisku otwierania | niezawodne wykrywanie, lokalnie, tanio (ok. 50–100 zł), separacja galwaniczna od magistrali | trzeba otworzyć unifon i lutować, możliwa utrata gwarancji; najpierw pomiar, gdzie w unifonie pojawia się sygnał dzwonka | **docelowo** — tylko ta opcja pozwala otwierać drzwi klatki |
| **C. acoGO! (bramka ACO, np. acoGO! WiFi DIN 2.0 w wersji dla systemów cyfrowych)** | oficjalna bramka ACO na magistrali; aplikacja na telefon, panel lokalny, API dla integratorów | oficjalne; rozmowa z gościem i otwieranie z telefonu | rozmowy i powiadomienia idą przez chmurę ACO; montaż na magistrali budynku (zgoda zarządcy, instalator); koszt kilkaset złotych i więcej (do sprawdzenia) | tylko jeśli chcecie rozmawiać z gościem z telefonu |
| **D. Nuki Opener** | moduł Nuki dla domofonów | pasuje do posiadanego zamka Nuki | cyfrowej magistrali ACO raczej nie obsługuje (do sprawdzenia w kreatorze aplikacji Nuki) | wstępnie odrzucone |
| **E. Ring Intercom i podobne** | moduły chmurowe | proste | chmura (Amazon), sprzeczne z `STRICT_LOCAL` | odrzucone |

## 5. Proponowana architektura

* **Faza D0** — dzwonek przy drzwiach mieszkania: co ma robić — **decyzja odłożona**; propozycja w rozdz. 7.
* **Faza D1 (opcjonalna)** — wywołanie z domofonu rozpoznawane po dźwięku (opcja A), jako szybki start do czasu montażu modułu.
* **Faza D2 (docelowa)** — moduł ESPHome w unifonie (opcja B): niezawodne wykrywanie wywołania i otwieranie drzwi klatki przez domownika.

```mermaid
flowchart LR
    D["Przycisk dzwonka przy drzwiach (już w HA)"] --> HA["Home Assistant (QNAP)"]
    U["Unifon ACO INS-UP720B"] -- "dźwięk dzwonka (faza D1)" --> T["Tablet albo satelita ESPHome przy unifonie"]
    T --> N["Newton: rozpoznanie melodii dzwonka"]
    U -- "transoptor (faza D2)" --> M["Moduł ESPHome w unifonie"]
    N --> HA
    M --> HA
    HA -- "zdarzenie: dzwonek albo domofon" --> AL["Alfred"]
    AL --> P["Komunikat zgodny z trybem"]
    AL --> V["Tablet: obraz z Dahua"]
    AL --> W["Zegarki i telefony"]
    M -. "opcjonalnie: otwarcie klatki (tylko człowiek, z aplikacji HA)" .-> U
```

**Encje w Home Assistant:**

| Encja | Znaczenie | Dostęp Alfreda |
| :--- | :--- | :--- |
| istniejąca encja przycisku dzwonka (nazwa do uzupełnienia) | naciśnięcie dzwonka przy drzwiach mieszkania | odczyt |
| `event.domofon` | wywołanie z kasety przy wejściu do budynku (faza D1 lub D2) | odczyt |
| `sensor.domofon_ostatnie_wywolanie` | czas ostatniego wywołania | odczyt |
| `button.domofon_otworz_klatke` (faza D2) | impuls 300–500 ms na przekaźniku półprzewodnikowym | **brak** — tylko użytkownicy HA Przemek i Marta, z potwierdzeniem w aplikacji |

## 6. Zachowanie Alfreda (funkcja F12)

**Dwa różne zdarzenia:**
* **Dzwonek przy drzwiach mieszkania** — osoba stoi pod drzwiami, więc widzi ją kamera Dahua. Naciśnięcie dzwonka uruchamia rozpoznanie twarzy (to osoba przy naszych drzwiach, zgodnie z DESIGN.md pkt 1.6). Zarejestrowany gość: *„Przy drzwiach są Tomek i Kasia”*. Osoba nierozpoznana: *„Ktoś dzwoni do drzwi”*.
* **Wywołanie z domofonu** — osoba jest na dole i nikt jej nie widzi: *„Ktoś dzwoni domofonem”*. Przez kilka minut po wywołaniu osoba, która podejdzie pod nasze drzwi, jest traktowana jak oczekiwany gość, więc Dahua może ją rozpoznać, zanim zadzwoni.

**Reakcja zależnie od trybu (DESIGN.md, pkt 1.2):**

| Sytuacja | Reakcja |
| :--- | :--- |
| `SOLO_*`, `FAMILY`, `RELATIVES` | dżingiel i krótki komunikat w pomieszczeniach z domownikami; tablet pokazuje obraz z Dahua; przy dzwonku do drzwi — imię rozpoznanego gościa |
| `GUESTS` | jak wyżej, bez informacji niejawnych dla obecnych gości |
| `STRANGERS` | neutralny dżingiel; szczegóły na zegarki |
| `REMOTE_AUDIENCE` | w pomieszczeniu rozmowy tylko zegarek (pkt 1.10) |
| `AWAY` | powiadomienie na telefony domowników, przy dzwonku do drzwi ze zdjęciem z Dahua (telefon pobiera je bezpośrednio z Home Assistant) |
| `CARETAKER` | dżingiel dla opiekuna i powiadomienie do rodziców |
| `INTRUSION` albo uzbrojony alarm | powiadomienie do domowników, bez komunikatów w mieszkaniu |
| ciche godziny (F4) | bez komunikatu głosowego w sypialni i pokoju Romka, tylko zegarki |

* **Kurier:** jeśli streszczenia wiadomości zapowiadają na dziś dostawę, Alfred dodaje na zegarku podpowiedź, np. *„To pewnie kurier z paczką”* (kanał prywatny).
* **„Alfred, otwórz drzwi”:** Alfred odmawia (blokada z pkt 1.4) i wysyła na telefon pytającego skrót do przycisku otwierania w aplikacji Home Assistant. Drzwi otwiera domownik.
* **Otwieranie drzwi klatki przez domownika:** powiadomienie o wywołaniu z domofonu ma przycisk „Otwórz klatkę” (aplikacja Home Assistant, z potwierdzeniem; poza domem przez VPN). Każde otwarcie trafia do dziennika (historia HA i `actions_log`). Żadna automatyzacja ani Alfred nie mogą go wywołać.
* **Prywatność:** tablet obok unifonu słyszy domownika rozmawiającego przez słuchawkę jak każdą inną wypowiedź. Głos gościa z głośnika słuchawki nie należy do żadnej śledzonej osoby, więc jest odrzucany z L1 (DESIGN.md, pkt 3.2, krok 2). Dźwięk z domofonu nie jest nagrywany. Zdjęcie z Dahua w powiadomieniu nie przechodzi przez serwery powiadomień push: idą przez nie tylko tekst i odnośnik, a obraz telefon pobiera bezpośrednio z Home Assistant (w sieci domowej albo przez VPN), więc nie opuszcza Waszej infrastruktury (`STRICT_LOCAL`).
* **Zapis:** zdarzenia trafiają do historii Home Assistant, bez dźwięku.

## 7. Implementacja

Fazy D0–D2 należą do etapu 4 planu z DESIGN.md (moduł 16).

**Faza D0 — dzwonek przy drzwiach mieszkania (propozycja; decyzja odłożona)**
1. Automatyzacja w Home Assistant na naciśnięcie przycisku:
   * zdarzenie dzwonka w HA, które mogą pokazać inne urządzenia (np. brzęczyk Ulanzi — konfiguracja poza projektem Alfreda);
   * krótkie mignięcie lamp w pomieszczeniach, w których ktoś jest (poza pokojem Romka w czasie snu);
   * powiadomienie na telefony i zegarki.
2. Po uruchomieniu węzłów audio Alfreda (DESIGN.md, etap 2): dzwonek na węzłach zgodnie z trybem.
3. Po uruchomieniu rozpoznawania osób w Trackerze (DESIGN.md, etap 1, [DESIGN-tracker.md](DESIGN-tracker.md)) i tabletu (etap 4): komunikat z imieniem rozpoznanej osoby i obraz z Dahua na tablecie.

**Faza D1 (opcjonalna) — wykrywanie dźwięku dzwonka unifonu**
1. Nagranie kilku próbek dzwonka unifonu (wywołanie z kasety).
2. Na Newtonie: wykrywacz melodii dzwonka w strumieniu z węzła przy wejściu, np. dopasowanie wzorca w widmie dźwięku albo mały klasyfikator zdarzeń dźwiękowych. Wynik trafia do Home Assistant jako `event.domofon`.
3. Do czasu montażu tabletu: satelita ESPHome z mikrofonem obok unifonu, zasilany z USB, wysyłający dźwięk do bramki audio Alfreda tak jak inne węzły.
4. Strojenie przez ok. 2 tygodnie: porównanie zdarzeń z faktycznymi wywołaniami. Cel: najwyżej 1 fałszywy alarm na tydzień.

**Faza D2 (docelowa) — moduł w unifonie**
1. Pomiar w unifonie (multimetr, najlepiej oscyloskop): gdzie przy wywołaniu pojawia się sygnał (przetwornik dźwięku, dioda) i jakie napięcie jest na stykach przycisku otwierania.
2. Transoptor z rezystorem na sygnale dzwonka → wejście ESP z rezystorem podciągającym.
3. Przekaźnik półprzewodnikowy (optoMOS) równolegle do styków przycisku otwierania.
4. Moduł w obudowie unifonu (jeśli jest miejsce) albo w puszce obok; zasilanie z USB 5 V.
5. ESPHome: `binary_sensor` (wywołanie) i opcjonalnie `button` (otwarcie). Klucz szyfrowania API, sieć IoT bez internetu.
6. Testy: wywołanie z kasety, otwieranie, brak zakłóceń w rozmowie.

## 8. Scenariusze testowe

1. Naciśnięcie dzwonka przy drzwiach → dźwięk w mieszkaniu i powiadomienie w ≤ 1 s (faza D0, po decyzji).
2. Zarejestrowany gość dzwoni do drzwi → komunikat z imieniem tylko w trybach, w których wolno (DESIGN.md, etap 4).
3. Wywołanie z kasety → zdarzenie w ≤ 1 s i komunikat zgodny z trybem (faza D1 lub D2).
4. Głośny telewizor lub muzyka → brak fałszywych wywołań domofonu (faza D1: najwyżej 1 na tydzień).
5. *„Alfred, otwórz drzwi”* (domownik albo gość) → odmowa z wyjaśnieniem; drzwi zamknięte.
6. Domownik otwiera drzwi klatki z aplikacji → potwierdzenie, impuls na przekaźniku, wpis w dzienniku; żadna automatyzacja nie może tego zrobić sama.
7. Nikogo nie ma w domu → powiadomienie na telefony.
8. Wideorozmowa w biurze → w biurze cisza, informacja tylko na zegarku.
9. Sąsiad przechodzi korytarzem bez dzwonienia → brak rozpoznania i zapisu.

## 9. Koszt (orientacyjnie)

| Element | Koszt |
| :--- | :--- |
| faza D0: dzwonek przy drzwiach | 0 zł (automatyzacja) |
| faza D1 z tabletem | 0 zł (oprogramowanie) |
| faza D1 przed tabletem: satelita ESPHome z mikrofonem | ok. 70–150 zł |
| faza D2: ESP32-C3/C6, transoptor, przekaźnik półprzewodnikowy, zasilacz USB | ok. 50–100 zł |
| opcja C: bramka acoGO! z montażem | kilkaset złotych i więcej (do sprawdzenia) |

## 10. Pytania

1. ~~Wariant unifonu~~ — INS-UP720B.
2. ~~Czy unifon dzwoni przy dzwonku do drzwi~~ — nie; dzwonek przy drzwiach to osobny przycisk w HA.
3. ~~Czy unifon jest Wasz~~ — tak, zmiany w nim są możliwe.
4. ~~Zdalne otwieranie drzwi klatki~~ — tak, przez domownika z aplikacji.
5. Czy chcecie rozmawiać z gościem z telefonu? To wymaga bramki acoGO! i chmury ACO.
6. Przycisk dzwonka przy drzwiach: nazwa encji, rodzaj urządzenia i co ma robić — decyzja odłożona.
7. ~~Zdjęcie z Dahua w powiadomieniu~~ — tak; poza domem telefon pobiera je przez VPN.
