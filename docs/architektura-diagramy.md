# Architektura systemu i diagramy sekwencji (SVG)

Komplet wektorowych schematów SVG opisujących pełną architekturę Alfreda (v2.106 — 100% Docker na Newtonie bez Galileo, mostki Signal + WhatsApp/Messenger Hard Read-Only przez Matrix/Mautrix + lokalny Edge VAD na Dell Wyse) oraz przebiegi sekwencji UML dla wszystkich przypadków użycia (*use cases*) ze specyfikacji [DESIGN.md](../DESIGN.md), [DESIGN-hps.md](../DESIGN-hps.md), [DESIGN-domofon.md](../DESIGN-domofon.md) oraz [DESIGN-wydatki.md](../DESIGN-wydatki.md).

Wszystkie pliki SVG są generowane deterministycznie przez [docs/diagrams/generate_diagrams.py](diagrams/generate_diagrams.py) (z automatyczną walidacją XML, kolizji kart/strzałek i przepełnień tekstu):

```bash
PYTHONDONTWRITEBYTECODE=1 python3 docs/diagrams/generate_diagrams.py
```

## Spis diagramów

| Diagram | Zakres | Plik SVG |
| :--- | :--- | :--- |
| **Architektura systemu** | Mieszkanie (Wyse w Dockerze + Edge VAD), VPN Site-to-Site, Newton VM 107 (100% Docker: NUMA 0 + NUMA 1, mostki `bridges`, `weekly-scheduler`), TrueNAS NFS, OPNsense (bez Galileo) i Chmura za `EgressGuard` | [00-architektura-systemu.svg](diagrams/00-architektura-systemu.svg) |
| **UC1** | Polecenie głosowe, autoryzacja mówcy (*Resident-Only Wake*), sterowanie Home Assistant i twarde blokady (`SafetyPolicy` + `[CHIME_CONFIRM]`) | [seq-01-glos-sterowanie-ha.svg](diagrams/seq-01-glos-sterowanie-ha.svg) |
| **UC2** | Pytanie ogólne / hybrydowe → Gemini API (Warstwa 1 + Warstwa 2 `GeminiModelRouter` + `PolishPiiScrubber` + streaming TTS + `---SIGNAL---` + fallback Bocian) | [seq-02-glos-gemini-router-pii.svg](diagrams/seq-02-glos-gemini-router-pii.svg) |
| **UC3** | Prywatność, sejfy `EYES_ONLY`, tryb `GUESTS` ze sprzężeniem akustycznym, F16 *„zapomnij”*, tryb prywatny i rozmowa zdalna (`REMOTE_AUDIENCE`) | [seq-03-prywatnosc-sejfy-tryby.svg](diagrams/seq-03-prywatnosc-sejfy-tryby.svg) |
| **UC4** | Ciągły nasłuch w tle (Wyse Edge VAD: 0 ciszy po VPN) i potok pamięci L1 → L2 → L3 → `pgvector` (Dual-Pass PL STT + `L1Archiver` + Gemma-4-12B + `OnnxE5Embedder`) | [seq-04-nasluch-pamiec-l1-l2-l3.svg](diagrams/seq-04-nasluch-pamiec-l1-l2-l3.svg) |
| **UC5** | Harmonogram *Dreaming*: godzinowe L3 (`XX:05`), nocna konsolidacja i douczanie routera (Gemma `03:00`) oraz niedzielne 90-dniowe *dreaming* (kontener `weekly-scheduler` + Qwen3.8-Flash-Next + swap Bociana) | [seq-05-dreaming-nocny-tygodniowy.svg](diagrams/seq-05-dreaming-nocny-tygodniowy.svg) |
| **UC6** | Mediator i Fact-Checker (U6), zestawienia i rekomendacje na Signal (`web-research-brief`) oraz taktowna dygresja (*Tactful By-the-Way*) | [seq-06-mediator-research-bytheway.svg](diagrams/seq-06-mediator-research-bytheway.svg) |
| **UC7** | Dyskretny Sufler (*Silent Wingman* na Apple Watch / Garmin), komunikatory Read-Only (kontenery Docker `bridges` na Newtonie: Signal / WhatsApp / Messenger) i poranny briefing | [seq-07-wingman-komunikatory-briefing.svg](diagrams/seq-07-wingman-komunikatory-briefing.svg) |
| **UC8** | Paragony (lokalny Vision OCR na Gemmie), notatki głosowe na Signal (F24), wydatki, sejfy prezentów i lista zakupów | [seq-08-wydatki-paragony-notatki.svg](diagrams/seq-08-wydatki-paragony-notatki.svg) |
| **UC9** | Niezależny system śledzenia HPS, warunkowy widok osobisty na tablecie (*Face-Gated Tablet UI*) i alert bezpieczeństwa `INTRUSION` | [seq-09-hps-tablet-obecnosc-alerty.svg](diagrams/seq-09-hps-tablet-obecnosc-alerty.svg) |
| **UC10** | Domofon Aco INS-UP720B, przycisk dzwonka, identyfikacja przez kamerę Dahua i twarda blokada otwierania przez AI (U19) | [seq-10-domofon-dzwonek.svg](diagrams/seq-10-domofon-dzwonek.svg) |

---

## Architektura całego systemu

Pełny widok komponentów, sieci, granic bezpieczeństwa (`STRICT_LOCAL`), przydziału rdzeni NUMA na Newtonie oraz kontenerów Dockera i chmury:

![Architektura systemu Alfred](diagrams/00-architektura-systemu.svg)

---

## Diagramy sekwencji przypadków użycia (UC1 – UC10)

### UC1: Polecenie głosowe, autoryzacja mówcy, sterowanie HA i twarde blokady

Weryfikacja uprawnień mówcy (*Resident-Only Wake*), klasyfikacja `< 0,5 ms` (`LOCAL_HA`), wywołanie `house-control` na rozgrzanym Bocianie, twarda biała lista `SafetyPolicy` (dozwolone → HA MCP + dżingiel `[CHIME_CONFIRM]`, zabronione jak `alarm_disarm`/`lock.unlock` → odmowa i wpis `blocked=true` w `actions_log`).

![UC1: Polecenie głosowe i sterowanie HA](diagrams/seq-01-glos-sterowanie-ha.svg)

### UC2: Pytanie ogólne / hybrydowe → Gemini API (Router Warstwy 2, PII Scrub, TTS, Fallback)

Przebieg przez lokalną Warstwę 1 (`AdaptiveQueryClassifier` + `has_sensitive_context`), odwracalną pseudonimizację twardych PII (`PolishPiiScrubber` z zachowaniem naturalnych imion), bramę `EgressGuard`, quota-aware Warstwę 2 `GeminiModelRouter` (z circuit breakerem 429/503/PerDay w Redisie), strumieniowy `SentenceChunker` → równoległy Piper PL / ElevenLabs (TTFA ~1,43 s), podział `---SIGNAL---` i płynny fallback na lokalnego Bociana.

![UC2: Pytanie ogólne i hybrydowe przez Gemini API](diagrams/seq-02-glos-gemini-router-pii.svg)

### UC3: Prywatność, sejfy `EYES_ONLY`, tryb gości, F16 „zapomnij” i tryb prywatny / rozmowa zdalna

Trzy krytyczne scenariusze prywatności: (A) blokada sejfu osobistego w salonie sprzężonym akustycznie z kuchnią przy gościach (`GUESTS`) przy jednoczesnym audytowanym dostępie na kanale prywatnym; (B) deterministyczne F16 *„Alfred, zapomnij”* czyszczące RAM `redis-l1` i `PostgreSQL memory_l1`; (C) międzyprocesowa synchronizacja `RedisPrivacyStore` wstrzymująca ciągły nasłuch w `audio-gateway` podczas trybu prywatnego lub rozmowy zdalnej (`REMOTE_AUDIENCE`).

![UC3: Prywatność, sejfy, F16 zapomnij i tryb prywatny](diagrams/seq-03-prywatnosc-sejfy-tryby.svg)

### UC4: Ciągły nasłuch w tle (Wyse Edge VAD) i potok pamięci L1 → L2 → L3 → `pgvector`

Praca ciągła w 100% lokalnie (`STRICT_LOCAL`) i w Dockerze: na Dell Wyse lokalny **Edge VAD** (Silero VAD v5 / Energy VAD) filtruje ciszę (0 ramek PCM po VPN, tylko 20 B `FRAME_HEARTBEAT` co 5 s) i przesyła wyłącznie mowę + 300 ms `pre-roll` + `FRAME_SPEECH_END`; na Newtonie dwuprzebiegowy polski STT (`Parakeet INT8` + `Whisper large-v3-turbo`), niezależna archiwizacja surowego L1 (`l1-archiver`), synteza L2 i ekstrakcja faktów L3 na Gemmie-4-12B z weryfikacją cytatów, `Fail-Safe Private` i indeksacją 1024-wymiarowym lokalnym `OnnxE5Embedder` w `pgvector`.

![UC4: Ciągły nasłuch i potok pamięci L1-L2-L3](diagrams/seq-04-nasluch-pamiec-l1-l2-l3.svg)

### UC5: Harmonogram Dreaming — godzinowe L3, nocna konsolidacja i niedzielne 90-dniowe *dreaming*

Trzy poziomy konsolidacji pamięci w 100% w Dockerze: godzinowy `hourly_l3` (Gemma), nocny `nightly` (douczanie `AdaptiveQueryClassifier` przez `query-routing` + konsolidacja L3/KG na Gemmie) oraz niedzielny 90-dniowy `weekly` uruchamiany przez kontener Docker `weekly-scheduler` (`docker:27-cli` → bezpieczna podmiana `bocian → qwen-flash → bocian` + dwuprefiksowy warmup KV Bociana w `alfred-orchestrator`).

![UC5: Harmonogram dreaming godzinowego, nocnego i tygodniowego](diagrams/seq-05-dreaming-nocny-tygodniowy.svg)

### UC6: Mediator i Fact-Checker (U6), Research na Signal i Taktowna Dygresja (*By-the-Way*)

Bezstronna mediacja oparta wyłącznie na zsyntetyzowanym L2 (`mediator-fact-check`: `verified` / `uncertain` / `personal_decline`), rekomendacje `web-research-brief` przez profil `research` routera Gemini (`3-flash-preview → 3.5-flash-lite → 3.1-flash-lite`) z podziałem na zwięzły głos i szczegóły na Signal oraz proaktywna dygresja *By-the-Way* obwarowana trzema twardymi warunkami w kodzie.

![UC6: Mediator, Research na Signal i dygresja By-the-Way](diagrams/seq-06-mediator-research-bytheway.svg)

### UC7: Silent Wingman (zegarek), komunikatory Read-Only (Docker, Newton) i poranny briefing

Lokalne przetwarzanie wiadomości z kontenerów mostków `bridges` na Newtonie VM 107 (Signal, WhatsApp RO, Messenger RO + głosówki F25, bez Galileo) z ochroną `<data>` (U20) na Gemmie, ciche podpowiedzi *Silent Wingman* (≤120 znaków, cooldown 3 min) na zegarek obecnego domownika oraz poranny briefing z poszanowaniem prywatności kalendarza służbowego.

![UC7: Silent Wingman, komunikatory Read-Only i poranny briefing](diagrams/seq-07-wingman-komunikatory-briefing.svg)

### UC8: Paragony (Vision OCR), notatki głosowe (Signal F24), wydatki i lista zakupów

100% lokalny odczyt zdjęć paragonów na Gemmie-4-12B (`mmproj-F16`, oryginał nigdy nie wychodzi do chmury) z przypisaniem prezentów do sejfu oraz przetwarzanie notatek głosowych z Signala (`voice-note`) na listę zakupów HA i wpisy wydatków/tankowań w PostgreSQL.

![UC8: Paragony OCR, notatki głosowe i wydatki](diagrams/seq-08-wydatki-paragony-notatki.svg)

### UC9: Śledzenie obecności HPS, Face-Gated Tablet UI i alert bezpieczeństwa `INTRUSION`

Niezależny od Alfreda silnik HPS (NUMA 0, bez internetu): wieloobiektowa fuzja mmWave + klatki kamer + biometria głosu, aktualizacja stref HA MQTT i `HpsPresenceBridge`, warunkowy widok prywatny na tablecie Xiaomi Pad 7 (z wykrywaniem żywości i ochroną przed podglądaniem) oraz natychmiastowy alert `INTRUSION` z wyciszeniem mieszkania.

![UC9: Śledzenie HPS, Face-Gated Tablet UI i alert INTRUSION](diagrams/seq-09-hps-tablet-obecnosc-alerty.svg)

### UC10: Domofon Aco INS-UP720B, dzwonek przy drzwiach i twarda blokada otwierania (U19)

Wykrywanie wywołania domofonu/dzwonka, identyfikacja osoby na korytarzu przez kamerę Dahua i HPS, powiadomienie z podglądem dla Przemka i Marty (z poszanowaniem snu Romka) oraz bezwzględna blokada otwierania drzwi klatki i zamka Nuki przez AI — otwarcie wyłącznie ręcznie przez domownika w aplikacji Home Assistant.

![UC10: Domofon Aco, dzwonek i blokada otwierania U19](diagrams/seq-10-domofon-dzwonek.svg)
