# Alfred

Hybrydowy, prywatny asystent domowy. Dokumentacja jest po polsku, kod po angielsku (DESIGN.md, sekcja 5). Agent, który przejmuje pracę, zaczyna od [docs/przekazanie-pracy.md](docs/przekazanie-pracy.md) — stan prac, sposób pracy i kolejne kroki.

| Miejsce | Co zawiera |
| :--- | :--- |
| [DESIGN.md](DESIGN.md) | pełna specyfikacja (v2.107): wymagania, sprzęt, architektura 100% Docker na Newtonie (bez Galileo, mostki WA/Messenger RO, Panel Admina `:8444`) + Wyse Edge VAD + router Gemini API |
| [DESIGN-hps.md](DESIGN-hps.md), [DESIGN-domofon.md](DESIGN-domofon.md), [DESIGN-wydatki.md](DESIGN-wydatki.md) | dokumenty towarzyszące: śledzenie osób, domofon, wydatki |
| [orchestrator/](orchestrator/) | orkiestrator Alfreda: router (`AdaptiveQueryClassifier`), `TurnHandler`, `VoiceWorker`, `MemoryPipeline`, `DreamingJob`, `PolishPiiScrubber`, `EgressGuard`, `SafetyPolicy`, `HomeAssistantClient`, `PostgresStore` + `pgvector`, `HpsPresenceBridge`, konektory Signal/iCal, daemon `scheduler.py` |
| [audio/](audio/) | potok audio: model Push-after-VAD Wyse → Newton (`EdgeAudioPushClient`, `AudioGateway`), Silero VAD v5, deduplikacja, hybrydowy polski STT (Parakeet TDT 0.6B v3 INT8 + Canary-1B-v2 INT8), `L1Archiver`, lokalny TTS (Wilga / Piper / Supertonic-3 / Pokka), `FillerBank`/dżingle, ciągła biometria mówcy (`CAM++_LM` + `Osoba#N`) |
| [docs/](docs/README.md) | analizy, [schemat architektury i 10 diagramów sekwencji SVG](docs/architektura-diagramy.md), plany mieszkania, przygotowanie Newtona i [przekazanie pracy](docs/przekazanie-pracy.md) |
| [prompts/](prompts/README.md) | prompty systemowe, fragmenty i 18 umiejętności (*skills*) dla modeli |
| [deploy/alfred-vm/](deploy/alfred-vm/README.md), [deploy/wyse/](deploy/wyse/README.md) | wdrożenie 100% w Dockerze: Newton VM 107 (Bocian, Gemma, Qwen3.8-Flash-Next, Caddy, PG+`pgvector`, Redis, audio, `signal-api`, `weekly-scheduler`) i węzeł brzegowy Dell Wyse z Edge VAD |
| [bench/llm/](bench/llm/README.md) | testy modeli lokalnych (szybkość i jakość) oraz test 18 umiejętności (120 przypadków, w tym Gemini API) |
| [newton/](newton/README.md), [wyse/](wyse/) | propozycja v5 innego agenta (archiwum wzorcowe, [ocena](docs/propozycja-v5.md)) |
