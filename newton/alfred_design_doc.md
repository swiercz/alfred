# Alfred – Lokalny Asystent Głosowy AI (Design Doc)

**Wersja:** Finalna v5 (Grudzień 2026)  
**Środowisko docelowe:** Serwer `Newton` (Dual Xeon, 512 GB RAM) + Edge Node `Dell Wyse` (Celeron J4105)  
**Maszyna wirtualna:** `alfred-core` (KVM/QEMU w Proxmox VE, twardy limit **300 GB RAM**)  

---

## 1. Cel i założenia architektoniczne
* **Czas odpowiedzi głosowej (L1):** poniżej **3 sekund** (TTFA).
* **Prywatność i bezpieczeństwo:** zero zapisu surowego audio na dysk; sztywna bramka biometryczna (zero-tolerance pre-filter) odrzucająca głosy osób nieautoryzowanych przed orkiestratorem i modelami LLM.
* **Język:** ~95% komunikacji po polsku (sporadyczne angielskie wstawki).
* **Pamięć:** **GraphRAG** (Neo4j + Qdrant z metadanymi ACL) oraz **5-dniowy bufor sesji (Session Pool / KV-Cache)** w `tmpfs`.
* **Praca modeli:** **100% w RAM** wewnątrz limitu **300 GB** (brak offloadu wag na NVMe).
* **Wiedza ogólna:** **Gemini API (L2)** wyłącznie z użyciem skompresowanego, zanonimizowanego kontekstu lokalnego.
* **Komunikacja wielokanałowa:** lokalne bramki do **Signal**, **Gmail**, **WhatsApp** oraz **Facebook Messenger** z białymi listami nadawców (ACL).
* **Architektura agentowa (v5):** rodzina wyspecjalizowanych agentów (`DealsAgent`, `MarketAgent`) opartych na wspólnym kontrakcie `BaseAgent`, zarządzanych przez `AgentRegistry` i `NotificationBroker` (anti-spam, okna ciszy, digest).

---

## 2. Architektura sprzętowa (Proxmox VE / NUMA)
* **VM `alfred-core`:** 300 GB RAM statycznie, brak ballooningu, `swapoff -a`, HugePages 1 GB, `cpu: host`, `numa: 1`, `sockets: 2`.
* **Pamięć tymczasowa:** `tmpfs` (16–32 GB) pod `/mnt/tmpfs/kv_cache`.

---

## 3. Stos technologiczny i modele
* **Edge Node (Dell Wyse):** Silero VAD (ONNX Runtime) + WebSockets w tunelu WireGuard.
* **Potok Audio:** PyAnnote.audio (`pyannote/embedding`), `faster-whisper` (`small` L1 / `large-v3` L3), Piper TTS.
* **Modele LLM:**
  * **L1:** **Bocian S 1.0** (`Q4_K_M`, ~22 GB RAM, `NUMA 0`).
  * **L2:** **Gemini API** (po anonimizacji w **Microsoft Presidio**).
  * **L3:** **Qwen3.8-27B** (`Q8_0`, ~30 GB RAM, `--numa distribute`, okno **262K–1M**).
* **Bramki komunikacyjne:** Signal (`signal-cli-rest-api`), Gmail (IMAP/SMTP TLS), WhatsApp (`WAHA`), Messenger (Meta Graph API Webhook).

---

## 4. Architektura agentów proaktywnych (`app/agents/`)
* **`base.py` (`BaseAgent`, `AgentAlert`):** wspólny kontrakt agenta (`name`, `owner`, `interval_sec`, `cooldown_sec`, `priority`, `run_once()`).
* **`notifier.py` (`NotificationBroker`):** buforuje alerty niekrytyczne w **digest** (np. co 2–4 h), respektuje okna ciszy (`quiet_hours`), deduplikuje powtarzające się alerty w Valkey i wysyła natychmiast tylko `severity="critical"`.
* **`deals_agent.py` (`DealsAgent`):** Playwright + trwała sesja (`pepper_state.json`), pobiera oferty np. z Pepper.pl, ocenia trafność przez Bociana S 1.0 pod kątem zainteresowań z GraphRAG.
* **`market_agent.py` (`MarketAgent`):** monitoruje notowania giełdowe / ETF / krypto przez publiczne API HTTP, wykrywa przekroczenia progów procentowych (`alert_threshold_pct`), raportuje fakty bez porad inwestycyjnych.
* **`registry.py` (`AgentRegistry`):** harmonogram i nadzorca (uruchamia pętle agentów i broker digestu w `lifespan`, udostępnia ręczny trigger po nazwie agenta).
