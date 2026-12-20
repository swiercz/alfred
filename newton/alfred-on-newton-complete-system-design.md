# Alfred na serwerze Newton (`alfred-core`) — Kompletny projekt systemu

**Status:** Dokument projektowy dla zespołu programistycznego\
**Zakres:** Pełna architektura rdzenia **Alfred** na serwerze **Newton** (VM `alfred-core`), integracja z torem brzegowym **Dell Wyse** (Reolink + Tapo RTSP -> Silero VAD -> deduplikacja), twarda izolacja prywatności (zero dostępu Gemini API do surowej transkrypcji rozmów z mieszkania oraz danych prywatnych).

---

## 1. Zasada nadrzędna prywatności (Zero Raw Transcripts / Zero Private Data to Gemini API)

* **Twardy zakaz eksportu:** **Gemini API** (Google AI Studio / GCP) **nie ma prawa** otrzymywać:
  1. Surowych ani częściowych transkrypcji rozmów z mieszkania (Reolink / Tapo / ASR bieg 1 i bieg 2).
  2. Zawartości prywatnych wiadomości z komunikatorów (Signal, WhatsApp, Messenger, Gmail).
  3. Wpisów z pamięci `Valkey`, `Qdrant` i `Neo4j` oznaczonych jako prywatne/poufne, wzorców biometrycznych głosu ani surowych logów.
* **Wymuszenie na poziomie architektury (nie tylko polityki):**
  * Brak bezpośredniego klienta Gemini API w workerach ASR, kamerowych, pamięciowych i bramkach komunikacyjnych.
  * Dedykowany `EgressGuard` / `PresidioRedactor` w trybie `DENY_RAW_HOME_AUDIO` oraz `STRICT_REDACT`, który blokuje wysyłkę przy jakimkolwiek dopasowaniu reguły prywatności lub braku jawnej flagi `cloud_eligible=true`.
  * Tryb *air-gapped / local-only* jako domyślny dla całego toru domowego.

---

## 2. Infrastruktura hosta i VM `alfred-core` (Newton)

### 2.1. Parametry i stabilność

* **Hypervisor:** Proxmox VE, VM `alfred-core`, twardy limit **300 GB RAM**.
* **Pamięć:** wyłączony swap (`swapoff`), skonfigurowane **HugePages** pod duże alokacje modeli i buforów.
* **Topologia NUMA:** przypinanie procesów, wątków i pamięci do węzłów NUMA (np. **Bocian S 1.0** na `NUMA 0` dla warstwy L1), aby wyeliminować kosztowny ruch *cross-socket*.
* **Sieć:** separacja segmentów (VLAN / WireGuard):
  * `vlan-cams` (Reolink, Tapo — tylko TCP RTSP do Dell Wyse, brak dostępu do internetu),
  * `vlan-edge` (Dell Wyse -> Newton, lekki transport audio),
  * `vlan-core` (usługi wewnętrzne VM `alfred-core`),
  * `egress-guard` (ściśle kontrolowane wyjście HTTPS dla Gemini API / zewnętrznych API).

### 2.2. Podział ról względem vMix / NDI

* Pełny **vMix / NDI** nie jest wymagany do pracy Alfreda i traktuje się go wyłącznie jako opcjonalny węzeł zewnętrzny.
* Na **Dell Wyse** realizowane jest wyłącznie lekkie przechwytywanie audio (`-vn`), **Silero VAD** i deduplikacja równoległych strumieni z kamer.

---

## 3. Transkrypcja (Tor brzegowy + dwubiegowy Whisper na Newtonie)

### 3.1. Akwizycja i filtracja na brzegu (Dell Wyse)

* **Źródła RTSP (TCP):** Reolink (np. strumień pomocniczy `h264Preview_01_sub`) oraz Tapo (`stream2`), z jitter-bufferem (szczególnie dla połączeń Wi-Fi).
* **Silero VAD:** odcinanie ciszy i tła akustycznego jeszcze na terminalu; w wygenerowanych szkieletach brzegowych (`dell_vad_capture_pkg.zip`) obecny jest fallback energetyczny (RMS), który należy zastąpić pełnym modelem Silero VAD.
* **Deduplikacja i miksowanie:** korelacja równoległych głosów z kamer w oknie czasowym (np. `250–500 ms`; w szkielecie `dell_dedup_mixer_pkg.zip` użyto `350 ms`) z histerezą przełączania, tak aby do Newtona trafiała pojedyncza ścieżka audio.
* **Formaty:** w notatkach mostka występują `48000 Hz` / `pcm_s16le`, w torze mowy/VAD/ASR `16000 Hz`.

### 3.2. Dwubiegowy Whisper na Newtonie

* **Bieg 1 (fast / streaming):** szybka transkrypcja do wykrycia intencji/komendy i reakcji warstwy L1; wynik **nigdy** nie opuszcza Newtona.
* **Bieg 2 (accurate / final):** dokładna transkrypcja segmentu do indeksacji w pamięci z ACL (po weryfikacji tożsamości i reguł prywatności).
* **Artefakty brzegowe do domknięcia:** usługi `systemd`, ciągły ring buffer, obsługa rozłączeń Wi-Fi Tapo, metryki `rtsp_reconnects`, `vad_drop_ratio`, `dedup_switches`, `jitter_ms`.

---

## 4. Bazy danych, pamięć i kontrola dostępu (ACL)

| Komponent | Rola | Retencja / model danych | Egzekwowanie ACL i prywatności |
| :--- | :--- | :--- | :--- |
| **Valkey** | Pula sesji, kolejki, blokady, cache | TTL **5 dni** (plus krótsze TTL dla map tymczasowych) | Klucze prefiksowane `tenant:actor:acl_hash`; zakaz cache'owania odpowiedzi ponad granicą uprawnień |
| **Qdrant** | Pamięć wektorowa | Kolekcje z metadanymi `tenant_id`, `owner_id`, `acl_groups`, `sensitivity`, `origin` | Filtry ACL obowiązkowe w każdym zapytaniu; `origin=home_audio` blokowane dla eksportu |
| **Neo4j** | Graf wiedzy | Węzły encji, źródeł, decyzji, użytkowników i relacji | Autoryzacja w warstwie zapytań (Cypher z parametrami `AuthContext`) |

* **Kontrakt `AuthContext`:** `actor_id`, `roles`, `scopes`, `clearance`, `voice_auth_status`, `origin_channel`.

---

## 5. Orkiestrator, bramki komunikacyjne i agenci

### 5.1. Bramki komunikacyjne (Ingress / Egress)

* **Signal**, **WhatsApp (WAHA)**, **Messenger** (webhooki), **Gmail** (IMAP/SMTP) oraz **Audio Edge**.
* Wspólny kontrakt `InboundMessage` / `OutboundMessage`, idempotencja po `external_msg_id`, *retry* z *backoffem*, izolacja cytatów i ochrona przed *prompt injection*.

### 5.2. Orkiestrator

* Normalizuje wejścia, wiąże je z `AuthContext`, egzekwuje *rate-limit* i *cache*, uruchamia kaskadę decyzyjną (L0 -> L0.5 -> L1/L3) oraz kieruje zadania do kolejek.

### 5.3. Agenci

* **`BaseAgent`:** wspólny cykl życia, ładowanie sesji z Valkey, zapytania Qdrant/Neo4j z ACL, wywołanie `PresidioRedactor` / `EgressGuard`, limity czasu i tokenów.
* **`DealsAgent`:** monitoring ofert (Playwright z `pepper_state.json`), normalizacja i wstępny *scoring* przez warstwę L1.
* **`MarketAgent`:** śledzenie rynków (np. Binance/krypto) i wykrywanie progów.
* **`NotificationBroker`:** centralna deduplikacja, priorytetyzacja, ciche godziny i dobór kanału docelowego zgodnie z ACL.

---

## 6. Modele i kaskada decyzyjna

* **L0 (deterministyczna):** reguły, maszyny stanów (FSM), *allowlisty/denylisty*, deduplikacja zdarzeń, weryfikacja podpisów.
* **L0.5 (lekkie bramki / kaskada):** VAD, weryfikacja mówcy/diaryzacja, *cache* (klucz + hash ACL), lekki klasyfikator intencji / *guardrail* odciążający ciężkie modele.
* **L1 (szybka / na żywo):** **Bocian S 1.0** (m.in. `NUMA 0`) — klasyfikacja, *scoring*, krótkie odpowiedzi, bieżący kontekst.
* **L3 (ciężka obróbka):** **Qwen3.8-27B** — synteza wieloźródłowa, złożone rozumowanie, raporty.

---

## 7. Gemini API i kryteria wywołania

**Gemini API** działa wyłącznie jako opcjonalny, ściśle ograniczony fallback chmurowy (klucze z Google AI Studio / GCP):

1. **Zakaz danych domowych i prywatnych:** `origin in {"home_audio", "apartment_transcript", "private_mail", "acl_restricted"}` => **zawsze `DENY`**.
2. **Jawna zgoda polityki:** kanał, agent i typ zadania muszą mieć `allow_gemini_fallback=true`.
3. **Lokalna redakcja PII:** tekst musi przejść przez **Microsoft Presidio** (`sanitize()`), a wynik nie może zawierać encji wrażliwych ani identyfikatorów.
4. **Uzasadnienie kaskadowe:** L1/L3 nie spełnia wymogu zdolności lub przekroczono budżet czasu/kolejki dla zadania nieprywatnego.
5. **Twarde limity:** `max_output_tokens`, schemat JSON, *timeout*, monitoring kosztów i kwot projektu.

---

## 8. Biometria głosu

* **Weryfikacja mówcy:** ekstrakcja *embeddingów* z segmentów po VAD i porównanie z wzorcami `actor_id` w odizolowanym magazynie.
* **Anty-spoofing / liveness:** ochrona przed *replay attack* i syntezą mowy (szczególnie przy strumieniach z kamer IP).
* **Stany:** `VERIFIED_OWNER`, `UNCERTAIN_SPEAKER`, `UNKNOWN / SPOOF_SUSPECT`.
* **Eskalacja:** akcje mutujące (wysyłka wiadomości, odczyt danych wrażliwych, zmiany konfiguracji) wymagają potwierdzenia lub wyższego `AuthContext`.
* **Prywatność wzorców:** szyfrowanie *embeddingów*, brak surowych nagrań w archiwum domyślnym, obsługa `forget_voiceprint(actor_id)`.

---

## 9. Prywatność danych i anonimizacja PII (Microsoft Presidio)

* **Lokalny potok Presidio:** rozpoznawanie encji (z profilem dla języka polskiego oraz własnymi wzorcami: klucze, tokeny, dokumenty, rachunki).
* **Strategie:** `redact`, `replace` (z mapą w pamięci sesji/skarbca o krótkim TTL, nigdy w logach) lub `hash` z solą.
* **Punkty kontroli:** przed każdym wywołaniem zewnętrznego API, przed zapisem do logów niższego poziomu oraz przed współdzieloną indeksacją.
* **Zakaz logowania:** zero surowych wartości PII oraz zero surowych transkrypcji z mieszkania w `stdout`, plikach i telemetrii.

---

## 10. Inwentarz paczek i Definition of Done

### 10.1. Paczki referencyjne z rozmowy

* `alfred_newton_full_package-v5.zip` (rdzeń Alfreda)
* `dell_wyse_rtsp_ndi_project.zip`, `dell_vad_capture_pkg.zip`, `dell_dedup_mixer_pkg.zip`, `dell_newton_transport_pkg.zip`, `dell_master_runner_pkg.zip` (szkielety brzegowe)

### 10.2. Kryteria odbioru (DoD)

* Test negatywny wycieku: próba wysłania transkrypcji z mieszkania lub rekordu `sensitivity=private` do Gemini API kończy się blokadą (`403/DENY`) i wpisem audytowym bez wycieku treści.
* Testy izolacji ACL w `Valkey`, `Qdrant` i `Neo4j`.
* Stabilny 24-godzinny test `systemd` na Dell Wyse (w tym rozłączenia Wi-Fi Tapo).
* Potwierdzone `swapoff`, **HugePages**, *NUMA pinning* oraz pomiary P50/P95 dla VAD, biometrii, Whisper (bieg 1/2), Bocian S 1.0 i Qwen3.8-27B.