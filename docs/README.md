# Dokumentacja projektu Alfred

Główny dokument projektowy: [DESIGN.md](../DESIGN.md). Osobne dokumenty projektowe: śledzenie osób i rozpoznawanie tożsamości (HPS — *Home Positioning System*, niezależny od Alfreda) — [DESIGN-hps.md](../DESIGN-hps.md); integracja domofonu i dzwonka — [DESIGN-domofon.md](../DESIGN-domofon.md); wydatki, koszty mediów i lista zakupów — [DESIGN-wydatki.md](../DESIGN-wydatki.md). Wdrożenie w maszynie Alfreda na Newtonie (VM 107, Docker Compose): [deploy/alfred-vm/README.md](../deploy/alfred-vm/README.md). Testy modeli lokalnych (szybkość i jakość) i test umiejętności z `prompts/`: [bench/llm/README.md](../bench/llm/README.md). **Stan prac i wskazówki dla agenta, który przejmuje pracę: [przekazanie-pracy.md](przekazanie-pracy.md).**

![Plan mieszkania z umeblowaniem](img/plan_mieszkania.png)

## Schematy architektury i sekwencji (SVG)

Pełny wektorowy schemat architektoniczny systemu oraz 10 diagramów sekwencji UML dla wszystkich przypadków użycia (UC1–UC10): **[architektura-diagramy.md](architektura-diagramy.md)** (pliki SVG w [diagrams/](diagrams/), generator [diagrams/generate_diagrams.py](diagrams/generate_diagrams.py)).

![Architektura systemu Alfred](diagrams/00-architektura-systemu.svg)

## Analizy

| Plik | Zawartość |
| :--- | :--- |
| [architektura-diagramy.md](architektura-diagramy.md) | Wektorowy schemat architektury całego systemu (`00-architektura-systemu.svg`) oraz 10 diagramów sekwencji UML (`seq-01`..`seq-10`) dla wszystkich przypadków użycia Alfreda. |
| [analiza-sekcji-1.md](analiza-sekcji-1.md) | Analiza wymagań z sekcji 1 (DESIGN.md v2.8): budżet obliczeniowy Newtona, co może trafić do chmury, uwagi U1–U22, propozycje funkcji F1–F17, wymagania niefunkcjonalne. Na początku status decyzji. |
| [plan-mieszkania-analiza.md](plan-mieszkania-analiza.md) | Plan mieszkania pod kątem Alfreda: co widzi kamera, gdzie brakuje mikrofonów, strefy, wnioski. |
| [czujniki-mmwave.md](czujniki-mmwave.md) | Propozycja rozmieszczenia czujników mmWave (M1–M7, całe mieszkanie), wpływ ścian, konkretne modele (Everything Presence Pro) i koszty. |
| [przeglad-calosci.md](przeglad-calosci.md) | Przegląd całego DESIGN.md po zmianach z 15.12: sprzeczności między sekcjami, luki sprzętowe, uzupełnienia, otwarte punkty. |
| [przeglad-usprawnienia.md](przeglad-usprawnienia.md) | Przegląd DESIGN.md v2.21 z czterech stron (spójność, prywatność i bezpieczeństwo, architektura i niezawodność, nowe funkcje): pilne decyzje (biometria na Dahua, mikrofony kamer, blokady w HA, bezpieczeństwo dziecka), wykonalność na obecnym sprzęcie, 18 nowych funkcji, 25 poprawek spójności, pytania. |
| [mikrofony.md](mikrofony.md) | Propozycja mikrofonów i głośników Alfreda (wersja 2): ciągły nasłuch w salonie, biurze i sypialni, przetwarzanie na Newtonie, sygnał wzorcowy z Denona przy RTV, Echo co najwyżej jako głośnik; sprzęt i koszty. |
| [gpu.md](gpu.md) | Karta graficzna dla Newtona: stosunek szybkości dla Alfreda do ceny (rozdz. 0h) — polecana używana RTX 3060 12 GB, później druga (razem 24 GB), alternatywa używana RTX 3090 24 GB; porównanie kart z listy (RTX 5060 Ti, 5070 Ti, 3090, RTX 2000 Ada, A1000, RTX 4000 Ada), karty serwerowe (Tesla V100, P40, T4, A100, Quadro RTX 8000, MI50), V100 32 GB a RTX 3090, Radeon AI PRO R9700, Intel Arc B580 i Arc Pro B65, ceny z rynku; Titan Z; lista kontrolna przed zakupem (X10DRi-T4+). |
| [modele.md](modele.md) | Modele decyzyjne, predykcyjne i małe klasyfikatory obok modeli językowych: zasady, gdzie mają sens (tożsamość jako prawdopodobieństwo, router modeli, zapasy, koszty, filtry przed modelem w tle), gdzie ich nie używać, kolejność, Gemini Decisions API. |
| [optymalizacja.md](optymalizacja.md) | Optymalizacja obliczeń na Newtonie: kaskada od reguł, parserów i wyszukiwania przez osadzenia i małe klasyfikatory do Qwena i Gemini. L2 jako stan z przyrostami, polecenia i proste pytania bez modeli językowych, wyszukiwanie hybrydowe (BM25 i wektory), paragony przez OCR i parser, percepcja z klatek kluczowych, warianty użycia GPU, wybór modelu lokalnego (Qwen3.5, Gemma 4, Bielik), prywatność pamięci promptu, budżet przed i po, pomiary. |
| [transkrypcja.md](transkrypcja.md) | Rozpoznawanie mowy: zastosowania (polecenia, rozmowy do L1, notatki i wiadomości głosowe), porównanie modeli po polsku (Parakeet, Canary, Whisper, Cohere, Nemotron, Voxtral), proponowany przebieg z drugim przejściem i słownikiem domu, co waży więcej niż model, plan pomiaru. |
| [propozycja-v5.md](propozycja-v5.md) | Ocena propozycji „Alfred v5” innego agenta (pliki `newton/` i `wyse/`): model ciągły Bocian S 1.0, model nocny Qwen3.8-27B, co przejąć, co jest sprzeczne z wcześniejszymi decyzjami, baza wiedzy, agenci proaktywni, ocena kodu i decyzje Przemka z 20.12. |
| [cpu-numa.md](cpu-numa.md) | Obliczenia na CPU z przypisaniem NUMA: czy CPU wystarczy dla każdego zadania, przydział węzłów i ustawienia (Proxmox, `llama.cpp`), pomiary w etapie 0 i kryteria zakupu karty graficznej. |
| [newton-przygotowanie.md](newton-przygotowanie.md) | Przygotowanie Newtona i utworzenie jednej maszyny dla Alfreda i HPS-u: wynik sprawdzenia (pamięć, dysk, sieć, brak karty graficznej, IOMMU), decyzje z 20.12, dwa węzły NUMA ze skryptem przypinającym vCPU, polecenia `qm create`, podział usług w gościu (kontenery Docker Compose: rdzenie, pamięć, sieci), budżet pamięci węzłów i porównanie jednej maszyny z kilkoma (NUMA, pamięć, izolacja, ryzyko wycieku przez modele). |

## Plany mieszkania

### Interaktywny plan z warstwami

[plan/interactive/index.html](plan/interactive/index.html) — otwórz w przeglądarce (działa z pliku, bez serwera i bez internetu).

* **Warstwy:** meble, opisy, wymiary (wszystkie wymiary z planu PDF), kamery i alarm, czujniki (temperatura, zalanie, dym), ekrany i głośniki, kino domowe, oświetlenie (oczka, lampy wiszące, kinkiety), ogrzewanie i klimatyzacja (pętle podłogówki, grzejnik, klimatyzator), instalacje i sieć, czujniki mmWave (propozycja), węzły audio (propozycja), prywatność i strefy, obszary HPS w salonie (wejście, salon, RTV, kuchnia). Gotowe widoki: stan obecny, umeblowanie, wymiary, oświetlenie, ogrzewanie, mmWave, audio, prywatność, obszary HPS, wszystko.
* **Filtry:** status urządzeń (istniejące, planowane, propozycje), zasięgi i pola widzenia, etykiety, krycie mebli.
* **Szczegóły:** kliknięcie urządzenia pokazuje opis, status, pomieszczenie, położenie w metrach i odnośniki do dokumentów; kliknięcie pomieszczenia — listę urządzeń, grup oświetlenia i pętli podłogówki; najechanie na wymiar — jego wartość i rodzaj.
* **Narzędzia:** wyszukiwarka (<kbd>/</kbd>), zoom i przesuwanie (kółko, przeciąganie, szczypanie), linijka do mierzenia odległości (<kbd>R</kbd>), eksport do SVG i PNG z legendą, druk. Adres strony zapamiętuje widok i wybrane urządzenie, np. `index.html#widok=audio&u=A2`.
* **Dane:** [plan/interactive/data.js](plan/interactive/data.js) — geometria, warstwy i urządzenia, w tych samych współrzędnych co skrypt obrazów PNG. Przy zmianie położenia urządzeń popraw oba pliki. Wymiary, punkty świetlne, pętle podłogówki i rozkład łazienki mają jedno źródło: [plan/layers.json](plan/layers.json) — skrypt PNG czyta je bezpośrednio i zapisuje kopię dla planu interaktywnego (`interactive/layers.js`, nie edytuj ręcznie).

> **Uwaga:** plan pokazuje kamery, czujki i ich martwe pola — otwieraj go lokalnie, nie publikuj (np. przez GitHub Pages).

### Obrazy

| Plik | Co pokazuje |
| :--- | :--- |
| [img/plan_mieszkania.png](img/plan_mieszkania.png) | umeblowanie (z rozkładem łazienki i kierunkami otwierania drzwi) |
| [img/plan_urzadzenia.png](img/plan_urzadzenia.png) | urządzenia i czujniki (stan obecny) |
| [img/plan_wymiary.png](img/plan_wymiary.png) | wszystkie wymiary z planu PDF (cm): ściany, otwory, 270 cm do szklanej ścianki |
| [img/plan_oswietlenie.png](img/plan_oswietlenie.png) | oczka fi60, lampy wiszące i kinkiety Hue (sufit podwieszany g-k) |
| [img/schemat_ogrzewanie.png](img/schemat_ogrzewanie.png) | pętle podłogówki A–H (tradycyjne i frezowane), grzejnik w łazience, klimatyzator, czujniki temperatury |
| [img/schemat_mmwave.png](img/schemat_mmwave.png) | propozycja czujników mmWave |
| [img/schemat_audio.png](img/schemat_audio.png) | propozycja węzłów audio (mikrofony i głośniki Alfreda) |

Plany są przerysowane z planu w PDF (ok. 1,7 cm/px; wymiary w cm — na planie wymiarów). Generuje je skrypt [plan/generate_plans.py](plan/generate_plans.py) — uruchom go też po każdej zmianie [plan/layers.json](plan/layers.json):

```
python docs/plan/generate_plans.py
```

### Plany źródłowe

| Plik | Co zawiera |
| :--- | :--- |
| [plan/zrodla/Mieszkanie_z_oznaczeniami.pdf](plan/zrodla/Mieszkanie_z_oznaczeniami.pdf) | plan z poprawkami Przemka: str. 1 — wymiary i przeznaczenie pomieszczeń (szklana ścianka), str. 2 — meble, kamera Reolink, zlew, płyta, tablet |
| [plan/zrodla/Mieszkanie_oryginalny.pdf](plan/zrodla/Mieszkanie_oryginalny.pdf) | plan oryginalny z pierwotnymi nazwami pomieszczeń (np. „Pokój 20 m²” = dziś sypialnia z biurem) |
| [plan/zrodla/Mieszkanie.dwg](plan/zrodla/Mieszkanie.dwg) | plik CAD planu oryginalnego (AutoCAD 2013–2017) |

> **Uwaga:** plany pokazują rozmieszczenie kamer i czujek alarmu oraz ich martwe pola. Repozytorium powinno pozostać prywatne.
