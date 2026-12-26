# Alfred w VM 107 — Docker Compose

Wdrożenie 3-modelowej architektury Alfreda, baz danych oraz potoku audio i orkiestratora w VM 107 (`172.23.0.7`). Przydział rdzeni, pamięci NUMA i sieci: [DESIGN.md](../../DESIGN.md) (pkt 3.3.A) i [docs/newton-przygotowanie.md](../../docs/newton-przygotowanie.md); pomiary: [docs/cpu-numa.md](../../docs/cpu-numa.md).

## Usługi (`compose.yaml`)

| Usługa | Profil | Rola | vCPU gościa | Pamięć / NUMA | Sieć | Port |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `bocian` | domyślny (24/7) | **Bocian S 1.01 Q4_K_M** + `ple-Q4_0` (**`ik_llama.cpp` `0a394f92` + `nvfp4_act_sat_ik.patch`**, `-rtr -fa 1 -c 65536 -np 2 --no-mmap --ple-file --parallel-tool-calls --reasoning off`) — wyłącznie ścieżka czasu rzeczywistego: głos, `house-control`, Wingman, `by-the-way`, `morning-briefing`, `relative-date` (88–93 / 17,1–17,8 tok/s) | `24–37` (14 rdzeni) | węzeł 1 (`numactl --membind=1`), ~32,5 GiB | `models` (internal) | — |
| `gemma` | domyślny (24/7) | **Gemma-4-12B Q4_K_M** + `mmproj-F16` (**`ik_llama.cpp` `0a394f92`**, `-t 5 -rtr -fa 1 -c 16384 -np 1 --no-mmap -ctk q8_0 -ctv q8_0 --reasoning off`) — całe tło: L1→L2, godzinowe `hourly_l3`, nocna konsolidacja + douczanie routera, OCR paragonów, `message-digest`, `needs-action-today`, `voice-note` (11,0 / 5,0 tok/s, zero kolizji HT z STT) | `0–4` (5 fizycznych rdzeni) | węzeł 0 (`numactl --membind=0`), ~9,9 GiB | `models` (internal) | — |
| `qwen-flash` | `night` (ndz 03:30) | **Qwen3.8-Flash-Next UD-IQ4_XS** (125B-A6B, **`ik_llama.cpp` `0a394f92` + `-rtr` + MTP `shared-Q8_0` `n_max=3`**, `-c 32768 -np 1 -ctk q8_0 -ctv q8_0`, `--reasoning off`) — 90-dniowe `weekly-dreaming` zamiast Bociana (2,69× szybciej) | `24–37` (14 rdzeni) | `--numa distribute` (oba węzły, ~91 GiB z MTP) | `models` (internal) | — |
| `webui` | domyślny | Caddy: HTTPS z własnym urzędem certyfikacji przed Panel Administracyjny (`:8444`), czat/API modeli (`:8443` Bocian, `:8445` Gemma, `:8447` Qwen), Matrix VPN (`:8448`) oraz wewnętrzną bramkę **Hard Read-Only** (`:8009`, HTTP 403 dla zapisu) | `16,23,5–9` | węzeł 0 | `models`, `bridges`, `front` | `8443`, `8444`, `8445`, `8447`, `8448` |
| `postgres` | domyślny | PostgreSQL 17 + `pgvector` (scalony kanoniczny schemat `001_schema.sql` + `002_bridge_databases.sh`: trwałe `memory_l1`/`l2`/`l3`, pełne kolumny prywatności `scope`/`flags`/`hidden_from` na L1/L2/L3 i czatach pod kaskadowe przekwalifikowanie, `chat_scope_overrides`, pełne powiązania pochodzenia `L1 → L2 ↔ L3` (`memory_l3_sources` + znaczniki przyrostowego *dreaming* i `needs_recompress`), HNSW `vector(1024)` na L2 i L3, GIN FTS na L1/L2/L3/czatach, graf wiedzy, `messages_archive`, `message_digests`/`bridge_health`, bazy `synapse`/`mautrix_whatsapp`/`mautrix_meta`) | `16,23,5–9` | węzeł 0 | `data`, `bridges` | `127.0.0.1:5432` |
| `redis` | domyślny | Redis 7 (AOF) — kolejki IPC (`stream:l1_transcripts`, `stream:wake_commands`), Pub/Sub `tts:playback`, stan | `16,23,5–9` | węzeł 0 | `data` | `127.0.0.1:6379` |
| `redis-l1` | domyślny | Redis 7 **RAM-only** (`--save "" --appendonly no`, tmpfs) — szybki bufor podręczny L1 (`STRICT_LOCAL`) | `16,23,5–9` | węzeł 0 (256 MB limit) | `data` | `127.0.0.1:6380` |
| `audio-gateway` | domyślny (24/7) | **Ujednolicony Push AudioGateway (`:8095`)** dla Dell Wyse (Push-After-VAD) i przeglądarki w `admin-ui` (oraz opcjonalnego pull RTSP/TCP): **6 dedykowanych rdzeni fizycznych** (HT `17–22` puste, zero kolizji z Gemmą!): Pass 1 (`Parakeet` + `PL-guard` + biometria `CAM++_LM`) przypięte do `10–11` (~450 ms zawsze!), Pass 2 (`faster-whisper:large-v3-turbo`, `beam=2`, **pakowanie wielu wypowiedzi w 1 okno 30 s** → ~1,8–2,2 s/wypowiedź!) przypięte do `12–15`, zapis do `stream:l1_transcripts` / `stream:wake_commands` oraz strumień zwrotny TTS (`GET /v1/tts/stream` + `RedisTtsBus`) | `10–15` (6 fizycznych: `10–11` P1 / `12–15` P2) | węzeł 0 (`numactl --membind=0`) | `data`, `front` | `8095` |
| `l1-archiver` | domyślny (24/7) | Osobny kontener czytający `stream:l1_transcripts` i archiwizujący `utterance_draft`/`utterance_refined` do PostgreSQL `memory_l1` | `16,23,5–9` | węzeł 0 | `data` | — |
| `orchestrator` | domyślny (24/7) | Daemon 24/7 (`python3 -m orchestrator.scheduler`): `VoiceWorker` + warunkowe przeszukiwanie archiwalnych wątków L2 (`NeedsPastL2Detector`, 0 ms narzutu na zwykłych pytaniach) + lokalny TTS + Warstwa 2 `GeminiModelRouter` + harmonogram `hourly_l3` (`XX:05`, w tym kompresja wiadomości WA/Messenger/Signal → L2 → L3/KG) i `nightly` (`03:00`) | `16,23,5–9` | węzeł 0 (`numactl --membind=0`) | `data`, `models`, `front` | — |
| `weekly-scheduler` | domyślny (24/7) | Kontener Docker (`docker:27-cli` + `crond`, czas lokalny PL) uruchamiający niedzielne 90-dniowe *dreaming* (`03:30` → `run_weekly_qwen_flash.sh`, 100% w Dockerze) | `16,23,5–9` | węzeł 0 | `front` | — |
| `signal-api` | domyślny (24/7) | `bbernhard/signal-cli-rest-api` — mostek Signal 1:1 i grupowy (wewnętrznie `http://signal-api:8080`, bezpośrednio na Newtonie zamiast Galileo) | `16,23,5–9` | węzeł 0 | `data`, `front` | — |
| `matrix-synapse` | domyślny (24/7) | Zamknięty lokalny serwer Matrix (`alfred.local`, **0 federacji, 0 internetu**) spinający mostki WhatsApp i Messenger z bazą PostgreSQL | `16,23,5–9` | węzeł 0 | `bridges` (internal) | — |
| `mautrix-whatsapp` | domyślny (24/7) | Oficjalny mostek Go `bridgev2` dla **WhatsApp Multi-Device E2EE** (QR, grupy + głosówki F25, bez potwierdzeń odczytu) — odczytywany przez Alfreda wyłącznie *Read-Only* przez Caddy `:8009` | `16,23,5–9` | węzeł 0 | `bridges`, `front` | — |
| `mautrix-meta` | domyślny (24/7) | Oficjalny mostek Go `bridgev2` dla **Facebook Messenger E2EE** (sesja przeglądarki, grupy + głosówki F25, bez potwierdzeń odczytu) — odczytywany przez Alfreda wyłącznie *Read-Only* przez Caddy `:8009` | `16,23,5–9` | węzeł 0 | `bridges`, `front` | — |
| `admin-ui` | domyślny (24/7) | **Webowy Panel Administracyjny i Czat Full-Flow** (`https://172.23.0.7:8444`): deleguje STT do `audio-gateway:8095` (~1,0 GiB RAM); w trybie normalnym blokada sejfów `PRIVATE:*` (tylko pamięć wspólna `HOUSEHOLD`); w trybie Debug (`ALFRED_ADMIN_DEBUG=1`) podgląd pamięci L1/L2/L3 włącznie z sejfami, `vault_access_log` i bogaty Debug Inspector czatu; **interaktywna przeglądarka Grafu Wiedzy**; **Biometria głosu**; backfill WA/Messenger/Signal; kaskadowe przekwalifikowanie prywatności; ręczne Dreaming, tokeny `.env`, logi Docker | `16,23,5–9` | węzeł 0 (`numactl --membind=0`) | `data`, `models`, `bridges`, `front` | — |

Pliki: [compose.yaml](compose.yaml), [llama/](llama/) (`Dockerfile`, `entrypoint.sh`, `patches/bocian/`, `patches/bocian-ik/`), [audio-stt/](audio-stt/) (`Dockerfile`), [postgres/init/](postgres/init/) (`001_schema.sql`, `002_bridge_databases.sh`), [caddy/Caddyfile](caddy/Caddyfile), [.env.example](.env.example), [setup-host.sh](setup-host.sh), [tools/speed-test.sh](tools/speed-test.sh), [tools/cache-test.sh](tools/cache-test.sh), [tools/run_weekly_qwen_flash.sh](tools/run_weekly_qwen_flash.sh), [tools/bootstrap_matrix_bridges.sh](tools/bootstrap_matrix_bridges.sh), [tools/pair_bridges.sh](tools/pair_bridges.sh).

## Modele po NFS (`/srv/models`)

Katalog `/srv/models` jest zamontowany na stałe w `/etc/fstab` po **NFS z TrueNAS** (`172.23.0.2:/mnt/dual-six-mirror/alfred-models`), co odciążyło lokalny dysk NVMe VM 107 o ok. 188 GiB (zajętość ~3%). Aktywne katalogi na NFS: `bocian/`, `gemma/`, `qwen-flash/`, `embeddings/` (`multilingual-e5-large` INT8 ONNX, 1024-dim), `stt/`, `tts/`, `bielik/`. Ponieważ kontenery wczytują wagi raz do RAM (`--no-mmap`), opóźnienie NFS nie wpływa na szybkość generowania.

## Uruchomienie (VM 107, użytkownik `swiercz`)

### 1. Docker i ustawienia hosta (raz)

```bash
cd ~/git/alfred/deploy/alfred-vm
sudo sh setup-host.sh
exit  # ponowne logowanie aktywuje grupę docker
```

Skrypt konfiguruje limity brudnych stron (`vm.dirty_bytes`), sieci Dockera w `10.217.0.0/16` (bez kolizji z `172.23.0.0/16`), rotację logów i `live-restore`.

### 2. Poprawka Bociana i plik `.env`

```bash
cd ~/git/alfred/deploy/alfred-vm
cp .env.example .env
```

Poprawka Bociana dla `ik_llama.cpp` ([llama/patches/bocian-ik/nvfp4_act_sat_ik.patch](llama/patches/bocian-ik/nvfp4_act_sat_ik.patch)) jest w repozytorium git z przypiętym skrótem SHA-256 w `SHA256SUMS` ([llama/patches/bocian-ik/README.md](llama/patches/bocian-ik/README.md)). Archiwalna konfiguracja dla mainline `llama.cpp` zostaje w [llama/patches/bocian/README.md](llama/patches/bocian/README.md).

### 3. Budowa i start całego stosu 24/7 (100% Docker)

```bash
docker compose build
docker compose up -d
docker compose ps
```

Uruchamia od razu wszystkie **15 kontenerów 24/7**: `bocian` (`:8443`), `gemma` (`:8445`), `webui`, `admin-ui` (`:8444`), `postgres`, `redis`, `redis-l1`, `audio-gateway`, `l1-archiver`, `orchestrator`, `signal-api`, `matrix-synapse`, `mautrix-whatsapp`, `mautrix-meta` oraz `weekly-scheduler` (tylko niedzielny `qwen-flash` zostaje pod `--profile night`). Scalony schemat SQL (`postgres/init/001_schema.sql` + `002_bridge_databases.sh`) wykonuje się automatycznie przy pierwszej inicjalizacji wolumenu; dla mostków WhatsApp/Messenger uruchom jednorazowo bootstrap:

```bash
bash tools/bootstrap_matrix_bridges.sh
bash tools/pair_bridges.sh status
```

### 4. Parowanie WhatsApp / Messenger (*Read-Only*) oraz podpięcie Dell Wyse

- **WhatsApp (QR) i Messenger (E2EE):** `orchestrator` jest całkowicie odcięty od `matrix-synapse` (osobna sieć `bridges: internal: true`) i czyta wiadomości **wyłącznie przez bramkę Caddy `:8009`**, która na poziomie sieci blokuje każdą metodę inną niż `GET`/`HEAD` (HTTP 403). Parowanie kont Przemka i Marty:
  ```bash
  bash tools/pair_bridges.sh credentials przemek   # dane logowania do https://172.23.0.7:8448 (przez VPN)
  bash tools/pair_bridges.sh whatsapp przemek      # start logowania @whatsappbot
  bash tools/pair_bridges.sh messenger przemek     # instrukcja parowania @facebookbot (E2EE)
  ```
- **Węzeł audio Dell Wyse (Push-After-VAD):** w 100% w Dockerze z lokalnym Edge VAD ([deploy/wyse/README.md](../wyse/README.md)) — nie wymaga otwierania portów na Wyse ani wpisywania jego IP w `.env` Newtona! Wystarczy wskazać `ALFRED_GATEWAY_URL=http://172.23.0.7:8095` na Wyse, a dźwięk po VAD trafi dokładnie tą samą ścieżką co mikrofon z panelu admina (`POST /v1/ingest` + `GET /v1/tts/stream`). Opcjonalne źródła pull (np. kamery RTSP) oraz klucze (`HA_URL`/`HA_TOKEN`, `SIGNAL_SENDER_NUMBER`) można wpisać w `.env` i przeładować usługi:

```bash
docker compose up -d
```

### 5. Sprawdzenie przypięcia NUMA, pamięci podręcznej i szybkości

```bash
p=$(pgrep -f 'alias bocian-s-1.01')
taskset -cp $p                         # oczekiwane: 24-37
sudo numastat -p $p | tail -1          # prawie cała pamięć w Node 1 (~32-35 GiB)
sh tools/speed-test.sh                 # Bocian Q4_K_M (ik_llama.cpp): ~88-93 t/s prefill, ~17,1-17,8 t/s decode
sh tools/cache-test.sh                 # test pamięci podręcznej KV (2,1k tok: 41 s -> 0,8 s)
```

### 6. Czat i API w przeglądarce

- **https://172.23.0.7:8444** — **Panel Administracyjny Alfreda i Czat Full-Flow**: w trybie normalnym panel pokazuje wyłącznie **wspólną pamięć domową (`HOUSEHOLD`)**, twardo blokując sejfy osobiste (`PRIVATE:*` / `SECRET`); w trybie **Debug** (`ALFRED_ADMIN_DEBUG=1`) odblokowuje podgląd pamięci L1/L2/L3 z filtrem sejfów i flag widoczności (`PUBLIC`/`RELATIVES`/`CARETAKER`/`HIDE_FROM_CHILDREN`/`SECRET`), KG z sejfami, `vault_access_log` oraz rozbudowany **Debug Inspector** w czacie (czasy etapów, uprawnione zakresy, paski prawdopodobieństw routera, zanonimizowane zapytanie PII, fakty dopuszczone i wstrzymane, podgląd promptu). Zawiera też **interaktywną Bazę i Graf Wiedzy** (Obsidian/Gephi/yFiles: stały rozmiar czcionek *screen-space* niezależny od zoomu, 4-poziomowy *Semantic Zoom* LOD 0–3 z detekcją kolizji etykiet, minimapę, wyszukiwarkę najkrótszej ścieżki `Shift+klik`, scalanie duplikatów encji, kolorowanie wg typu/prywatności/społeczności, powiązane fakty L3 w Inspektorze, pełny ekran i eksport PNG), **kaskadowe i masowe przekwalifikowanie prywatności** faktów (`L3 → L2 → L1` i czaty, KG) z podglądem *dry-run*, **Paletę Poleceń (`Ctrl+K`)**, zwijany pasek boczny (`Ctrl+B`), filtrowanie i auto-tail logów Docker oraz **wybór długości backfillu czatów** przy parowaniu i **wymuszony backfill bez duplikatów** (`ALFRED_BACKFILL_DAYS`). Czat wspiera mówienie przez mikrofon (**Polski STT z ochroną języka** `Parakeet + fallback Whisper PL`), strumieniowy lokalny **Piper PL TTS**, wskaźnik aktywności sejfu na żywo i eksport rozmowy `.md`. Przełączanie trybu debug:
  ```bash
  bash tools/admin_debug.sh on     # włącz podgląd L1/L2/L3 + sejfów PRIVATE:* + Debug Inspector czatu
  bash tools/admin_debug.sh off    # wróć do trybu normalnego (sejfy zablokowane, tylko statystyki i kasowanie)
  ```
- **https://172.23.0.7:8443** — Bocian S 1.01 (24/7, API `/v1`);
- **https://172.23.0.7:8445** — Gemma-4-12B (24/7, wizja + zadania L1/L2/L3);
- **https://172.23.0.7:8447** — Qwen3.8-Flash-Next (tylko podczas niedzielnego przebiegu `--profile night`);
- **https://172.23.0.7:8448** — lokalny Matrix Synapse (wyłącznie przez VPN, do parowania WhatsApp i Messengera przez Element / klienta Matrix; 0 federacji).

W OPNsense porty `8443`, `8445`, `8447` powinny być dostępne wyłącznie z zaufanych sieci przez VPN. Certyfikat główny Caddy można pobrać przez `docker compose cp webui:/data/caddy/pki/authorities/local/root.crt ~/caddy-root.crt`.

### 7. Cotygodniowe głębokie *dreaming* (Qwen3.8-Flash-Next, niedziela 03:30 — 100% w Dockerze)

Obsługuje domyślny kontener Docker **`weekly-scheduler`** (`docker:27-cli` + `crond`, czas `CET/CEST`, przy `ALFRED_WEEKLY_EXTERNAL=1` w kontenerze `orchestrator` — bez żadnych jednostek `systemd` na hoście) wywołujący [tools/run_weekly_qwen_flash.sh](tools/run_weekly_qwen_flash.sh), który bezpiecznie:
1. zatrzymuje `bocian` (zwalniając rdzenie `24–37` i ~33 GiB RAM);
2. uruchamia `qwen-flash` (`--profile night`, `ik_llama.cpp` + `-rtr` + MTP `shared-Q8_0`, ~91 GiB z `--numa distribute`) i czeka do 600 s na `healthy` w Dockerze (zimny start z NFS + repacking ~350 s);
3. wywołuje 90-dniowy `DreamingJob` w kontenerze `alfred-orchestrator` (z `OnnxE5Embedder` 1024-dim i automatycznym fallbackiem na Gemmę w razie awarii);
4. przez `trap EXIT` **zawsze** zatrzymuje `qwen-flash`, przywraca `bocian` i rozgrzewa oba jego prefiksy KV (`house-control` + `local-voice`) wewnątrz `alfred-orchestrator` (`--warmup-bocian`).

Ręczne wywołanie (np. testowo):

```bash
bash tools/run_weekly_qwen_flash.sh
```

## Na co dzień

| Polecenie | Co robi |
| :--- | :--- |
| `docker compose ps` | stan wszystkich kontenerów |
| `docker compose logs -f --tail 50 bocian` | dziennik Bociana (analogicznie `gemma`, `orchestrator`, `audio-gateway`) |
| `docker stats --no-stream` | użycie CPU i RAM kontenerów |
| `docker compose --profile night down` | zatrzymanie i usunięcie wszystkich kontenerów (wolumeny i modele na NFS zostają) |

## Uwagi bezpieczeństwa

- Sieć `models` jest wewnętrzna (`internal: true`) — kontenery modeli nie mają wyjścia do internetu.
- Kontenery `llama-server` działają z `cap_drop: ALL` (tylko `SYS_NICE` dla `numactl`), `no-new-privileges`, `read_only: true` i montowaniem `/models:ro`.
- Porty `postgres` (`5432`), `redis` (`6379`) i `redis-l1` (`6380`) są zbindowane wyłącznie do `127.0.0.1`.
- Własne reguły zapory (`DOCKER-USER`) bez `flush ruleset` w `/etc/nftables.conf`, żeby nie usunąć reguł Dockera.
