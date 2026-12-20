# Kompletna paczka Alfred v5 (Newton + bramki + architektura agentowa)

Nowości w v5:
- `app/agents/base.py` – wspólny kontrakt `BaseAgent` oraz `AgentAlert`.
- `app/agents/notifier.py` – `NotificationBroker` (anti-spam, deduplikacja w Valkey, cisza nocna, digest).
- `app/agents/deals_agent.py` – `DealsAgent` (Playwright + trwała sesja Pepper.pl + ocena Bocian S).
- `app/agents/market_agent.py` – `MarketAgent` (monitorowanie progów procentowych 24h na giełdzie/krypto).
- `app/agents/registry.py` – `AgentRegistry` (nadzorca, pętle w tle i ręczne wyzwalanie agentów).
- `scripts/login_once.py` – jednorazowe ręczne logowanie w trybie z oknem (2FA/CAPTCHA).
