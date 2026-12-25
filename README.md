# Alfred

Hybrydowy, prywatny asystent domowy. Dokumentacja jest po polsku, kod po angielsku (DESIGN.md, sekcja 5). Agent, który przejmuje pracę, zaczyna od [docs/przekazanie-pracy.md](docs/przekazanie-pracy.md) — stan prac, sposób pracy i kolejne kroki.

| Miejsce | Co zawiera |
| :--- | :--- |
| [DESIGN.md](DESIGN.md) | pełna specyfikacja (v2.104): wymagania, sprzęt, architektura 3-modelowa + router Gemini API, dane, plan wdrożenia, otwarte kwestie |
| [DESIGN-hps.md](DESIGN-hps.md), [DESIGN-domofon.md](DESIGN-domofon.md), [DESIGN-wydatki.md](DESIGN-wydatki.md) | dokumenty towarzyszące: śledzenie osób, domofon, wydatki |
| [orchestrator/](orchestrator/) | orkiestrator Alfreda: router (`AdaptiveQueryClassifier`), `TurnHandler`, `VoiceWorker`, `MemoryPipeline`, `DreamingJob`, `PolishPiiScrubber`, `EgressGuard`, `SafetyPolicy`, `HomeAssistantClient`, `PostgresStore` + `pgvector`, `HpsPresenceBridge`, konektory Signal/iCal, daemon `scheduler.py` |
| [audio/](audio/) | potok audio: model pull Wyse ← Newton (`EdgeAudioServer`, `AudioGateway`), Silero VAD v5, deduplikacja, hybrydowy polski STT (Parakeet INT8 + Whisper large-v3-turbo), `L1Archiver`, lokalny Piper PL TTS + ElevenLabs, `FillerBank`/dżingle, biometria mówcy |
| [docs/](docs/README.md) | analizy, [schemat architektury i 10 diagramów sekwencji SVG](docs/architektura-diagramy.md), plany mieszkania, przygotowanie Newtona i [przekazanie pracy](docs/przekazanie-pracy.md) |
| [prompts/](prompts/README.md) | prompty systemowe, fragmenty i 18 umiejętności (*skills*) dla modeli |
| [deploy/alfred-vm/](deploy/alfred-vm/README.md) | wdrożenie w VM 107 (Docker Compose: Bocian, Gemma, Qwen3.8-Flash-Next, Caddy, PostgreSQL + `pgvector`, Redis, profil `audio`) |
| [bench/llm/](bench/llm/README.md) | testy modeli lokalnych (szybkość i jakość) oraz test 18 umiejętności (120 przypadków, w tym Gemini API) |
| [newton/](newton/README.md), [wyse/](wyse/) | propozycja v5 innego agenta (archiwum wzorcowe, [ocena](docs/propozycja-v5.md)) |
