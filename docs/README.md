# Dokumentacja projektu Alfred

Główny dokument projektowy: [DESIGN.md](../DESIGN.md).

![Plan mieszkania z umeblowaniem](img/plan_mieszkania.png)

## Analizy

| Plik | Zawartość |
| :--- | :--- |
| [analiza-sekcji-1.md](analiza-sekcji-1.md) | Analiza wymagań z sekcji 1 (DESIGN.md v2.8): budżet obliczeniowy Newtona, co może trafić do chmury, uwagi U1–U22, propozycje funkcji F1–F17, wymagania niefunkcjonalne. Na początku status decyzji. |
| [plan-mieszkania-analiza.md](plan-mieszkania-analiza.md) | Plan mieszkania pod kątem Alfreda: co widzi kamera, gdzie brakuje mikrofonów, strefy, wnioski. |
| [czujniki-mmwave.md](czujniki-mmwave.md) | Propozycja rozmieszczenia czujników mmWave (M1–M7), wpływ ścian, wybór czujników. |

## Plany mieszkania

| Plik | Co pokazuje |
| :--- | :--- |
| [img/plan_mieszkania.png](img/plan_mieszkania.png) | umeblowanie |
| [img/plan_urzadzenia.png](img/plan_urzadzenia.png) | urządzenia i czujniki (stan obecny) |
| [img/schemat_mmwave.png](img/schemat_mmwave.png) | propozycja czujników mmWave |

Plany są przerysowane z planu w PDF (wymiary przybliżone). Generuje je skrypt [plan/generuj_plany.py](plan/generuj_plany.py):

```
python docs/plan/generuj_plany.py
```

> **Uwaga:** plany pokazują rozmieszczenie kamer i czujek alarmu oraz ich martwe pola. Repozytorium powinno pozostać prywatne.
