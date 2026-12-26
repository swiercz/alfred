#!/usr/bin/env python3
"""Generate Alfred's complete SVG architecture and UML sequence diagram suite.

Outputs into `docs/diagrams/`:
  - 00-architektura-systemu.svg         Master system architecture (all nodes, NUMA, Docker, networks, cloud)
  - seq-01-glos-sterowanie-ha.svg       UC1: Voice command, wake auth, HA control & Hard Safety Guardrails
  - seq-02-glos-gemini-router-pii.svg   UC2: General/hybrid voice -> Gemini Tier-2 Router + PII scrub + TTS
  - seq-03-prywatnosc-sejfy-tryby.svg   UC3: Privacy vaults, GUESTS mode, F16 forget, private mode & REMOTE_AUDIENCE
  - seq-04-nasluch-pamiec-l1-l2-l3.svg  UC4: Continuous background listening -> Dual-Pass STT -> L1/L2/L3 + pgvector
  - seq-05-dreaming-nocny-tygodniowy.svg UC5: Hourly L3, nightly dreaming (Gemma) & Sunday 90d dreaming (Qwen-Flash)
  - seq-06-mediator-research-bytheway.svg UC6: Mediator (U6), web-research-brief (Signal) & Tactful By-the-Way
  - seq-07-wingman-komunikatory-briefing.svg UC7: Silent Wingman, Signal/WA/Messenger Read-Only & Morning Briefing
  - seq-08-wydatki-paragony-notatki.svg UC8: Receipt Vision OCR (Gemma), Signal voice notes (F24), expenses & shopping
  - seq-09-hps-tablet-obecnosc-alerty.svg UC9: Independent HPS tracking, Face-Gated Tablet UI & INTRUSION alert
  - seq-10-domofon-dzwonek.svg          UC10: Intercom Aco INS-UP720B, doorbell & U19 hard unlock block

Usage:
  PYTHONDONTWRITEBYTECODE=1 python3 docs/diagrams/generate_diagrams.py
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from svg_kit import Participant, SequenceDiagram, SvgCanvas  # noqa: E402


def build_architecture_svg() -> list[str]:
    W, H = 1960, 1440
    c = SvgCanvas(W, H, title="Alfred — Architektura Systemu (v2.107)")

    # Header banner
    c.rect(0, 0, W, 76, fill="#0F172A", stroke="#0F172A", stroke_width=0, rx=0, layer="bg")
    c.text(28, 32, "ALFRED — Architektura Systemu (v2.107)", size=21, fill="#FFFFFF", weight="700")
    c.text(
        28,
        56,
        "Hybrydowy, prywatny asystent domowy • 100% Docker • Mieszkanie (Wyse Edge VAD) ↔ VPN ↔ Newton VM 107 (2× NUMA, 3 LLM, mostki) + TrueNAS ↔ Chmura",
        size=11.6,
        fill="#CBD5E1",
    )
    c.badge(W - 24, 24, "100% DOCKER • EDGE VAD • BEZ GALILEO", fill="#1E293B", text_fill="#38BDF8", stroke="#38BDF8", size=10.5, h=26, align_right=True)

    # =========================================================================
    # ZONE 1: MIESZKANIE (x=20..448, w=428)
    # =========================================================================
    c.zone_box(
        20, 92, 428, 1326,
        "1. MIESZKANIE (Wrocław, ul. Boczna)",
        "LAN zaufana + VLAN IoT (bez internetu) + VLAN Kamery (bez internetu)",
        theme="home",
        badge_text="UPS",
    )
    c.card(
        34, 152, 400, 210,
        "Węzły Audio (Docker) — Edge VAD",
        [
            "• Biuro: Dell Wyse J4105 (deploy/wyse/ Docker + /dev/snd)",
            "• Lokalny Edge VAD (Silero v5 ONNX / Energy VAD):",
            "  0 ciszy po VPN! Tylko 20 B HEARTBEAT co 5 s + SPEECH_END",
            "• Pre-roll 300 ms + post-roll 360 ms ↑ + 24/7 FIFO TTS ↓",
            "• Salon: stół (Jabra + RPi), aneks (HA Voice), RTV (XVF3800)",
            "• Wejście: Xiaomi Pad 7 • Sypialnia: HA Voice • Pokój: Tapo",
        ],
        accent="#1D4ED8",
        badge_text="DOCKER + EDGE VAD",
    )
    c.card(
        34, 376, 400, 208,
        "Czujniki, Kamery, Domofon & Kotłownia",
        [
            "• 7× mmWave M1–M7 (współrzędne x,y lokalnie, bez chmury)",
            "• Kamery: Reolink Duo 2V (salon 180°), Dahua (korytarz),",
            "  Tapo (pokój Romka, odizolowany VLAN)",
            "• PIR alarmu (PLC), kontaktrony, Aqara (temp/dym/zalanie)",
            "• Domofon Aco INS-UP720B + przycisk dzwonka (F12)",
            "• Piwnica: kocioł Viessmann, Kincony A16v3, gaz/woda",
        ],
        accent="#0369A1",
        badge_text="WEJŚCIA HPS/HA",
    )
    c.card(
        34, 598, 400, 232,
        "Schowek — QNAP TS-453D & Automatyka",
        [
            "• Home Assistant + MCP Server (sterowanie budynkowe)",
            "• QVR Pro (rejestrator kamer + kopia na TrueNAS), Jellyfin",
            "• Kincony T16M (42 oczka + lampy) + Philips Hue (biuro)",
            "• Sterownik PLC Alarm (Modbus RTU/TCP — tylko arm!)",
            "• Zamek Nuki (tylko lock!), klima AUX (18–28 °C)",
            "• Kino: Denon AVR-X2800H, TV, winda projektora i ekran",
            "• Krzyżowa kopia baz PostgreSQL Alfreda",
        ],
        accent="#0F766E",
        badge_text="HA + MCP",
    )
    c.card(
        34, 844, 400, 208,
        "Wyjścia, Ekrany & Urządzenia Osobiste",
        [
            "• Głośniki węzłów audio + Amazon Echo (tylko głośnik)",
            "• Ulanzi TC001 (matryca LED — neutralny status MQTT)",
            "• E-ink E1001 / E1002 (pogoda + kalendarz, poza Alfredem)",
            "• Kanały prywatne Przemka i Marty (EYES_ONLY):",
            "  – Apple Watch (Przemek) & Garmin Venu 3S (Marta)",
            "  – iPhone: Signal 1:1 z Alfredem + „Naciśnij i mów” (F23)",
        ],
        accent="#4F46E5",
        badge_text="GŁOS + WINGMAN",
    )
    c.card(
        34, 1066, 400, 338,
        "Twarde Reguły Prywatności i Bezpieczeństwa",
        [
            "• Resident-Only Wake: wywołują tylko Przemek i Marta",
            "  (dziecko, gość, obcy i TV są ignorowani — 0 reakcji)",
            "• Tryby APARTMENT_SOCIAL_MODE: AWAY, SOLO_*,",
            "  FAMILY, RELATIVES, GUESTS, STRANGERS, CARETAKER,",
            "  INTRUSION + nakładki CHILDREN_PRESENT, REMOTE_AUDIENCE",
            "• Łazienka: 0 mikrofonów i 0 kamer",
            "• Hard Block U19: ZAKAZ otwierania Nuki/domofonu",
            "  oraz rozbrajania alarmu PLC przez jakikolwiek kod AI",
            "• 100% Docker: wszystkie komponenty serwerowe i węzeł",
            "  Wyse w kontenerach (read_only, cap_drop: ALL)",
        ],
        accent="#BE123C",
        fill="#FFF1F2",
        stroke="#FDA4AF",
        badge_text="HARD POLICY",
    )

    # =========================================================================
    # VPN TUNNEL STRIP (x=468..516, w=48) — label safely below cross-VPN arrows
    # =========================================================================
    c.rect(468, 92, 48, 1326, fill="#CCFBF1", stroke="#0F766E", stroke_width=2.0, rx=10, layer="zones")
    c.badge(471, 104, "VPN", fill="#0F766E", text_fill="#FFFFFF", size=10.0, h=20, layer="labels")
    c.add(
        '<text x="492" y="1205" font-family="Inter, Segoe UI, Arial, sans-serif" font-size="11.5" '
        'font-weight="700" fill="#0F766E" text-anchor="middle" transform="rotate(-90 492 1205)">'
        'VPN SITE-TO-SITE (OPNsense ↔ Mieszkanie)</text>',
        "labels",
    )

    # =========================================================================
    # ZONE 2: SERWEROWNIA PWr (x=536..1536, w=1000) — NEWTON ONLY (NO GALILEO!)
    # =========================================================================
    c.zone_box(
        536, 92, 1000, 1326,
        "2. SERWEROWNIA PWr — Newton (Proxmox VE 9.3, 2× Xeon E5-2698 v4, 512 GB RAM, bez GPU) + TrueNAS",
        "Całość w 100% w Dockerze na Newtonie (bez serwera Galileo) • Dostęp wyłącznie dla Przemka • UPS • 0 chmury dla STRICT_LOCAL",
        theme="slate",
        badge_text="STRICT_LOCAL",
    )

    # VM 107 alfred container
    c.zone_box(
        552, 150, 968, 1060,
        "VM 107 alfred (172.23.0.7 • Debian • 100% Docker Compose • 48 vCPU przypięte NUMA • ~157 GiB RAM • bez swapu)",
        "",
        theme="neutral",
        badge_text="100% DOCKER",
    )

    # NUMA NODE 0 (x=566..1130, w=564)
    c.zone_box(
        566, 196, 564, 1002,
        "NUMA Node 0 (vCPU 0–23 • ~78,7 GiB RAM)",
        "HPS + Audio/STT + Orkiestrator + Gemma-4-12B + Bazy + Mostki + Scheduler",
        theme="numa0",
        badge_text="data + front",
    )
    c.card(
        578, 252, 540, 102,
        "HPS — Home Positioning System (Docker, vCPU 0–9, 0 sieci)",
        [
            "• Niezależny silnik śledzenia (DESIGN-hps.md): fuzja mmWave + klatki kamer + głos",
            "• Sticky identity → TrackedPerson (tożsamość, strefa, aktywność) + alerty INTRUSION",
            "• Publikuje obecność do Home Assistant (MQTT) oraz strumień stanu do Alfreda",
        ],
        accent="#0369A1",
        badge_text="NIEZALEŻNY",
    )
    c.card(
        578, 366, 540, 132,
        "audio-gateway (:8095, 6 fiz. vCPU 10–15 • membind=0) & l1-archiver",
        [
            "• Ujednolicony Push HTTP (/v1/ingest): Wyse (Edge VAD, 0 B/s ciszy) = przeglądarka admin-ui",
            "• Rozłączne rdzenie fiz. (HT 17–22 puste!): Pass 1 (10–11: Parakeet+CAM++ ~450 ms)",
            "• Pass 2 (12–15: Whisper large-v3-turbo, pakowanie 30s batch ~1,9 s/wyp.) → Redis + L1",
            "• Downlink TTS (/v1/tts/stream ALFA + barge-in) • L1Archiver → trwałe PG memory_l1",
        ],
        accent="#0F766E",
        badge_text="UNIFIED PUSH STT",
    )
    c.card(
        578, 510, 540, 242,
        "orchestrator & admin-ui — Daemon 24/7 (vCPU 16,23,5–9 • membind=0)",
        [
            "• Warstwa 1 Routera (<0,5 ms): AdaptiveQueryClassifier (douczany nocą) + HpsPresenceBridge",
            "• TurnHandler & VoiceWorker: PersonRegistry (Resident-Only Wake), SafetyPolicy (Hard Block HA),",
            "  has_sensitive_context (Fail-Safe Local), SentenceChunker (skróty PL, ---SIGNAL---, [MORE])",
            "• Responsywność: równoległa kolejka TTS (lokalny Piper PL RTF 0,049), FillerBank 750 ms (RAM),",
            "  [CHIME_CONFIRM] dla prostych poleceń HA, F16 „zapomnij” (RAM + PG scrub 60 s)",
            "• MemoryPipeline & DreamingJob: L1→L2, hourly_l3 (XX:05), nightly (03:00), weekly (90d)",
            "• Lokalny semantyczny OnnxE5Embedder (multilingual-e5-large INT8 ONNX, 1024 wym., 50 ms)",
            "• Brama Chmurowa: PolishPiiScrubber + EgressGuard + Warstwa 2 GeminiModelRouter (circuit breaker)",
            "• Konektory: HomeAssistantClient, SignalConnector (http://signal-api:8080), CalendarConnector",
        ],
        accent="#4338CA",
        badge_text="SERCE ALFREDA",
    )
    c.card(
        578, 764, 540, 120,
        "Gemma-4-12B Q4_K_M + mmproj-F16 (:8445 • vCPU 0–4 • 5 fiz. • 9,85 GiB)",
        [
            "• ik_llama.cpp (-t 5 -rtr -fa 1 -ctk q8_0 -ctv q8_0 --reasoning off) • 11,0 / 5,0 tok/s • tło",
            "• 9 skilli (1227/1230 = 99,8%): l2-update, l2-topic-change, l3-facts, knowledge-consolidation,",
            "  query-routing (120/120), receipt-reading (OCR paragonów 93/93), message-digest,",
            "  needs-action-today, voice-note (notatki głosowe / zakupy)",
        ],
        accent="#0369A1",
        badge_text="24/7 TŁO + OCR",
    )
    # Data layer inside Node 0 (y=896..1060, h=164)
    c.card(
        578, 896, 224, 164,
        "PostgreSQL 17 + pgvector",
        [
            "• 127.0.0.1:5432 (trwałe)",
            "• memory_l1 / l2 / l3 (HNSW 1024)",
            "• graf wiedzy KG, sejfy PRIVATE:*",
            "• persons, router_training_*",
            "• audyt: actions_log, egress_log,",
            "  vault_access_log, kb_jobs",
        ],
        accent="#B45309",
        fill="#FFFBEB",
        stroke="#FCD34D",
        body_size=9.5,
    )
    c.card(
        812, 896, 174, 164,
        "Redis AOF + L1 RAM",
        [
            "• :6379 AOF (IPC):",
            "  stream:l1_transcripts,",
            "  stream:wake_commands,",
            "  tts:playback, private_zones,",
            "  gemini:cooldown:*",
            "• :6380 RAM-only (bufor L1)",
        ],
        accent="#BE123C",
        fill="#FFF1F2",
        stroke="#FDA4AF",
        body_size=9.5,
    )
    c.card(
        996, 896, 122, 164,
        "Caddy + Admin",
        [
            "• :8444 Admin UI",
            "  + Czat (0 sejfów)",
            "• :8443/:8445/:8447",
            "• :8448 Matrix VPN",
            "• :8009 GET-only RO",
            "  (HTTP 403 zapis)",
        ],
        accent="#0F766E",
        fill="#F0FDFA",
        stroke="#5EEAD4",
        body_size=9.5,
    )
    # Bridges & Docker weekly-scheduler inside Node 0 (y=1072..1186, h=114) — NO GALILEO!
    c.card(
        578, 1072, 330, 114,
        "Mostki (Docker • Hard Read-Only)",
        [
            "• signal-api (signal-cli-rest-api, 1:1)",
            "• matrix-synapse (0 federacji) + mautrix-whatsapp",
            "• mautrix-meta (Messenger E2EE) • sieć bridges",
            "• Odczyt TYLKO przez Caddy :8009 (403 zapis)",
        ],
        accent="#334155",
        fill="#F8FAFC",
        stroke="#94A3B8",
        badge_text="BEZ GALILEO",
        body_size=9.5,
    )
    c.card(
        918, 1072, 200, 114,
        "weekly-scheduler",
        [
            "• docker:27-cli + crond",
            "• Czas PL (CET/CEST)",
            "• Ndz 03:30: 90d dreaming",
            "• 0 systemd na hoście",
        ],
        accent="#065F46",
        fill="#ECFDF5",
        stroke="#6EE7B7",
        badge_text="CRON",
        title_size=11.0,
        body_size=9.5,
    )

    # NUMA NODE 1 (x=1146..1506, w=360)
    c.zone_box(
        1146, 196, 360, 1002,
        "NUMA Node 1 (vCPU 24–37)",
        "Modele LLM • sieć models: internal: true (0 internetu)",
        theme="numa1",
        badge_text="14 rdzeni",
    )
    c.card(
        1160, 252, 332, 276,
        "Bocian S 1.01 Q4_K_M (:8443 • 24/7)",
        [
            "• ik_llama.cpp + nvfp4_act_sat_ik.patch (FP32)",
            "• -rtr -fa 1 -c 65536 -np 2 --ple-file",
            "  --parallel-tool-calls --reasoning off",
            "• 32,5 GiB RAM (membind=1) • start 13 s",
            "• 88–93 / 17,1–17,8 tok/s • ciepła tura 4,8 s",
            "• Dwuprefiksowy warmup KV (HA + głos)",
            "• 5 skilli real-time (764/765 = 99,9%):",
            "  house-control, wingman-hint (111/111),",
            "  by-the-way, morning-briefing, relative-date",
            "• Fallback offline i LOCAL_PRIVATE",
        ],
        accent="#047857",
        badge_text="REAL-TIME",
    )
    c.card(
        1160, 542, 332, 290,
        "Qwen3.8-Flash-Next (:8447 • ndz 03:30)",
        [
            "• 125B-A6B MoE (UD-IQ4_XS + mtp-shared-Q8_0)",
            "• ik_llama.cpp + -rtr + MTP n_max=3 (94% acc.)",
            "• --numa distribute (~91 GiB), -ctk/v q8_0",
            "• 38,7 / 12,8 tok/s (2,69× szybciej)",
            "• Kontener Docker weekly-scheduler (ndz 03:30):",
            "  docker:27-cli → run_weekly_qwen_flash.sh",
            "• Bezpieczna podmiana 100% w Dockerze:",
            "  stop bocian → qwen-flash (90d 227/228) →",
            "  start bocian + warmup KV w orchestratorze",
            "  (automatyczny fallback na Gemmę-4-12B)",
        ],
        accent="#065F46",
        badge_text="PROFIL NIGHT",
    )
    c.card(
        1160, 846, 332, 164,
        "Sandbox & Izolacja (100% Docker)",
        [
            "• Docker network models: internal: true (0 sieci)",
            "• read_only: true, cap_drop: ALL (+SYS_NICE)",
            "• Wolumen /models:ro (NFS), tmpfs /tmp",
            "• Porty PG/Redis wyłącznie na 127.0.0.1",
            "• vCPU 38–47: pula zapasowa gościa VM 107",
        ],
        accent="#BE123C",
        fill="#FFF1F2",
        stroke="#FDA4AF",
        badge_text="ZERO EGRESS",
    )
    c.card(
        1160, 1024, 332, 162,
        "Jakość & Weryfikacja",
        [
            "• 18/18 skilli tested (×3) • 120 przypadków",
            "  (2509/2514 kontroli = 99,80%)",
            "• 128 testów automatycznych (audio + Edge VAD",
            "  + mostki RO + Admin UI + orchestrator)",
            "• 0 zużycia limitów Gemini w CI/CD",
        ],
        accent="#334155",
        badge_text="99,80% LLM",
    )

    # Bottom row inside Serwerownia PWr (y=1230..1404, h=174) — ONLY TrueNAS + OPNsense!
    c.card(
        552, 1230, 580, 174,
        "VM TrueNAS (172.23.0.2 • ZFS 40 TB RAIDZ1)",
        [
            "• Eksport NFS /srv/models (~188 GiB modeli ładowanych raz przez --no-mmap):",
            "  bocian/, gemma/, qwen-flash/, embeddings/ (E5-large ONNX),",
            "  stt/ (Parakeet + Whisper + Silero VAD), tts/ (Piper PL)",
            "• Kopia nagrań kamer QVR Pro z mieszkania",
            "• Tygodniowe kopie VM 107 (vzdump) i replika puli rpool",
        ],
        accent="#B45309",
        fill="#FFFBEB",
        stroke="#FCD34D",
        badge_text="NFS / BACKUP",
    )
    c.card(
        1148, 1230, 372, 174,
        "VM OPNsense (Brama VPN + zapora)",
        [
            "• Brama sieci VM 107 (vmbr2) i koniec tunelu VPN",
            "• Allowlista wyjść dla orchestrator + bridges:",
            "  Gemini API, ElevenLabs, Google Cal, Signal, Push",
            "• HPS i sieć models: 0 dostępu do internetu",
            "• Dostęp do portów :8443/:8445/:8447 tylko przez VPN",
        ],
        accent="#0F766E",
        fill="#F0FDFA",
        stroke="#5EEAD4",
        badge_text="FIREWALL",
    )

    # =========================================================================
    # ZONE 3: CHMURA (x=1566..1940, w=374)
    # =========================================================================
    c.zone_box(
        1566, 92, 374, 1326,
        "3. CHMURA (Internet)",
        "Wyłącznie za PolishPiiScrubber + EgressGuard",
        theme="cloud",
        dash="8,4",
        badge_text="0 STRICT_LOCAL",
    )
    c.card(
        1580, 152, 346, 164,
        "Brama Prywatności (Egress Firewall)",
        [
            "• NIGDY nie wychodzi: surowy dźwięk, L1, surowe",
            "  wiadomości, biometria, x,y, paragony, kody/hasła",
            "• PolishPiiScrubber: maskuje PESEL/NIP/IBAN/tel/",
            "  email/adres (<TAG_N>); imiona/pokrewieństwo jawne",
            "• Audyt każdego wywołania w PG egress_log",
        ],
        accent="#BE123C",
        fill="#FFF1F2",
        stroke="#FDA4AF",
        badge_text="EGRESS GUARD",
    )
    c.card(
        1580, 332, 346, 298,
        "Google Gemini API (x-goog-api-key)",
        [
            "• Sterowane przez Warstwę 2 GeminiModelRouter:",
            "• voice_fast (gemini-voice-answer • 1000 RPD):",
            "  3.1-flash-lite (1,43 s TTFA) → 3.5-flash-lite",
            "• research / mediator (web-research-brief,",
            "  mediator-fact-check): 3-flash-preview (20 RPD) →",
            "  3.5-flash-lite → 3.1-flash-lite",
            "• deep_async (Signal): 3.8-flash (LOW) →",
            "  4-hydrogen (LOW) → 3.5-flash-lite",
            "• 3 skille tested (×3): 291/291 (100%)",
            "• Circuit breaker 429/503/PerDay + Redis TTL",
            "• Strumieniowa de-anonimizacja SSE w locie",
        ],
        accent="#6D28D9",
        badge_text="TIER-2 ROUTER",
    )
    c.card(
        1580, 646, 346, 132,
        "ElevenLabs Flash v2.5 WS",
        [
            "• Opcjonalny cloud TTS dla odpowiedzi z Gemini",
            "• Blokowany w private_mode / offline →",
            "  automatyczny fallback na lokalny Piper PL",
            "• Również przechodzi przez EgressGuard",
        ],
        accent="#7C3AED",
        badge_text="CLOUD TTS",
    )
    c.card(
        1580, 794, 346, 132,
        "Google Calendar API / ICS",
        [
            "• Odczyt kalendarzy rodzinnych (CalendarConnector)",
            "• Kalendarz służbowy Przemka: wyłącznie bloki",
            "  wolny/zajęty (zero tytułów, opisów i linków)",
            "• Izolacja błędów pojedynczych źródeł iCal",
        ],
        accent="#4F46E5",
        badge_text="READ-ONLY",
    )
    c.card(
        1580, 942, 346, 154,
        "Komunikatory & Powiadomienia Push",
        [
            "• Serwery Signal / WhatsApp / Messenger",
            "  (łączone przez kontenery bridges na Newtonie VM 107)",
            "• Push APNs / HA Companion dla Apple Watch,",
            "  Garmin Venu 3S i iPhone poza siecią domową",
            "• Wingman w LAN idzie lokalnie przez HA",
        ],
        accent="#6D28D9",
        badge_text="PUSH / CHAT",
    )

    # Legend card
    c.rect(1580, 1112, 346, 292, fill="#FFFFFF", stroke="#94A3B8", stroke_width=1.5, rx=10, shadow=True, layer="cards")
    c.text(1596, 1138, "Legenda interakcji i granic", size=12.5, fill="#0F172A", weight="700")
    legend_rows = [
        ("#1D4ED8", None, "arrow-blue", "Ścieżka krytyczna (Edge VAD↑, TTS↓, HA MCP)"),
        ("#047857", None, "arrow-emerald", "Przetwarzanie 100% lokalne (LLM, STT, PG)"),
        ("#0F766E", "6,4", "arrow-teal-open", "Tło / asynchroniczne (Streams, NFS, MQTT)"),
        ("#6D28D9", None, "arrow-purple", "Chmura (wyłącznie po PII Scrub + EgressGuard)"),
        ("#BE123C", "6,3", "arrow-red", "Twarda blokada / granica STRICT_LOCAL"),
    ]
    ly = 1172
    for col, dash, mk, lbl in legend_rows:
        c.arrow([(1596, ly), (1652, ly)], color=col, width=2.2, dash=dash, marker_end=mk, layer="overlay")
        c.text(1664, ly + 4, lbl, size=10.2, fill="#334155", weight="500", layer="overlay")
        ly += 42

    # =========================================================================
    # INTER-COMPONENT ARROWS (clean orthogonal routing strictly in gutters!)
    # =========================================================================
    # 1. Audio Nodes (Docker + Edge VAD) <-> audio-gateway (through VPN)
    c.arrow(
        [(434, 248), (468, 248)],
        color="#1D4ED8", width=2.2, marker_end="arrow-blue", marker_start="arrow-blue",
    )
    c.arrow(
        [(516, 248), (542, 248), (542, 415), (578, 415)],
        color="#1D4ED8", width=2.2, marker_end="arrow-blue", marker_start="arrow-blue",
        label="Push WAV↑ / TTS↓", label_pos=(500, 218), label_size=9.1,
    )

    # 2. Sensors/Cameras -> HPS (through VPN)
    c.arrow(
        [(434, 435), (468, 435)],
        color="#0369A1", width=2.0, dash="6,4", marker_end="arrow-teal-open",
    )
    c.arrow(
        [(516, 435), (530, 435), (530, 304), (578, 304)],
        color="#0369A1", width=2.0, dash="6,4", marker_end="arrow-teal-open",
        label="mmWave / klatki", label_pos=(492, 410), label_size=9.0,
    )

    # 3. Orchestrator <-> Home Assistant MCP (through VPN)
    c.arrow(
        [(578, 675), (516, 675)],
        color="#1D4ED8", width=2.2, marker_end="arrow-blue", marker_start="arrow-blue",
    )
    c.arrow(
        [(468, 675), (434, 675)],
        color="#1D4ED8", width=2.2, marker_end="arrow-blue", marker_start="arrow-blue",
        label="HA MCP / MQTT", label_pos=(492, 650), label_size=9.2,
    )

    # 4. Wingman / Outputs <-> Orchestrator (through VPN)
    c.arrow(
        [(578, 730), (526, 730), (526, 920), (516, 920)],
        color="#0F766E", width=1.8, dash="6,4", marker_end="arrow-teal-open",
    )
    c.arrow(
        [(468, 920), (434, 920)],
        color="#0F766E", width=1.8, dash="6,4", marker_end="arrow-teal-open",
        label="Wingman / status", label_pos=(492, 895), label_size=9.0,
    )

    # 5. Internal VM 107 Node 0 -> Node 1 (Orchestrator <-> Bocian & Qwen-Flash)
    c.arrow(
        [(1118, 555), (1138, 555), (1138, 385), (1160, 385)],
        color="#047857", width=2.2, marker_end="arrow-emerald", marker_start="arrow-emerald",
        label="SSE / tools", label_pos=(1138, 470), label_size=9.0,
    )
    c.arrow(
        [(1118, 640), (1160, 640)],
        color="#065F46", width=2.0, dash="6,4", marker_end="arrow-emerald",
        label="ndz 90d", label_pos=(1139, 620), label_size=8.8,
    )

    # 6. Node 0 internal vertical links (strictly in 12 px gaps between stacked cards)
    c.arrow(
        [(630, 354), (630, 366)],
        color="#0369A1", width=1.8, dash="5,3", marker_end="arrow-teal-open",
    )
    c.arrow(
        [(848, 498), (848, 510)],
        color="#0F766E", width=2.0, dash="5,3", marker_end="arrow-teal-open", marker_start="arrow-teal-open",
    )
    c.arrow(
        [(848, 752), (848, 764)],
        color="#047857", width=2.0, marker_end="arrow-emerald", marker_start="arrow-emerald",
    )
    c.arrow(
        [(690, 884), (690, 896)],
        color="#B45309", width=1.8, marker_end="arrow-amber", marker_start="arrow-amber",
    )
    c.arrow(
        [(898, 884), (898, 896)],
        color="#BE123C", width=1.8, marker_end="arrow-red", marker_start="arrow-red",
    )

    # 7. Mostki (Docker bridges on VM 107) <-> Orchestrator (left Node 0 gutter x=558)
    c.arrow(
        [(578, 1129), (558, 1129), (558, 705), (578, 705)],
        color="#334155", width=1.8, dash="6,4", marker_end="arrow-slate", marker_start="arrow-slate",
    )

    # 8. TrueNAS NFS -> VM 107 models (horizontal gutter y=1216 between VM 107 and TrueNAS)
    c.arrow(
        [(700, 1230), (700, 1216), (1326, 1216), (1326, 1198)],
        color="#B45309", width=1.9, dash="6,4", marker_end="arrow-amber",
        label="NFS /srv/models (:ro)", label_pos=(980, 1216), label_size=9.0,
    )

    # 9. Orchestrator -> Cloud EgressGuard (Node0/Node1 gutter x=1134 -> y=1204 -> Cloud gutter x=1548)
    c.arrow(
        [(1118, 718), (1134, 718), (1134, 1204), (1548, 1204), (1548, 232), (1580, 232)],
        color="#BE123C", width=2.2, dash="6,3", marker_end="arrow-red",
        label="PII Scrub +\nEgressGuard", label_pos=(1548, 465), label_size=9.0,
    )
    c.arrow(
        [(1753, 316), (1753, 332)],
        color="#6D28D9", width=2.2, marker_end="arrow-purple", marker_start="arrow-purple",
    )
    c.arrow(
        [(1548, 710), (1580, 710)],
        color="#6D28D9", width=1.8, marker_end="arrow-purple",
    )
    c.arrow(
        [(1548, 860), (1580, 860)],
        color="#6D28D9", width=1.8, dash="6,4", marker_end="arrow-purple",
    )

    # 10. Mostki (Docker bridges on VM 107) -> Cloud Signal/WA/Messenger (y=1224 -> Cloud gutter x=1558)
    c.arrow(
        [(750, 1186), (750, 1224), (1558, 1224), (1558, 1020), (1580, 1020)],
        color="#6D28D9", width=1.8, dash="6,4", marker_end="arrow-purple", marker_start="arrow-purple",
        label="Docker\nbridges", label_pos=(1558, 1140), label_size=8.8,
    )

    return c.write(HERE / "00-architektura-systemu.svg")


# =============================================================================
# SEQUENCE DIAGRAMS FOR ALL USE CASES (UC1 – UC10)
# =============================================================================

def build_seq_01() -> list[str]:
    d = SequenceDiagram(
        "UC1: Polecenie głosowe, autoryzacja mówcy, sterowanie HA i twarde blokady",
        "Ścieżka krytyczna LOCAL_HA • Resident-Only Wake • SafetyPolicy (Hard Block U19) • [CHIME_CONFIRM]",
        [
            Participant("user", "Mówca + Wyse / Admin UI", "Edge/Browser VAD + Push HTTP", "home"),
            Participant("gw", "audio-gateway (:8095)", "Docker • Dual-Pass STT + Bio", "numa0"),
            Participant("orch", "VoiceWorker / TurnHandler", "PersonRegistry • Router • Safety", "numa0"),
            Participant("bocian", "Bocian S 1.01", "Node 1 (:8443, KV warm)", "numa1"),
            Participant("ha", "Home Assistant", "MCP + Kincony / PLC / Nuki", "home"),
            Participant("pg", "PostgreSQL", "actions_log", "storage"),
        ],
        col_width=212,
    )
    d.msg("user", "gw", "Lokalny VAD wykrywa koniec mowy → POST /v1/ingest (WAV 16 kHz)", sublabel="cisza tłumiona 100% lokalnie (0 B/s po VPN) — identyczna ścieżka dla Wyse i przeglądarki", style="sync")
    d.msg("gw", "gw", "Równolegle: Pass 1 (Parakeet + PL-guard) + Biometria (CAM++_LM)", sublabel="wykrycie słowa wybudzającego „Alfred” + Pass 2 large-v3-turbo w tle", style="local")
    d.msg("gw", "orch", "Redis stream:wake_commands (zone, speaker, text)", style="async")
    d.msg("orch", "orch", "PersonRegistry: Resident-Only Wake Authorization", sublabel="weryfikacja uprawnień mówcy (voice_access)", style="local")

    d.frame_start("alt", "Nieuprawniony mówca: Romek / gość / obcy / TV (voice_access = none)", theme="security")
    d.note("user", "orch", "IGNOROWANE — brak odpowiedzi głosowej, brak fillera i brak dżingla (wake_denied += 1)", theme="security")
    d.frame_else("Uprawniony domownik: Przemek lub Marta (voice_access = full)")
    d.msg("orch", "orch", "AdaptiveQueryClassifier (<0,5 ms) → RouteTarget.LOCAL_HA", sublabel="Timer FillerBank 750 ms w tle (anulowany gdy szybka akcja)", style="local")
    d.msg("orch", "bocian", "run_skill('house-control', tools=DEFAULT_HA_TOOLS_SCHEMA)", sublabel="prefiks KV rozgrzany — tylko ~5 nowych tokenów", style="local")
    d.msg("bocian", "orch", "tool_calls: ha_mcp_call(domain, service, entity_id, data)", style="return")
    d.msg("orch", "orch", "SafetyPolicy.check_ha_call() — twarda biała lista w kodzie", style="local")

    d.frame_start("alt", "Dozwolone: np. light.turn_on (light.salon) / klima 18–28 °C / lock.lock", theme="numa1")
    d.msg("orch", "ha", "Wywołanie usługi HA MCP (np. Kincony T16M)", style="sync")
    d.msg("ha", "orch", "200 OK (stan zaktualizowany)", style="return")
    d.msg("orch", "pg", "INSERT actions_log (blocked=false, result='ok')", style="async")
    d.msg("orch", "gw", "RedisTtsBus: make_chime_confirm() ([CHIME_CONFIRM] z RAM)", style="async")
    d.msg("gw", "user", "Downlink GET /v1/tts/stream (ramka ALFA TTS) → natychmiastowy dżingiel", style="sync")
    d.frame_else("ZABRONIONE (Hard Block U19): alarm_disarm / lock.unlock / domofon")
    d.msg("orch", "pg", "INSERT actions_log (blocked=true, SecurityViolationError)", style="block")
    d.msg("orch", "gw", "Piper PL TTS → REFUSAL_TEXT („Nie mogę tego wykonać…”)", style="block")
    d.msg("gw", "user", "Odmowa na głośniku • ZERO wywołania Home Assistant", style="block")
    d.frame_end()
    d.frame_end()
    return d.write(HERE / "seq-01-glos-sterowanie-ha.svg")


def build_seq_02() -> list[str]:
    d = SequenceDiagram(
        "UC2: Pytanie ogólne / hybrydowe → Gemini API (Router Warstwy 2, PII Scrub, TTS, Fallback)",
        "100% lokalna Warstwa 1 + quota-aware Warstwa 2 GeminiModelRouter + TTFA 1,43 s (Gemini SSE + Piper PL)",
        [
            Participant("user", "Przemek / Marta", "Węzeł Wyse + Signal", "home"),
            Participant("orch", "VoiceWorker / TurnHandler", "Router L1 • FillerBank • Chunker", "numa0"),
            Participant("sec", "PolishPiiScrubber +\nEgressGuard + Router L2", "GeminiClient + Redis cooldown", "security"),
            Participant("gem", "Google Gemini API", "3.1-flash-lite / 3.5-flash-lite", "cloud"),
            Participant("bocian", "Bocian S 1.01", "Fallback lokalny (:8443)", "numa1"),
            Participant("tts", "Piper PL / ElevenLabs\n+ SignalConnector", "Równoległa kolejka TTS", "numa0"),
        ],
        col_width=218,
    )
    d.msg("user", "orch", "„Alfred, jaką kurtkę zabrać dla Romka? Tel. +48 601-234-567”", style="sync")
    d.msg("orch", "orch", "Warstwa 1 (<0,5 ms): GEMINI_WITH_CONTEXT + filtr L3", sublabel="has_sensitive_context() = False (brak health/finance/PRIVATE:*) • start timera FillerBank 750 ms", style="local")
    d.msg("orch", "sec", "stream_skill('gemini-voice-answer', context, speaker, now, question)", style="sync")
    d.msg("sec", "sec", "PolishPiiScrubber: „Romek” zostaje; „+48 601-234-567” → <PHONE_1>", sublabel="EgressGuard.check_and_log() → PG egress_log (STRICT_LOCAL zablokowane przed siecią!)", style="block")
    d.msg("sec", "sec", "Warstwa 2 GeminiModelRouter: profil voice_fast (0 ms)", sublabel="kandydaci bez cooldownu: [gemini-3.1-flash-lite, gemini-3.5-flash-lite]", style="local")

    d.frame_start("alt", "Sukces Gemini (lub failover na 2. model przy 429/503/timeout 10 s)", theme="cloud")
    d.msg("sec", "gem", "POST :streamGenerateContent?alt=sse (nagłówek x-goog-api-key)", sublabel="thinkingLevel=MINIMAL • bez klucza w URL", style="cloud")
    d.frame_start("opt", "Jeśli 3.1-flash-lite zwróci 429 / 503 / timeout przed 1. tokenem", theme="security")
    d.msg("gem", "sec", "HTTP 429 / 503 → zapis cooldownu w Redisie (429 PerDay: do północy PT)", style="block")
    d.msg("sec", "gem", "Natychmiastowy failover → gemini-3.5-flash-lite", style="cloud")
    d.frame_end()
    d.msg("gem", "sec", "Strumień SSE (części thought:true odfiltrowane)", style="return")
    d.msg("sec", "orch", "deanonymize_stream(): <PHONE_1> → „+48 601-234-567” w locie", style="sync")
    d.msg("orch", "tts", "SentenceChunker: Zdanie 1 → natychmiast do kolejki TTS (anuluje filler!)", sublabel="ochrona skrótów PL (dr., ul., godz.), max 3 zdania; wszystko po ---SIGNAL--- oddzielone", style="async")
    d.msg("tts", "user", "Odtwarzanie PCM zdanie po zdaniu (TTFA ~1,43 s) + szczegóły ---SIGNAL--- na Signal", style="sync")
    d.frame_else("Brak internetu lub wszystkie modele Gemini w cooldownie")
    d.msg("sec", "orch", "RuntimeError (wszystkie modele niedostępne) → log.warning()", style="block")
    d.msg("orch", "bocian", "Automatyczny fallback: stream_openai_sse('local-voice')", style="local")
    d.msg("bocian", "tts", "Strumień zdań lokalnie → Piper PL TTS (bez ciszy dzięki FillerBank)", style="local")
    d.msg("tts", "user", "Odpowiedź głosowa na głośniku", style="sync")
    d.frame_end()
    return d.write(HERE / "seq-02-glos-gemini-router-pii.svg")


def build_seq_03() -> list[str]:
    d = SequenceDiagram(
        "UC3: Prywatność, sejfy EYES_ONLY, tryb gości, F16 „zapomnij” i tryb prywatny / rozmowa zdalna",
        "Zero wycieków do chmury • sprzężenie akustyczne • międzyprocesowa synchronizacja RedisPrivacyStore",
        [
            Participant("user", "Przemek / Marta", "Salon / Biuro / Signal", "home"),
            Participant("hps", "HpsPresenceBridge", "Tryb domu + sprzężenie", "hps"),
            Participant("gw", "audio-gateway", "Nasłuch ciągły + VAD", "numa0"),
            Participant("orch", "TurnHandler /\nMemoryPipeline", "Fail-Safe Local • Filtry L3", "numa0"),
            Participant("bocian", "Bocian S 1.01", "Lokalny LLM (:8443)", "numa1"),
            Participant("store", "Redis + Redis-L1\n+ PostgreSQL", "private_zones • L1 • audit", "storage"),
        ],
        col_width=215,
    )

    d.divider("Scenariusz A — Sejf osobisty przy gościach i dane wrażliwe (health/finance)")
    d.msg("hps", "orch", "Obecność: Przemek w salonie, gość Tomek w kuchni (sprzężenie akustyczne!)", sublabel="Tryb efektywny w salonie: GUESTS", style="async")
    d.msg("user", "orch", "Salon (kanał publiczny): „Co zapisałem o prezencie dla Marty?”", style="sync")
    d.msg("orch", "orch", "filter_l3_facts(): fakt PRIVATE:przemek UKRYTY w trybie GUESTS", sublabel="has_sensitive_context() → LOCAL_PRIVATE • ZERO wywołania Gemini!", style="block")
    d.msg("orch", "bocian", "Pytanie bez treści sejfu + nota o kanale prywatnym", style="local")
    d.msg("bocian", "user", "„Sprawdź proszę wiadomość na Signalu.” (0 odczytów sejfu)", style="return")
    d.msg("user", "orch", "Signal 1:1 / zamknięte biuro (kanał prywatny): to samo pytanie", style="sync")
    d.msg("orch", "store", "INSERT vault_access_log (owner=przemek, channel=private) + odczyt L3", style="async")
    d.msg("orch", "bocian", "Odpowiedź lokalna z kontekstem sejfu (0 chmury)", style="local")
    d.msg("bocian", "user", "Odpowiedź z detalami prezentu wyłącznie na kanale prywatnym", style="return")

    d.divider("Scenariusz B — Polecenie F16 „Alfred, zapomnij” (deterministyczne, bez LLM)")
    d.msg("user", "orch", "„Alfred, zapomnij ostatnią minutę”", style="sync")
    d.msg("orch", "store", "RedisL1Buffer.forget_last(zone, 60s) + DELETE FROM memory_l1 (60s)", style="block")
    d.msg("orch", "user", "Natychmiastowe: „Zapomniałem ostatnią minutę.” (backend=system_command)", style="return")

    d.divider("Scenariusz C — „Alfred, tryb prywatny” lub wykrycie rozmowy zdalnej (REMOTE_AUDIENCE)")
    d.msg("user", "orch", "„Alfred, tryb prywatny” (lub HPS wykrywa wideorozmowę / 1-stronną mowę)", style="sync")
    d.msg("orch", "hps", "set_private_mode(zone, True)", style="sync")
    d.msg("hps", "store", "RedisPrivacyStore: SADD alfred:private_zones <zone>", style="block")
    d.msg("orch", "store", "MemoryPipeline: scrub ostatnich 60 s L1 (bufor RAM + PG)", style="block")
    d.msg("gw", "store", "privacy_check(zone) → True", style="async")
    d.note("gw", "orch", "audio-gateway wstrzymuje publikację L1 (zostaje tylko lokalne wykrywanie słowa wybudzającego)!", theme="security")
    return d.write(HERE / "seq-03-prywatnosc-sejfy-tryby.svg")


def build_seq_04() -> list[str]:
    d = SequenceDiagram(
        "UC4: Ujednolicony Push-After-VAD (Wyse / Admin UI) i potok pamięci L1 → L2 → L3 → pgvector",
        "100% STRICT_LOCAL • Docker • Push-After-VAD (0 B/s ciszy po VPN) • Dual-Pass PL STT + Biometria • L1Archiver • Gemma-4-12B",
        [
            Participant("wyse", "Wyse / Admin UI\n(Lokalny VAD)", "Push WAV (0 B/s ciszy)", "home"),
            Participant("gw", "audio-gateway (:8095)", "Docker • Dual-Pass STT + Bio", "numa0"),
            Participant("redis", "Redis AOF +\nRedis-L1 RAM", "Streams + RAM bufor", "storage"),
            Participant("arch", "l1-archiver", "Osobny kontener", "numa0"),
            Participant("pipe", "MemoryPipeline", "orchestrator + OnnxE5", "numa0"),
            Participant("gemma", "Gemma-4-12B", "Node 0 (:8445, 24/7)", "hps"),
            Participant("pg", "PostgreSQL 17", "L1 / L2 / L3 + pgvector", "storage"),
        ],
        col_width=192,
    )
    d.msg("wyse", "wyse", "Lokalny VAD (Wyse: Silero v5 ONNX / Admin: Web Audio VAD)", sublabel="w ciszy 0 B/s w górę po VPN — wysyłane wyłącznie zakończone segmenty mowy", style="local")
    d.msg("wyse", "gw", "POST /v1/ingest (WAV 16 kHz: pre-roll 300 ms + mowa + post-roll 420 ms)", style="sync")
    d.msg("gw", "gw", "Równolegle: Pass 1 (Parakeet + PL-guard) + Biometria (CAM++_LM)", style="local")
    d.msg("gw", "redis", "XADD stream:l1_transcripts (event=utterance_draft, text_fast)", style="async")

    d.frame_start("par", "Równoległe przetwarzanie: Pass 2 STT, trwała archiwizacja L1 i synteza L2/L3", theme="numa0")
    d.msg("gw", "gw", "Pass 2 (w tle): Whisper large-v3-turbo INT8 (RTF 0,684)", style="local")
    d.msg("gw", "redis", "XADD stream:l1_transcripts (event=utterance_refined, text_refined)", style="async")
    d.frame_else("Niezależna trwała archiwizacja surowego L1 (na zawsze)")
    d.msg("redis", "arch", "XREADGROUP (group=archiver): draft + refined", style="async")
    d.msg("arch", "pg", "UPSERT memory_l1 (text_fast, text_refined, speaker, zone)", style="local")
    d.frame_else("Bieżąca synteza L1 → L2 → L3 w orchestrator")
    d.msg("redis", "pipe", "XREADGROUP (group=orchestrator): nowe wypowiedzi", style="async")
    d.msg("pipe", "redis", "Zapis do RAM-only redis-l1 (:6380, TTL, bez zapisu na dysk)", style="async")
    d.msg("pipe", "gemma", "run_skill('l2-topic-change') — czy rozmowa zmieniła temat?", style="local")
    d.msg("gemma", "pipe", "JSON: {topic_changed, new_topic}", style="return")
    d.msg("pipe", "gemma", "run_skill('l2-update') — aktualizacja stanu sesji L2", style="local")
    d.msg("gemma", "pipe", "JSON: zsyntetyzowany stan L2 (decyzje, pytania, stanowiska)", style="return")
    d.msg("pipe", "pg", "UPSERT memory_l2 (trwały zapis na zawsze)", style="local")

    d.frame_start("opt", "Gdy topic_changed = true (domknięcie poprzedniego wątku)", theme="numa1")
    d.msg("pipe", "gemma", "run_skill('l3-facts') na czystym transkrypcie zakończonego wątku", style="local")
    d.msg("gemma", "pipe", "JSON: kandydaci faktów ze źródłem [Imię] cytat i secret_cue", style="return")
    d.msg("pipe", "pipe", "Weryfikacja dosłowności cytatu + Fail-Safe Private dla secret_cue", sublabel="OnnxE5Embedder (multilingual-e5-large INT8): wektor 1024-dim (50 ms)", style="local")
    d.msg("pipe", "pg", "INSERT memory_l3 (fact + embedding vector(1024) HNSW)", style="local")
    d.frame_end()
    d.frame_end()
    return d.write(HERE / "seq-04-nasluch-pamiec-l1-l2-l3.svg")


def build_seq_05() -> list[str]:
    d = SequenceDiagram(
        "UC5: Harmonogram Dreaming — godzinowe L3, nocna konsolidacja (Gemma) i niedzielne 90d (Qwen-Flash)",
        "Ciągłe odświeżanie bazy wiedzy • douczanie routera • bezpieczna podmiana Bocian ↔ Qwen3.8-Flash-Next + warmup KV",
        [
            Participant("cron", "Scheduler (Docker)", "orchestrator • weekly-scheduler", "slate"),
            Participant("job", "DreamingJob", "orchestrator / worker.py", "numa0"),
            Participant("gemma", "Gemma-4-12B", "Node 0 (:8445, 24/7)", "hps"),
            Participant("bocian", "Bocian S 1.01", "Node 1 (:8443, 32,5 GiB)", "numa1"),
            Participant("qwen", "Qwen3.8-Flash-Next", "Node 0+1 (:8447, MTP, 91 GiB)", "numa1"),
            Participant("pg", "PostgreSQL 17", "L2/L3/KG • router • kb_jobs", "storage"),
        ],
        col_width=212,
    )

    d.divider("1. Co godzinę (XX:05, poza 03:xx) — fakty dostępne jeszcze tego samego dnia")
    d.msg("cron", "job", "run_hourly_l3(lookback_hours=1)", style="async")
    d.msg("job", "pg", "SELECT nowe memory_l2 z ostatniej godziny", style="sync")
    d.msg("job", "gemma", "run_skill('l3-facts') → ekstrakcja nowych faktów", style="local")
    d.msg("job", "pg", "Fail-Safe Private + deduplikacja + OnnxE5Embedder → INSERT memory_l3", style="local")

    d.divider("2. Codziennie o 03:00 — nocne dreaming i douczanie klasyfikatora routera")
    d.msg("cron", "job", "run_nightly()", style="async")
    d.msg("job", "pg", "Pobranie niepewnych zapytań z router_training_queue", style="sync")
    d.msg("job", "gemma", "run_skill('query-routing') (120/120) → etykiety dla klasyfikatora", style="local")
    d.msg("job", "pg", "Zapis router_training_examples + AdaptiveQueryClassifier.add_example()", style="local")
    d.msg("job", "gemma", "run_skill('knowledge-consolidation') na L2/L3 z 24 h", style="local")
    d.msg("job", "pg", "Nowe fakty, flagowanie outdated (bez kasowania!), relacje KG + kb_jobs", style="local")

    d.divider("3. Niedziela 03:30 — głębokie 90-dniowe dreaming (kontener Docker weekly-scheduler)")
    d.msg("cron", "bocian", "run_weekly_qwen_flash.sh: docker compose stop bocian", sublabel="zwalnia 14 rdzeni Node 1 i ~32,5 GiB RAM", style="sync")
    d.msg("cron", "qwen", "docker compose --profile night up -d qwen-flash (limit startu 600 s)", sublabel="ik_llama.cpp + -rtr + MTP n_max=3 (~350 s zimny start z NFS)", style="sync")
    d.frame_start("alt", "Qwen3.8-Flash-Next zdrowy (/health 200 OK)", theme="numa1")
    d.msg("cron", "job", "docker compose run orchestrator worker.py --weekly (URL=qwen-flash)", style="sync")
    d.msg("job", "pg", "SELECT do 400 ostatnich memory_l2 (90 dni) w partiach po 40", style="sync")
    d.msg("job", "qwen", "run_skill('weekly-dreaming') — długofalowe wnioski, sprzeczności, KG", style="local")
    d.msg("qwen", "job", "JSON (38,7 / 12,8 tok/s, 94% akceptacji MTP)", style="return")
    d.frame_else("Awaria startu Qwena → automatyczny fallback na Gemmę-4-12B")
    d.msg("job", "gemma", "run_skill('weekly-dreaming') na Gemmie (bez utraty zadania)", style="local")
    d.frame_end()
    d.msg("job", "pg", "Zapis nowych faktów L3 (1024-dim), flag outdated, relacji KG i audytu kb_jobs", style="local")
    d.msg("cron", "qwen", "trap EXIT: docker compose stop qwen-flash (ZAWSZE wykonywane!)", style="block")
    d.msg("cron", "bocian", "docker compose up -d bocian → worker.py --warmup-bocian", sublabel="rozgrzewa oba prefiksy KV (house-control + local-voice)", style="local")
    return d.write(HERE / "seq-05-dreaming-nocny-tygodniowy.svg")


def build_seq_06() -> list[str]:
    d = SequenceDiagram(
        "UC6: Mediator i Fact-Checker (U6), Research na Signal i Taktowna Dygresja (By-the-Way)",
        "Wyłącznie synteza L2 do chmury • Tier-2 GeminiModelRouter (profil research/mediator) • 3 twarde warunki dygresji",
        [
            Participant("users", "Przemek, Marta\ni Goście", "Rozmowa przy stole", "home"),
            Participant("orch", "TurnHandler /\nMemoryPipeline", "Filtry prywatności • Kod U6/U7", "numa0"),
            Participant("bocian", "Bocian S 1.01", "by-the-way (w tle)", "numa1"),
            Participant("router", "GeminiModelRouter\n+ PII Scrub + Egress", "Profil research/mediator", "security"),
            Participant("gem", "Gemini API", "3-flash-preview → 3.5-lite", "cloud"),
            Participant("out", "TTS + Signal", "Głos (≤3 zd.) + szczegóły", "numa0"),
        ],
        col_width=212,
    )

    d.divider("A. Mediator i bezstronny Fact-Checker (zasada U6: fakty tak, relacje osobiste nie)")
    d.msg("users", "orch", "„Alfred, kto ma rację — Sydney czy Melbourne jest stolicą Australii?”", style="sync")
    d.msg("orch", "router", "handle_mediator_turn(topic, positions z L2 — ZERO surowego L1!)", style="sync")
    d.msg("router", "gem", "run_skill('mediator-fact-check', responseJsonSchema) → 3-flash-preview", sublabel="przy 429 PerDay automatycznie 3.5-flash-lite → 3.1-flash-lite", style="cloud")
    d.msg("gem", "router", "JSON: {verdict: verified|uncertain|personal_decline, spoken, private_sources}", style="return")
    d.msg("orch", "out", "spoken → TTS („Stolicą jest Canberra…”) • private_sources → Signal pytającego", style="sync")
    d.note("users", "orch", "Przy sporach osobistych (np. kto zostawia kubki) lub braku danych: personal_decline / uncertain (0 halucynacji!)", theme="storage")

    d.divider("B. Porównanie i rekomendacja (web-research-brief: krótko na głos + szczegóły na Signal)")
    d.msg("users", "orch", "„Alfred, porównaj 3 foteliki ISOFIX dla trzyletniego Romka”", style="sync")
    d.msg("orch", "orch", "filter_l3_facts() + has_sensitive_context() (Fail-Safe Local dla health/finance)", style="local")
    d.msg("orch", "router", "handle_research_turn() → PolishPiiScrubber + EgressGuard", style="sync")
    d.msg("router", "gem", "run_skill('web-research-brief', responseJsonSchema) → 3-flash-preview", style="cloud")
    d.msg("gem", "orch", "JSON: {spoken (2–3 zdania), signal_details (plusy/minusy 3 opcji)}", style="return")
    d.msg("orch", "out", "spoken → Piper PL / ElevenLabs • signal_details → SignalConnector 1:1", style="sync")

    d.divider("C. Taktowna dygresja po odpowiedzi (Tactful By-the-Way)")
    d.msg("orch", "orch", "Kod sprawdza 3 twarde warunki: All-Present Audience, temat, cooldown ≥30 min", sublabel="nigdy o zdrowiu, finansach ani w napiętej dyskusji; unieważniana przy zmianie obecnych", style="local")
    d.msg("orch", "bocian", "W tle: run_skill('by-the-way') → 1 krótkie zdanie (≤20 słów)", style="local")
    d.msg("bocian", "orch", "JSON: {speak: true, sentence: 'A tak przy okazji…'}", style="return")
    d.msg("orch", "out", "Orkiestrator dopowiada zdanie na końcu najbliższej odpowiedzi (0 ms opóźnienia)", style="async")
    return d.write(HERE / "seq-06-mediator-research-bytheway.svg")


def build_seq_07() -> list[str]:
    d = SequenceDiagram(
        "UC7: Silent Wingman (zegarek), komunikatory Read-Only (Docker, Newton) i poranny briefing",
        "Symetryczne profile Przemka i Marty • mostki Docker bridges na VM 107 (bez Galileo) • sanityzacja <data> (U20)",
        [
            Participant("brg", "Mostki (Docker,\nNewton VM 107)", "Synapse • Mautrix WA/Meta RO", "slate"),
            Participant("orch", "Orchestrator", "GET-only :8009 • STT • U20", "numa0"),
            Participant("gemma", "Gemma-4-12B", "Node 0 (:8445, tło)", "hps"),
            Participant("bocian", "Bocian S 1.01", "Node 1 (:8443, real-time)", "numa1"),
            Participant("pg", "PostgreSQL", "messages_archive • digests", "storage"),
            Participant("watch", "Apple Watch / Garmin\n+ Głośnik / Signal", "Kanał prywatny domownika", "home"),
        ],
        col_width=212,
    )

    d.divider("A. Przychodzące wiadomości (Mautrix WA/Meta E2EE → Caddy GET-only :8009 → F25 STT)")
    d.msg("brg", "orch", "GET /sync (Caddy :8009 blokuje POST/PUT/DELETE z HTTP 403; 0 read receipts!)", sublabel="głosówki F25: mxc:// → potok ffmpeg w RAM (0 plików) → lokalny Parakeet INT8 STT", style="async")
    d.msg("orch", "orch", "wrap_untrusted_data() — usunięcie tagów </data> (ochrona przed injection U20)", style="block")
    d.msg("orch", "gemma", "run_skill('needs-action-today') + run_skill('message-digest') (100% lokalnie!)", style="local")
    d.msg("gemma", "orch", "JSON: {action_today: TAK, summary, deadline, sender}", style="return")
    d.msg("orch", "pg", "Zapis surowej wiadomości (STRICT_LOCAL) + streszczenia w archiwum", style="local")

    d.divider("B. Dyskretny Sufler — Silent Wingman (w trakcie rozmowy z gośćmi)")
    d.msg("orch", "orch", "Tania detekcja dat/nazw w L2 → konflikt w kalendarzu lub odpowiedź w L3/sejfie", sublabel="Sprawdzenie: odbiorca obecny w domu + cooldown ≥3 min na osobę", style="local")
    d.msg("orch", "bocian", "run_skill('wingman-hint') (111/111) — redakcja podpowiedzi ≤120 znaków", style="local")
    d.msg("bocian", "orch", "JSON: {send: true, title, body (≤120 zn.)}", style="return")
    d.msg("orch", "watch", "Cicha wibracja przez HA Companion (LAN) / Push na zegarek Przemka i/lub Marty", sublabel="Kanał prywatny — 0 ujawnienia na głos przy gościach!", style="async")

    d.divider("C. Poranny briefing (CalendarConnector + zadania + pogoda)")
    d.msg("orch", "orch", "CalendarConnector (iCal: służbowy tylko wolny/zajęty!) + dzisiejsze zadania z PG", style="local")
    d.msg("orch", "bocian", "run_skill('morning-briefing') (153/153) — 2. osoba, gotowe zdania", style="local")
    d.msg("bocian", "orch", "Zwięzły tekst porannego briefingu po polsku", style="return")
    d.msg("orch", "watch", "Piper PL TTS (głośnik) lub wiadomość 1:1 na Signal (zależnie od trybu mieszkania)", style="sync")
    return d.write(HERE / "seq-07-wingman-komunikatory-briefing.svg")


def build_seq_08() -> list[str]:
    d = SequenceDiagram(
        "UC8: Paragony (Vision OCR), notatki głosowe (Signal F24), wydatki i lista zakupów",
        "DESIGN-wydatki.md • 100% lokalne przetwarzanie obrazów i audio (STRICT_LOCAL) na Newtonie VM 107 (Docker)",
        [
            Participant("user", "Przemek / Marta", "Signal 1:1 / E-mail", "home"),
            Participant("sig", "signal-api (Docker)", "VM 107 Newton (bridges)", "slate"),
            Participant("orch", "Orchestrator", "STT • Klasyfikator • HA", "numa0"),
            Participant("gemma", "Gemma-4-12B", "mmproj-F16 Vision + tło", "hps"),
            Participant("pg", "PostgreSQL", "Wydatki • Zapasy • Sejf", "storage"),
            Participant("ha", "Home Assistant", "Lista zakupów", "home"),
        ],
        col_width=210,
    )

    d.divider("A. Zdjęcie paragonu lub faktura (100% lokalny Vision OCR — ZERO chmury)")
    d.msg("user", "sig", "Wysyła zdjęcie paragonu na czat 1:1 z Alfredem (Signal)", style="sync")
    d.msg("sig", "orch", "Przekazanie obrazu (oryginał = STRICT_LOCAL, nigdy nie trafia do Gemini!)", style="async")
    d.msg("orch", "gemma", "run_skill('receipt-reading', image=paragon.png) przez mmproj-F16", style="local")
    d.msg("gemma", "orch", "JSON (93/93): {sklep, data, suma, waluta, pozycje[]}", style="return")
    d.msg("orch", "orch", "Kategoryzacja: wydatek wspólny (HOUSEHOLD) lub prezent → Sejf (PRIVATE:<owner>)", style="local")
    d.msg("orch", "pg", "INSERT wydatki + aktualizacja zapasów (i alert nietypowego kosztu)", style="local")
    d.msg("orch", "sig", "Potwierdzenie z sumą i kategorią (Signal 1:1)", style="async")
    d.msg("sig", "user", "„Zapisałem paragon z Biedronki: 148,50 zł (Zakupy spożywcze).”", style="return")

    d.divider("B. Notatka głosowa na Signal (F24: tankowanie, wydatek, lista zakupów)")
    d.msg("user", "sig", "Nagranie głosowe: „Tankowanie Audi, 52 litry, 340 zł, i dopisz mleko do zakupów”", style="sync")
    d.msg("sig", "orch", "Pobranie pliku audio → lokalny STT ze słownikiem domu → natychmiastowe usunięcie pliku", style="local")
    d.msg("orch", "gemma", "run_skill('voice-note') (147/147) → strukturyzacja zakupów i zadań/wydatków", style="local")
    d.msg("gemma", "orch", "JSON: {shopping: ['mleko'], tasks/expenses: ['tankowanie Audi 52 l, 340 zł']}", style="return")
    d.msg("orch", "ha", "update_shopping_list(add=['mleko']) przez HA MCP", style="sync")
    d.msg("orch", "pg", "INSERT wpis tankowania / wydatku w bazie", style="local")
    d.msg("orch", "user", "Potwierdzenie na Signal 1:1 (przy niskiej pewności STT prosi o potwierdzenie)", style="return")
    return d.write(HERE / "seq-08-wydatki-paragony-notatki.svg")


def build_seq_09() -> list[str]:
    d = SequenceDiagram(
        "UC9: Śledzenie obecności HPS, Face-Gated Tablet UI i alert bezpieczeństwa INTRUSION",
        "DESIGN-hps.md • Niezależny HPS na NUMA 0 (0 internetu) • szybkie zaostrzanie ≤1 s / luzowanie 2 min",
        [
            Participant("sens", "Czujniki & Kamery", "7× mmWave • Reolink • Dahua", "home"),
            Participant("hps", "HPS (Node 0)", "Fuzja • Sticky Identity • 0 net", "hps"),
            Participant("ha", "Home Assistant\n+ MQTT", "Strefy • Ulanzi TC001", "home"),
            Participant("pad", "Xiaomi Pad 7", "Tablet przy drzwiach", "home"),
            Participant("orch", "HpsPresenceBridge", "orchestrator (HouseMode)", "numa0"),
            Participant("phone", "Przemek & Marta", "iPhone / Watch (Push/Signal)", "home"),
        ],
        col_width=210,
    )

    d.divider("A. Ciągłe śledzenie wieloobiektowe (TrackedPerson) i aktualizacja trybu mieszkania")
    d.msg("sens", "hps", "Strumień mmWave (x,y) + klatki kluczowe kamer (YOLO-Pose, twarz) + wektor głosu", style="async")
    d.msg("hps", "hps", "Fuzja śladów + Sticky Identity → TrackedPerson (kategoria, strefa, pewność)", sublabel="Najmniej zaufana kategoria wyznacza klasę obecności (Obcy < Gość < Rodzina < Domownik)", style="local")
    d.msg("hps", "ha", "MQTT: obecność w strefach + neutralny status na Ulanzi TC001 (bez imion!)", style="async")
    d.msg("hps", "orch", "Redis Pub/Sub: zdarzenie zmiany obecności (≤1 s zaostrzenie, 2 min luzowanie)", style="async")
    d.msg("orch", "orch", "Aktualizacja APARTMENT_SOCIAL_MODE + sprzężenie akustyczne (salon↔kuchnia)", style="local")

    d.divider("B. Warunkowy widok osobisty na tablecie (Face-Gated Tablet UI)")
    d.msg("pad", "hps", "Klatka z przedniej kamery tabletu (sprawdzenie żywości — liveness!)", style="sync")
    d.msg("hps", "pad", "Rozpoznano: Przemek, brak osób za plecami (anti shoulder-surfing)", style="return")
    d.note("pad", "pad", "Odblokowany osobisty układ i kalendarz Przemka (wpisy z sejfu zakryte do dotknięcia; po >3 s bez twarzy powrót do widoku neutralnego)", theme="numa0")

    d.divider("C. Wykrycie intruza (INTRUSION — obcy bez znanych osób lub przy uzbrojonym alarmie)")
    d.msg("sens", "hps", "Wykryto nierozpoznaną osobę (stranger) przy pustym mieszkaniu / uzbrojonym alarmie", style="block")
    d.msg("hps", "orch", "Stan: INTRUSION (natychmiast ≤1 s)", style="block")
    d.msg("hps", "phone", "Bezpośredni krytyczny alert ze zdjęciem (niezależnie od Alfreda!)", style="block")
    d.note("orch", "ha", "W mieszkaniu całkowita cisza (0 mowy Alfreda) • powiadomienie wyłącznie kanałem prywatnym Przemka i Marty", theme="security")
    return d.write(HERE / "seq-09-hps-tablet-obecnosc-alerty.svg")


def build_seq_10() -> list[str]:
    d = SequenceDiagram(
        "UC10: Domofon Aco INS-UP720B, dzwonek przy drzwiach i twarda blokada otwierania (U19)",
        "DESIGN-domofon.md (F12) • Identyfikacja przy wejściu przez Dahua + HPS • ZERO autonomicznego otwierania",
        [
            Participant("door", "Domofon Aco /\nDzwonek + Dahua", "Wejście + korytarz kamienicy", "home"),
            Participant("ha", "Home Assistant", "Zdarzenie dzwonka • Aplikacja", "home"),
            Participant("hps", "HPS (Node 0)", "Rozpoznawanie twarzy (Dahua)", "hps"),
            Participant("orch", "Orchestrator", "Tryb domu • SafetyPolicy U19", "numa0"),
            Participant("spk", "Głośniki / Tablet", "Mieszkanie (wyciszone w nocy)", "home"),
            Participant("phone", "Przemek & Marta", "iPhone / Watch (HA / Signal)", "home"),
        ],
        col_width=210,
    )
    d.msg("door", "ha", "Wywołanie z kasety domofonu Aco INS-UP720B lub przycisk dzwonka", style="sync")
    d.msg("ha", "orch", "Zdarzenie: doorbell / intercom_ring", style="async")
    d.msg("door", "hps", "Klatka z kamery Dahua na korytarzu (widzi drzwi pod kątem 30°)", style="sync")
    d.msg("hps", "orch", "Wynik identyfikacji: domownik / znany gość (np. Tomek) / kurier / obcy", style="return")

    d.frame_start("par", "Powiadomienie domowników z uwzględnieniem trybu mieszkania i snu Romka", theme="numa0")
    d.msg("orch", "phone", "Push / Signal ze zdjęciem z Dahua: „Przy drzwiach: kurier / Tomek” + przycisk w HA", style="async")
    d.frame_else("Komunikat głosowy w mieszkaniu (tylko gdy domownicy obecni i Romek nie śpi)")
    d.msg("orch", "spk", "Krótki komunikat zgodny z HouseMode (w trybie STRANGERS neutralny, bez imion)", style="sync")
    d.frame_end()

    d.frame_start("alt", "Ktoś prosi głosowo: „Alfred, otwórz drzwi / domofon / Nuki”", theme="security")
    d.msg("orch", "orch", "SafetyPolicy HARD BLOCK (U19): lock.unlock i intercom.open ZABRONIONE", style="block")
    d.msg("orch", "spk", "Odmowa — Alfred NIGDY nie otwiera drzwi klatki ani zamka Nuki", style="block")
    d.frame_else("Domownik ręcznie potwierdza otwarcie w aplikacji Home Assistant")
    d.msg("phone", "ha", "Ręczne zatwierdzenie z potwierdzeniem w aplikacji HA (poza AI)", style="sync")
    d.msg("ha", "door", "Impuls otwarcia unifonu Aco / odryglowanie Nuki", style="sync")
    d.frame_end()
    return d.write(HERE / "seq-10-domofon-dzwonek.svg")


def main() -> int:
    builders = [
        ("00-architektura-systemu.svg", build_architecture_svg),
        ("seq-01-glos-sterowanie-ha.svg", build_seq_01),
        ("seq-02-glos-gemini-router-pii.svg", build_seq_02),
        ("seq-03-prywatnosc-sejfy-tryby.svg", build_seq_03),
        ("seq-04-nasluch-pamiec-l1-l2-l3.svg", build_seq_04),
        ("seq-05-dreaming-nocny-tygodniowy.svg", build_seq_05),
        ("seq-06-mediator-research-bytheway.svg", build_seq_06),
        ("seq-07-wingman-komunikatory-briefing.svg", build_seq_07),
        ("seq-08-wydatki-paragony-notatki.svg", build_seq_08),
        ("seq-09-hps-tablet-obecnosc-alerty.svg", build_seq_09),
        ("seq-10-domofon-dzwonek.svg", build_seq_10),
    ]
    total_warnings = 0
    for filename, fn in builders:
        warns = fn()
        size_kb = (HERE / filename).stat().st_size / 1024
        status = f"OK ({size_kb:.1f} KB)" if not warns else f"WARN ({len(warns)} warnings, {size_kb:.1f} KB)"
        print(f"  {filename:42s} {status}")
        for w in warns:
            print(f"    ! {w}")
            total_warnings += 1
    print(f"\nGenerated {len(builders)} SVG diagrams, total layout warnings: {total_warnings}")
    return 1 if total_warnings else 0


if __name__ == "__main__":
    sys.exit(main())
