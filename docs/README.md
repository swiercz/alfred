# Dokumentacja projektu Alfred

Główny dokument projektowy: [DESIGN.md](../DESIGN.md). Osobne dokumenty projektowe: integracja domofonu i dzwonka — [DESIGN-domofon.md](../DESIGN-domofon.md); wydatki, koszty mediów i lista zakupów — [DESIGN-wydatki.md](../DESIGN-wydatki.md).

![Plan mieszkania z umeblowaniem](img/plan_mieszkania.png)

## Analizy

| Plik | Zawartość |
| :--- | :--- |
| [analiza-sekcji-1.md](analiza-sekcji-1.md) | Analiza wymagań z sekcji 1 (DESIGN.md v2.8): budżet obliczeniowy Newtona, co może trafić do chmury, uwagi U1–U22, propozycje funkcji F1–F17, wymagania niefunkcjonalne. Na początku status decyzji. |
| [plan-mieszkania-analiza.md](plan-mieszkania-analiza.md) | Plan mieszkania pod kątem Alfreda: co widzi kamera, gdzie brakuje mikrofonów, strefy, wnioski. |
| [czujniki-mmwave.md](czujniki-mmwave.md) | Propozycja rozmieszczenia czujników mmWave (M1–M7, całe mieszkanie), wpływ ścian, konkretne modele (Everything Presence Pro) i koszty. |
| [przeglad-calosci.md](przeglad-calosci.md) | Przegląd całego DESIGN.md po zmianach z 15.12: sprzeczności między sekcjami, luki sprzętowe, uzupełnienia, otwarte punkty. |
| [mikrofony.md](mikrofony.md) | Propozycja mikrofonów i głośników Alfreda (wersja 2): ciągły nasłuch w salonie, biurze i sypialni, przetwarzanie na Newtonie, sygnał wzorcowy z Denona przy RTV, Echo co najwyżej jako głośnik; sprzęt i koszty. |
| [gpu.md](gpu.md) | Propozycja wymiany karty graficznej w Newtonie (używany GeForce RTX 3060 12 GB) i porównanie kart. |

## Plany mieszkania

### Interaktywny plan z warstwami

[plan/interaktywny/index.html](plan/interaktywny/index.html) — otwórz w przeglądarce (działa z pliku, bez serwera i bez internetu).

* **Warstwy:** meble, opisy i wymiary, kamery i alarm, czujniki (temperatura, zalanie, dym), ekrany i głośniki, kino domowe, oświetlenie i klimatyzacja, instalacje i sieć, czujniki mmWave (propozycja), węzły audio (propozycja), prywatność i strefy. Gotowe widoki: stan obecny, umeblowanie, mmWave, audio, prywatność, wszystko.
* **Filtry:** status urządzeń (istniejące, planowane, propozycje), zasięgi i pola widzenia, etykiety, krycie mebli.
* **Szczegóły:** kliknięcie urządzenia pokazuje opis, status, pomieszczenie, położenie w metrach i odnośniki do dokumentów; kliknięcie pomieszczenia — listę urządzeń w nim.
* **Narzędzia:** wyszukiwarka (<kbd>/</kbd>), zoom i przesuwanie (kółko, przeciąganie, szczypanie), linijka do mierzenia odległości (<kbd>R</kbd>), eksport do SVG i PNG z legendą, druk. Adres strony zapamiętuje widok i wybrane urządzenie, np. `index.html#widok=audio&u=A2`.
* **Dane:** [plan/interaktywny/dane.js](plan/interaktywny/dane.js) — geometria, warstwy i urządzenia, w tych samych współrzędnych co skrypt obrazów PNG. Przy zmianie położenia urządzeń popraw oba pliki.

> **Uwaga:** plan pokazuje kamery, czujki i ich martwe pola — otwieraj go lokalnie, nie publikuj (np. przez GitHub Pages).

### Obrazy

| Plik | Co pokazuje |
| :--- | :--- |
| [img/plan_mieszkania.png](img/plan_mieszkania.png) | umeblowanie |
| [img/plan_urzadzenia.png](img/plan_urzadzenia.png) | urządzenia i czujniki (stan obecny) |
| [img/schemat_mmwave.png](img/schemat_mmwave.png) | propozycja czujników mmWave |
| [img/schemat_audio.png](img/schemat_audio.png) | propozycja węzłów audio (mikrofony i głośniki Alfreda) |

Plany są przerysowane z planu w PDF (wymiary przybliżone). Generuje je skrypt [plan/generuj_plany.py](plan/generuj_plany.py):

```
python docs/plan/generuj_plany.py
```

### Plany źródłowe

| Plik | Co zawiera |
| :--- | :--- |
| [plan/zrodla/Mieszkanie_z_oznaczeniami.pdf](plan/zrodla/Mieszkanie_z_oznaczeniami.pdf) | plan z poprawkami Przemka: str. 1 — wymiary i przeznaczenie pomieszczeń (szklana ścianka), str. 2 — meble, kamera Reolink, zlew, płyta, tablet |
| [plan/zrodla/Mieszkanie_oryginalny.pdf](plan/zrodla/Mieszkanie_oryginalny.pdf) | plan oryginalny z pierwotnymi nazwami pomieszczeń (np. „Pokój 20 m²” = dziś sypialnia z biurem) |
| [plan/zrodla/Mieszkanie.dwg](plan/zrodla/Mieszkanie.dwg) | plik CAD planu oryginalnego (AutoCAD 2013–2017) |

> **Uwaga:** plany pokazują rozmieszczenie kamer i czujek alarmu oraz ich martwe pola. Repozytorium powinno pozostać prywatne.
