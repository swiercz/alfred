# Przekazanie pracy — stan na 25.12.2026

> Dla agenta przejmującego pracę nad Alfredem. Źródłem prawdy pozostaje [DESIGN.md](../DESIGN.md) (wersja 2.105); przy sprzeczności pierwszeństwo mają DESIGN.md i rzeczywisty stan kodu oraz VM 107.

## 1. Jak pracujemy

- **Środowisko pracy:** agent działa bezpośrednio na hoście **VM 107 `alfred`** (`/home/swiercz/git/alfred`, Debian Linux, 2 węzły NUMA, bez GPU). Komendy i testy (w tym testy live przeciwko działającym kontenerom) wykonujemy lokalnie na tej maszynie.
- **Git:** `git@github.com:swiercz/alfred.git`, gałąź `main`. **Agent commituje lokalnie, ale NIE robi `git push`** bez wyraźnej prośby Przemka. Przy uruchamianiu Pythona zawsze ustawiamy `PYTHONDONTWRITEBYTECODE=1`.
- **Komunikacja:** po polsku i zwięźle, szacunki oznaczone „szac.”, klikalne odnośniki do plików. Decyzje architektoniczne i sekcja 2 DESIGN.md (sprzęt/dom) wyłącznie za zgodą Przemka.

### Zasady repozytorium

1. **Język** (DESIGN.md, sekcja 5): kod, nazwy plików z kodem, identyfikatory, komentarze i znaczniki (`[MORE]`, `[CHIME_CONFIRM]`, `---SIGNAL---`) po angielsku; dokumentacja (`DESIGN*.md`, `docs/`, README), prompty i dane testowe po polsku; raporty ze skryptów — po angielsku.
2. **Wersje:** każda zmiana `DESIGN.md` → nowa wersja w nagłówku i wiersz w sekcji 8.
3. **Prompty** ([prompts/README.md](../prompts/README.md)): po każdej zmianie `PYTHONDONTWRITEBYTECODE=1 python3 prompts/validate.py`; zmieniony prompt wraca do `draft`, stan `tested` dopiero po 3 przebiegach testu umiejętności bez błędów (`--repeat 3`).
4. **Bezpieczeństwo i PII (`STRICT_LOCAL`):**
   - surowe L1, surowe wiadomości, biometria, współrzędne $(x, y)$, kody/hasła i oryginały paragonów nigdy nie opuszczają hosta lokalnego;
   - **decyzja 24.12:** imiona, nazwiska, ksywki i pokrewieństwo są traktowane jako dane publiczne i mogą trafiać do Gemini (`scrub_names=False`, Presidio bez `PERSON`);
   - twarde identyfikatory (**PESEL, NIP, IBAN/NRB, telefon, e-mail, adres**) są odwracalnie pseudonimizowane przed wysyłką do Gemini (`PolishPiiScrubber`) i przywracane strumieniowo;
   - dane z zewnątrz trafiają do bloków `<data>` z usuwaniem tagów (U20); `hidden_from`, sejf dla `secret_cue` i twarde blokady HA (`SafetyPolicy`) wymusza wyłącznie kod.

## 2. Infrastruktura i układ 3-modelowy (VM 107 `alfred`)

| Element | Stan (25.12) |
| :--- | :--- |
| Newton | Proxmox VE 9.3, Supermicro X10DRi-T4+, 2 × Xeon E5-2698 v4 (2 × 20 rdzeni, AVX2), 512 GB RAM, bez GPU; ARC ZFS 32 GiB |
| VM 107 `alfred` | Debian, 48 vCPU na 2 węzłach NUMA (`alfred-pin`), ~157 GiB RAM (2 × 78,7 GiB), dysk 256 GB NVMe (3% zajętości), bez swapu; IP `172.23.0.7/16`. Pule: `0–9` HPS (tymczasowo `0–4` współdzielone z Gemmą do startu HPS), `10–16` Gemma, `17–23` usługi/bazy/audio, `24–37` Bocian/Qwen-Flash, `38–47` zapas |
| Modele (`/srv/models`) | Zamontowane na stałe po **NFS z TrueNAS** (`172.23.0.2:/mnt/dual-six-mirror/alfred-models`, wpis w `/etc/fstab`). Aktywne katalogi: `bocian`, `gemma`, `qwen-flash` (w tym `mtp-shared-Q8_0` 2,6 GiB; zbędny `mtp-Q8_0` 3,9 GiB usunięty 25.12), `embeddings` (`multilingual-e5-large` INT8 ONNX, 536 MiB + `tokenizer.json`, 1024 wym.), `stt`, `tts`, `bielik` |
| **1. Bocian S 1.01 `Q4_K_M`** | `:8443`, węzeł NUMA 1 (`24–37`, 14 rdzeni, **32,45 GiB** z `ple-Q4_0`), **24/7**, **88–93 / 17,1–17,8 tok/s**, start 13 s, ciepła tura 4,8 s (**`ik_llama.cpp` `0a394f92` + `nvfp4_act_sat_ik.patch`** ze skalami FP32, `-rtr -fa 1 -c 65536 -np 2 --no-mmap --ple-file --parallel-tool-calls --reasoning off`) — wyłącznie real-time: głos, `house-control`, `wingman-hint`, `by-the-way`, mówiony `morning-briefing`, `relative-date` (dwuprefiksowy warmup KV przy starcie i po powrocie z `qwen-flash`) |
| **2. Gemma-4-12B `Q4_K_M` + `mmproj-F16`** | `:8445`, węzeł NUMA 0 (`0–4`, **5 dedykowanych rdzeni fizycznych**, **9,85 GiB RAM**), **24/7**, **11,0 / 5,0 tok/s** (**`ik_llama.cpp` `0a394f92`**, `-t 5 -rtr -fa 1 -c 16384 -np 1 --no-mmap -ctk q8_0 -ctv q8_0 --reasoning off`) — całe przetwarzanie w tle (bez kolizji HT z `audio-gateway` na `10–15`!): L1→L2, **godzinowe L2→L3 (`hourly_l3`) + `pgvector`**, nocna konsolidacja + douczanie routera (`query-routing`), OCR paragonów (`receipt-reading`) oraz `message-digest`, `needs-action-today`, `voice-note` |
| **3. Qwen3.8-Flash-Next `UD-IQ4_XS`** | `:8447`, 125B-A6B (~91 GiB z `mtp-shared-Q8_0`, **`ik_llama.cpp` `0a394f92` + `-rtr` + MTP `n_max=3`**, `-ctk q8_0 -ctv q8_0 --numa distribute --reasoning off`, **38,74 / 12,76 tok/s**, 94% akceptacji MTP, **2,69× szybciej**), profil `night` — **niedziela 03:30** przez kontener Docker `weekly-scheduler` → [run_weekly_qwen_flash.sh](../deploy/alfred-vm/tools/run_weekly_qwen_flash.sh) (`ALFRED_WEEKLY_EXTERNAL=1` w kontenerze, limit startu 600 s, bezpieczna podmiana `bocian → qwen-flash → bocian` + warmup KV w `alfred-orchestrator` i fallback na Gemmę) |
| Bazy, mostki i usługi Docker (100% Docker, bez Galileo) | Wszystkie **15 kontenerów 24/7** działa w domyślnym profilu `compose.yaml`: `bocian`, `gemma`, `webui` (Caddy HTTPS `:8443/:8444/:8445/:8447/:8448` + wewnętrzna bramka **Hard Read-Only** `:8009`), **`admin-ui`** (Webowy Panel Administracyjny i Czat Full-Flow `:8444`, ZERO dostępu do sejfów `PRIVATE:*`), `postgres` (`pgvector/pgvector:pg17`, `127.0.0.1:5432`, migracje `001`–`007`), `redis` (`127.0.0.1:6379`, AOF + Streams/PubSub), `redis-l1` (`127.0.0.1:6380`, RAM-only), `audio-gateway`, `l1-archiver`, `orchestrator`, `weekly-scheduler` (`docker:27-cli` + `crond`, ndz 03:30), `signal-api`, `matrix-synapse` (0 federacji, 0 internetu), `mautrix-whatsapp` (WhatsApp E2EE RO) i `mautrix-meta` (Messenger E2EE RO) — **Galileo całkowicie pominięte!**; tylko niedzielny `qwen-flash` zostaje pod `--profile night`; węzły brzegowe (Dell Wyse): Docker [deploy/wyse/](../deploy/wyse/README.md) z lokalnym **Edge VAD** |
| Dysk systemowy NVMe | Netac 1 TB (wspólny na hoście) ma 49% zużycia i brak PLP — przeniesienie modeli na NFS odciążyło VM 107 do 3%, ale wymiana NVMe hosta przed produkcją pozostaje zalecana (DESIGN.md, sekcja 6 pkt 25) |

## 3. Zaimplementowane oprogramowanie i wyniki weryfikacji

### Prompty i umiejętności — 18 skilli, 120 przypadków — wszystkie `tested (×3)` ([prompts/](../prompts/README.md))
- `prompts/validate.py`: **OK** (5 promptów/fragmentów, 18 skilli).
- Pełna re-weryfikacja ×3 wszystkich 18 skilli na docelowych modelach (25.12, łącznie **2509/2514 = 99,80%**):
  - **Bocian S 1.01** (5 skilli real-time: `house-control` 266/267, `wingman-hint` 111/111, `by-the-way` 144/144, `morning-briefing` 153/153, `relative-date` 90/90): **764/765 (99,9%, 122/123 czystych)**;
  - **Gemma-4-12B** (9 skilli w tle: `l2-update` 225/225, `l2-topic-change` 75/75, `l3-facts` 159/162, `knowledge-consolidation` 180/180, `query-routing` 120/120, `receipt-reading` 93/93, `message-digest` 186/186, `needs-action-today` 42/42, `voice-note` 147/147): **1227/1230 (99,8%, 162/165 czystych)**;
  - **Qwen3.8-Flash-Next** (`ik_llama.cpp` + MTP `n_max=3`, `weekly-dreaming`, 8 przypadków w tym 4 trudne 90-dniowe): **227/228 (99,6%, 23/24 czystych)** w **11,7 min** przy 94% akceptacji MTP (na 4 trudnych 90-dniowych: 134/135 = 99% vs Gemma 121/135 = 90%);
  - **Gemini API** (`gemini-3.1-flash-lite` + fallback `gemini-3.5-flash-lite`, `thinkingLevel=MINIMAL`, `responseJsonSchema`, 3 skille, 16 przypadków × 3): **291/291 (100%, 48/48 czystych w 2,9 min)** — `gemini-voice-answer` 93/93, `mediator-fact-check` 90/90, `web-research-brief` 108/108 (promowane do `tested`). Live TTFA (Gemini SSE + Piper PL w kontenerze `alfred-orchestrator`): **1,43 s** (`first_sent=1,14 s`).

### Potok audio (`audio/`) i responsywność
- **Ujednolicony model Push-After-VAD** dla Dell Wyse w Dockerze ([deploy/wyse/](../deploy/wyse/README.md), [edge_streamer.py](../audio/edge_streamer.py)) **oraz** przeglądarki w panelu admina (`admin-ui` → `http://audio-gateway:8095`): oba źródła wysyłają gotowe segmenty mowy po lokalnym VAD na **ten sam endpoint `POST /v1/ingest`** w `audio-gateway:8095`! Na Wyse lokalny Edge VAD (Silero VAD v5 ONNX / `AdaptiveEnergyVAD`, `pre-roll` 300 ms, `post-roll` 420 ms) daje **0 B/s po VPN w ciszy** i zero otwartych portów przychodzących na Wyse; głośnik Wyse odbiera zwrotny strumień `GET /v1/tts/stream` (binarne ramki `ALFA`: `FRAME_TTS_PLAY` FIFO, barge-in `FRAME_TTS_STOP`, keepalive `FRAME_HEARTBEAT`). Tryb legacy pull TCP/RTSP pozostaje wspierany opcjonalnie.
- Równoległy **Pass 1 Fast PL STT + Biometria głosu (`CAM++_LM`)** oraz **Pass 2 Accurate PL STT w tle** ([stt.py](../audio/stt.py), [speaker_id.py](../audio/speaker_id.py), [gateway.py](../audio/gateway.py), [run_gateway.py](../audio/run_gateway.py)): jedna kopia modeli STT w RAM (wyłącznie w `audio-gateway`, `numactl --membind=0`, oszczędność ~4,05 GiB RAM w `admin-ui`). **Pełna izolacja NUMA/CPU**: `audio-gateway` zajmuje **6 dedykowanych rdzeni fizycznych `10–15`** (rodzeństwo HT `17–22` całkowicie wolne, zero Gemmy!): **Pass 1** (`Parakeet` + `Whisper small PL-guard` + `CAM++_LM`) przypięte przez `sched_setaffinity` do **`10–11`**, **Pass 2** (`faster-whisper:large-v3-turbo` INT8, `beam=2`, **pakowanie wielu wypowiedzi w 1 okno 30 s** z podziałem po `word_timestamps`) przypięte do **`12–15`** (~1,8–2,2 s/wypowiedź bez narastania kolejki i bez spowalniania Pass 1!). Zapis stanu poprawek w Redis (`alfred:stt:refine:<job_id>`) + publikacja `utterance_draft`/`utterance_refined` do `stream:l1_transcripts` → osobny kontener [archiver.py](../audio/archiver.py) → PostgreSQL `memory_l1`.
- Lokalny polski TTS ([tts.py](../audio/tts.py)) + dżingle/fillery ([chimes.py](../audio/chimes.py)) + biometria ([speaker_id.py](../audio/speaker_id.py)): **Piper PL** (`pl_PL-gosia-medium` / `pl_PL-darkman-medium`, ORT 4 wątki, **RTF 0,049**, ~334 ms pierwsze zdanie), `ElevenLabsTTSBackend` z `EgressGuard` i fallbackiem na Pipera, pre-buforowane `FillerBank` w RAM.

### Orkiestrator (`orchestrator/`)
- Router < 0,5 ms ([classifier.py](../orchestrator/classifier.py), [router.py](../orchestrator/router.py)): `AdaptiveQueryClassifier` (char 3–5-gramy + unigramy/bigramy), twarde bramki bezpieczeństwa, zachowanie `LOCAL_HA` w trybie offline/prywatnym, nocne douczanie przez Gemmę.
- Tura głosowa i responsywność ([turn_handler.py](../orchestrator/turn_handler.py), [voice_worker.py](../orchestrator/voice_worker.py), [streaming.py](../orchestrator/streaming.py)): równoległa kolejka TTS (nie blokuje SSE), anty-ciszowy timer `FillerBank` (750 ms), autoryzacja `PersonRegistry` (Resident-Only Wake), `[CHIME_CONFIRM]`, podział `---SIGNAL---`, deterministyczne F16 (*„zapomnij”* czyści Redis L1 i Postgres `memory_l1`, *„tryb prywatny”*), Warstwa 2 `GeminiModelRouter` (łańcuchy `GEMINI_VOICE_MODELS` / `GEMINI_RESEARCH_MODELS` / `GEMINI_DEEP_MODELS` + circuit breaker `429 PerDay`/RPM/`503`/timeout z zapisem w Redisie i automatycznym `thinkingLevel`).
- Pamięć, dreaming, mostki komunikacyjne i bezpieczeństwo ([memory_pipeline.py](../orchestrator/memory_pipeline.py), [dreaming.py](../orchestrator/dreaming.py), [storage.py](../orchestrator/storage.py), [embeddings.py](../orchestrator/embeddings.py), [pii.py](../orchestrator/pii.py), [egress.py](../orchestrator/egress.py), [safety.py](../orchestrator/safety.py), [ha_client.py](../orchestrator/ha_client.py), [hps_bridge.py](../orchestrator/hps_bridge.py), [connectors.py](../orchestrator/connectors.py), [message_bridges.py](../orchestrator/message_bridges.py), [scheduler.py](../orchestrator/scheduler.py)): trwałe L1/L2/L3/KG + `messages_archive`/`message_digests`/`bridge_health` w PostgreSQL, hybrydowe wyszukiwanie RRF (`GIN` + `pgvector` HNSW 1024-dim z lokalnym **`OnnxE5Embedder`**), **Hard Read-Only `MatrixReadOnlyIngestor`** dla WhatsApp + Messenger E2EE (odcięty siecią `bridges`, wyłącznie `GET` przez Caddy `:8009`, transkrypcja głosówek F25 w RAM przez `ffmpeg` + Parakeet, sanityzacja U20 + Gemma `needs-action-today`/`message-digest`, monitoring mostków F17/U22), daemon 24/7 (`hourly_l3`, `nightly`, warmup KV Bociana; niedzielny `weekly` przez kontener Docker `weekly-scheduler`).

### Testy automatyczne — **128 testów** (stan na 26.12, w tym 110 unit/mock + 18 live lokalnych; 0 zużycia limitu Gemini domyślnie)
```bash
PYTHONDONTWRITEBYTECODE=1 python3 prompts/validate.py
ALFRED_LIVE_TESTS=1 PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s audio/tests -v
ALFRED_LIVE_TESTS=1 PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s orchestrator/tests -v
```
- `audio/tests`: **16/16 OK** (w tym testy Edge VAD na Wyse: tłumienie ciszy, heartbeaty, `FRAME_SPEECH_END`, TTS downlink w ciszy oraz live gateway → Redis → L1Archiver → Postgres).
- `orchestrator/tests`: **112 testów** (94 unit/mock, w tym 13 mockowanych testów `GeminiModelRouter`, 5 testów mostków Read-Only WhatsApp/Messenger + głosówki F25 + monitoring F17, 3 testy Panelu Admina / izolacji sejfów / kasowania z zakresu dat / czatu Full-Flow oraz 17 lokalnych live E2E przeciwko Bocianowi `:8443`, Gemmie `:8445`, Postgres `pgvector`/`messages_archive` i Redis). Żywy test Gemini uruchamia się **wyłącznie** z jawnym `ALFRED_LIVE_GEMINI_TESTS=1` (zwykłe `ALFRED_LIVE_TESTS=1` nie zużywa limitu Gemini API).

## 4. Co dalej

1. **Podpięcie rzeczywistego sprzętu i usług mieszkania (100% Docker):**
   - pierwszy fizyczny węzeł audio — Dell Wyse w biurze z kontenerem [deploy/wyse/](../deploy/wyse/README.md) (lokalny Edge VAD + `ALFRED_AUDIO_SOURCES` w `.env`) oraz `docker compose up -d` na Newtonie (wszystkie 14 usług 24/7 już działa na VM 107);
   - parowanie mostków WhatsApp (QR) i Messenger (E2EE) na Newtonie przez `bash deploy/alfred-vm/tools/pair_bridges.sh`, token Home Assistant (`HA_URL`, `HA_TOKEN`), parowanie `signal-api` (`SIGNAL_SENDER_NUMBER`) oraz kalendarze (`ALFRED_CALENDAR_ICS_URLS`);
   - opcjonalnie: po włączeniu billing/PAYG w Google AI Studio można przełączyć `GEMINI_MODEL=gemini-3-flash-preview` oraz `GEMINI_ENABLE_SEARCH=1` (obecny Free Tier ma limit 20 RPD dla `gemini-3-flash-preview` i 0 dla Google Search Grounding; domyślny `gemini-3.1-flash-lite` + fallback `gemini-3.5-flash-lite` działa bez przeszkód na Free Tier);
   - weryfikacja STT na rzeczywistych nagraniach z mieszkania (DESIGN.md, sekcja 6 pkt 19).
2. **Etap 1 — HPS (*Home Positioning System*, [DESIGN-hps.md](../DESIGN-hps.md)):** czujniki mmWave, kamery, biometria i strumień obecności do `HpsPresenceBridge` (po starcie HPS zawęzić `gemma` `cpuset` z `0-4,10-16` do `10-16`).
3. **Infrastruktura:** wymiana dysku NVMe na hoście Newton (dwa NVMe z PLP w lustrze) i dodanie VM 107 do tygodniowych kopii `vzdump` + krzyżowy backup baz na QNAP.

## 5. Gdzie szukać

| Temat | Plik |
| :--- | :--- |
| Pełna specyfikacja, decyzje, historia zmian | [DESIGN.md](../DESIGN.md) (v2.105) |
| Schemat architektury i 10 diagramów sekwencji (SVG) | [architektura-diagramy.md](architektura-diagramy.md), [diagrams/](diagrams/) |
| Wdrożenie w VM 107 i Dell Wyse (100% Docker) | [deploy/alfred-vm/README.md](../deploy/alfred-vm/README.md), [deploy/wyse/README.md](../deploy/wyse/README.md) |
| Prompty i 18 umiejętności | [prompts/README.md](../prompts/README.md) |
| Testy modeli i 120 przypadków umiejętności | [bench/llm/README.md](../bench/llm/README.md) |
| Przygotowanie Newtona, NUMA, GPU | [newton-przygotowanie.md](newton-przygotowanie.md), [cpu-numa.md](cpu-numa.md), [gpu.md](gpu.md) |
| Dokumenty towarzyszące | [DESIGN-hps.md](../DESIGN-hps.md), [DESIGN-domofon.md](../DESIGN-domofon.md), [DESIGN-wydatki.md](../DESIGN-wydatki.md) |
