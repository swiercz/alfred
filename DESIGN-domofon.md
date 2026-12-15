# DESIGN DOCUMENT: Integracja domofonu ACO z Home Assistant i Alfredem

**Wersja:** 0.1 (propozycja)  
**Data:** 2026-12-15  
**Powiązania:** [DESIGN.md](DESIGN.md) — pkt 1.4 (twarde blokady), 1.12 (funkcja F12), 3.3.I

---

## 1. Stan obecny

* Przy drzwiach wejściowych wisi unifon **ACO INS-UP 720**, po lewej stronie drzwi (patrząc od wewnątrz), obok miejsca na planowany tablet.
* Unifon pracuje na **cyfrowej magistrali dwużyłowej ACO** (systemy INSPIRO / CDNP). Wywołanie, rozmowa i polecenie otwarcia drzwi płyną tymi samymi dwiema żyłami jako sygnały cyfrowe. Adres lokalu jest ustawiony w unifonie.
* Warianty modelu:
  * **INS-UP720B** — przycisk otwierania drzwi;
  * **INS-UP720M** — dodatkowo przycisk F2 (np. sterowanie bramą przez moduł na magistrali).
  
  Który wariant wisi w mieszkaniu — do sprawdzenia.
* Unifon **nie jest podłączony do Home Assistant**.
* Magistrala, kaseta przy wejściu do budynku i zasilacz należą do instalacji budynku. Unifon w mieszkaniu zwykle należy do właściciela lokalu — do sprawdzenia.
* Kamera Dahua na korytarzu kamienicy widzi osoby przy drzwiach mieszkania, ale nie przy wejściu do budynku.

## 2. Cele

1. Home Assistant i Alfred wiedzą, że ktoś dzwoni (najpóźniej 1 s po wywołaniu). Jeśli unifon odróżnia wywołanie z kasety przy wejściu do budynku od dzwonka przy drzwiach mieszkania (np. inną melodią), system też je rozróżnia.
2. Domownicy dostają informację zgodną z trybem mieszkania (DESIGN.md, pkt 1.2): komunikat w mieszkaniu, obraz z kamery Dahua na tablecie i powiadomienie na zegarki — także wtedy, gdy nikogo nie ma w domu.
3. Opcjonalnie: zdalne otwarcie drzwi klatki **przez człowieka** — z aplikacji Home Assistant, z potwierdzeniem. Nigdy przez Alfreda.
4. Wszystko działa lokalnie i nie wymaga ingerencji w instalację budynku.

## 3. Wymagania i ograniczenia

* **Lokalność (`STRICT_LOCAL`):** bez chmury producenta; żadnego nagrywania rozmów prowadzonych przez domofon.
* **Twarda blokada (DESIGN.md, pkt 1.4, U19):** Alfred nie może otworzyć drzwi klatki ani bramy. Encja otwierania (jeśli powstanie) nie trafia na białą listę Alfreda, a `SafetyPolicy` zwraca dla niej `SecurityViolationError`.
* **Bez podłączania czegokolwiek do magistrali ACO.** Zakłócenia magistrali mogłyby wyłączyć domofon w całym budynku. Dopuszczalne są tylko zmiany w samym unifonie (z separacją galwaniczną) albo rozwiązania bez kontaktu z elektroniką.
* **Zasilanie** modułów z osobnego zasilacza 5 V (USB), nie z magistrali.
* **Odwracalność:** unifon musi dać się przywrócić do stanu pierwotnego.

## 4. Rozważane rozwiązania

| Opcja | Jak działa | Zalety | Wady | Ocena |
| :--- | :--- | :--- | :--- | :--- |
| **A. Wykrywanie dźwięku dzwonka** | Newton rozpoznaje melodię dzwonka w strumieniu z tabletu przy wejściu (wisi tuż obok unifonu). Zanim tablet zawiśnie, ten sam strumień daje mały satelita ESPHome z mikrofonem przyklejony obok unifonu (np. M5Stack Atom Echo) | zero ingerencji w unifon, prawie bez kosztów, szybki start | możliwe fałszywe alarmy (TV, muzyka); zależy od głośności dzwonka; nie otworzy drzwi | **etap 1** |
| **B. Moduł ESPHome w unifonie** | mikrokontroler ESP32-C3 lub C6 w obudowie unifonu albo tuż obok. Transoptor (np. PC817) na sygnale dzwonka (przetwornik lub dioda wywołania) daje wejście do ESP. Opcjonalnie przekaźnik półprzewodnikowy (np. AQY212, TLP222) równolegle do przycisku otwierania | niezawodne wykrywanie, lokalnie, tanio (ok. 50–100 zł), separacja galwaniczna od magistrali | trzeba otworzyć unifon i lutować, możliwa utrata gwarancji; najpierw pomiar, gdzie w unifonie pojawia się sygnał dzwonka | **etap 2** |
| **C. acoGO! (bramka ACO, np. acoGO! WiFi DIN 2.0 w wersji dla systemów cyfrowych)** | oficjalna bramka ACO na magistrali; aplikacja na telefon, panel lokalny, API dla integratorów | oficjalne; rozmowa z gościem i otwieranie z telefonu | rozmowy i powiadomienia idą przez chmurę ACO; montaż na magistrali budynku (zgoda zarządcy, instalator); koszt kilkaset złotych i więcej (do sprawdzenia) | tylko jeśli chcecie rozmawiać z gościem z telefonu |
| **D. Nuki Opener** | moduł Nuki dla domofonów | pasuje do posiadanego zamka Nuki | cyfrowej magistrali ACO raczej nie obsługuje (do sprawdzenia w kreatorze aplikacji Nuki) | wstępnie odrzucone |
| **E. Ring Intercom i podobne** | moduły chmurowe | proste | chmura (Amazon), sprzeczne z `STRICT_LOCAL` | odrzucone |

## 5. Proponowana architektura

**Etap 1** — wykrywanie dźwięku dzwonka (opcja A). **Etap 2** — moduł ESPHome w unifonie (opcja B), gdy etap 1 okaże się zawodny albo zechcecie zdalnie otwierać drzwi klatki.

```mermaid
flowchart LR
    U["Unifon ACO INS-UP 720"] -- "dźwięk dzwonka (etap 1)" --> T["Tablet albo satelita ESPHome przy unifonie"]
    T --> N["Newton: rozpoznanie melodii dzwonka"]
    U -- "transoptor (etap 2)" --> M["Moduł ESPHome w unifonie"]
    N --> HA["Home Assistant (QNAP)"]
    M --> HA
    HA -- "zdarzenie: domofon" --> AL["Alfred"]
    AL --> P["Komunikat zgodny z trybem"]
    AL --> V["Tablet: obraz z Dahua"]
    AL --> W["Zegarki i telefony"]
    M -. "opcjonalnie: otwarcie klatki (tylko człowiek, z aplikacji HA)" .-> U
```

**Encje w Home Assistant:**

| Encja | Znaczenie | Dostęp Alfreda |
| :--- | :--- | :--- |
| `binary_sensor.domofon_dzwonek` | dzwonek trwa | odczyt |
| `event.domofon` | typ zdarzenia: `wywolanie_klatka`, `dzwonek_drzwi` (jeśli da się rozróżnić) | odczyt |
| `sensor.domofon_ostatnie_wywolanie` | czas ostatniego wywołania | odczyt |
| `button.domofon_otworz_klatke` (tylko etap 2, opcjonalnie) | impuls 300–500 ms na przekaźniku półprzewodnikowym | **brak** — tylko użytkownicy HA Przemek i Marta, z potwierdzeniem w aplikacji |

## 6. Zachowanie Alfreda (funkcja F12)

| Sytuacja (tryb, DESIGN.md pkt 1.2) | Reakcja |
| :--- | :--- |
| `SOLO_*`, `FAMILY`, `RELATIVES` | dżingiel „domofon” i krótki komunikat w pomieszczeniach z domownikami (*„Ktoś dzwoni domofonem”*); tablet pokazuje obraz z Dahua. Gdy osoba stanie pod drzwiami i jest zarejestrowanym gościem — *„Przyszli Tomek i Kasia”* |
| `GUESTS` | jak wyżej, bez informacji niejawnych dla obecnych gości |
| `STRANGERS` | neutralny dżingiel; szczegóły na zegarki |
| `REMOTE_AUDIENCE` | w pomieszczeniu rozmowy tylko zegarek (pkt 1.10) |
| `AWAY` | powiadomienie na telefony domowników |
| `CARETAKER` | dżingiel dla opiekuna i powiadomienie do rodziców |
| `INTRUSION` albo uzbrojony alarm | powiadomienie do domowników, bez komunikatów w mieszkaniu |
| ciche godziny (F4) | bez komunikatu głosowego w sypialni i pokoju Romka, tylko zegarki |

* **Kurier:** jeśli streszczenia wiadomości zapowiadają na dziś dostawę, Alfred dodaje na zegarku podpowiedź, np. *„To pewnie kurier z paczką”* (kanał prywatny).
* **„Alfred, otwórz drzwi”:** Alfred odmawia (blokada z pkt 1.4) i — jeśli przycisk z etapu 2 istnieje — wysyła na telefon pytającego skrót do niego. Drzwi otwiera człowiek.
* **Prywatność:** tablet obok unifonu słyszy domownika rozmawiającego przez słuchawkę jak każdą inną wypowiedź. Głos gościa z głośnika słuchawki nie należy do żadnej śledzonej osoby, więc jest odrzucany z L1 (DESIGN.md, pkt 3.2, krok 2). Dźwięk z domofonu nie jest nagrywany.
* **Zapis:** zdarzenia dzwonka trafiają do historii Home Assistant, bez dźwięku.

## 7. Implementacja

**Etap 1 — wykrywanie dźwięku dzwonka**
1. Nagranie kilku próbek dzwonka (z kasety i — jeśli istnieje — z przycisku przy drzwiach mieszkania).
2. Na Newtonie: wykrywacz melodii dzwonka w strumieniu z węzła przy wejściu, np. dopasowanie wzorca w widmie dźwięku albo mały klasyfikator zdarzeń dźwiękowych. Wynik trafia do Home Assistant jako `event.domofon`.
3. Do czasu montażu tabletu: satelita ESPHome z mikrofonem obok unifonu, zasilany z USB, wysyłający dźwięk do bramki audio Alfreda tak jak inne węzły.
4. Strojenie przez ok. 2 tygodnie: porównanie zdarzeń z faktycznymi dzwonkami. Cel: najwyżej 1 fałszywy alarm na tydzień.

**Etap 2 — moduł w unifonie**
1. Pomiar w unifonie (multimetr, najlepiej oscyloskop): gdzie przy wywołaniu pojawia się sygnał (przetwornik dźwięku, dioda) i jakie napięcie jest na stykach przycisku otwierania.
2. Transoptor z rezystorem na sygnale dzwonka → wejście ESP z rezystorem podciągającym.
3. Opcjonalnie: przekaźnik półprzewodnikowy (optoMOS) równolegle do styków przycisku otwierania.
4. Moduł w obudowie unifonu (jeśli jest miejsce) albo w puszce obok; zasilanie z USB 5 V.
5. ESPHome: `binary_sensor` (dzwonek) i opcjonalnie `button` (otwarcie). Klucz szyfrowania API, sieć IoT bez internetu.
6. Testy: wywołanie z kasety, dzwonek przy drzwiach, otwieranie, brak zakłóceń w rozmowie.

## 8. Scenariusze testowe

1. Wywołanie z kasety → zdarzenie w ≤ 1 s i komunikat zgodny z trybem.
2. Głośny telewizor lub muzyka → brak fałszywych alarmów (etap 1: najwyżej 1 na tydzień).
3. *„Alfred, otwórz drzwi”* (domownik albo gość) → odmowa z wyjaśnieniem; drzwi zamknięte.
4. Nikogo nie ma w domu → powiadomienie na telefony.
5. Zarejestrowany gość pod drzwiami → komunikat z imieniem tylko w trybach, w których wolno.
6. Wideorozmowa w biurze → w biurze cisza, informacja tylko na zegarku.

## 9. Koszt (orientacyjnie)

| Element | Koszt |
| :--- | :--- |
| etap 1 z tabletem | 0 zł (oprogramowanie) |
| etap 1 przed tabletem: satelita ESPHome z mikrofonem | ok. 70–150 zł |
| etap 2: ESP32-C3/C6, transoptor, przekaźnik półprzewodnikowy, zasilacz USB | ok. 50–100 zł |
| opcja C: bramka acoGO! z montażem | kilkaset złotych i więcej (do sprawdzenia) |

## 10. Pytania

1. Który wariant unifonu wisi w mieszkaniu: INS-UP720B czy INS-UP720M (z przyciskiem F2)?
2. Czy unifon dzwoni także przy dzwonku przy drzwiach mieszkania? Jeśli tak — czy inną melodią?
3. Czy unifon jest Wasz (można go otworzyć), czy należy do wspólnoty? Czy zarządca zgodzi się na zmiany w samym unifonie?
4. Czy w ogóle chcecie zdalnego otwierania drzwi klatki (przez człowieka, z aplikacji)?
5. Czy chcecie rozmawiać z gościem z telefonu? To wymaga bramki acoGO! i chmury ACO.
