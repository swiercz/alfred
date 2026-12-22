# Alfred

Hybrydowy, prywatny asystent domowy. Dokumentacja jest po polsku, kod po angielsku (DESIGN.md, sekcja 5). Agent, który przejmuje pracę, zaczyna od [docs/przekazanie-pracy.md](docs/przekazanie-pracy.md) — stan prac, sposób pracy i kolejne kroki.

| Miejsce | Co zawiera |
| :--- | :--- |
| [DESIGN.md](DESIGN.md) | pełna specyfikacja: wymagania, sprzęt, architektura, dane, plan wdrożenia, otwarte kwestie |
| [DESIGN-hps.md](DESIGN-hps.md), [DESIGN-domofon.md](DESIGN-domofon.md), [DESIGN-wydatki.md](DESIGN-wydatki.md) | dokumenty towarzyszące: śledzenie osób, domofon, wydatki |
| [docs/](docs/README.md) | analizy, plany mieszkania i przygotowanie Newtona |
| [prompts/](prompts/README.md) | prompty systemowe i umiejętności dla modeli |
| [deploy/alfred-vm/](deploy/alfred-vm/README.md) | wdrożenie modeli i czatu w VM 107 (Docker Compose) |
| [bench/llm/](bench/llm/README.md) | test modeli lokalnych (szybkość i jakość) i test umiejętności z `prompts/` |
| [newton/](newton/README.md), [wyse/](wyse/) | propozycja v5 innego agenta (kod wzorcowy, [ocena](docs/propozycja-v5.md)) |
