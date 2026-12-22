from typing import Dict, List
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Audio & Biometrics
    sample_rate: int = 16000
    speaker_threshold: float = 0.72
    voiceprints_path: str = "data/voiceprints.npz"

    # ASR & TTS
    whisper_l1_model: str = "small"
    whisper_l3_model: str = "large-v3"
    whisper_compute_type: str = "int8"
    piper_model_path: str = "/models/piper/pl_PL-gosia-medium.onnx"

    # Local LLM (llama-server)
    bocian_url: str = "http://127.0.0.1:8081/v1"
    qwen_l3_url: str = "http://127.0.0.1:8082/v1"
    kv_cache_dir: str = "/mnt/tmpfs/kv_cache"
    session_ttl_days: int = 5
    session_sim_threshold: float = 0.78

    # Cloud L2 (Gemini)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    # Databases
    neo4j_uri: str = "bolt://127.0.0.1:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "zmien_haslo_lokalne"
    qdrant_url: str = "http://127.0.0.1:6333"
    qdrant_collection: str = "alfred_memory"
    valkey_url: str = "redis://127.0.0.1:6379/0"
    embed_model: str = "BAAI/bge-m3"

    # Messaging gateways
    allowed_signal_senders: Dict[str, str] = {}
    allowed_gmail_senders: Dict[str, str] = {}
    allowed_whatsapp_senders: Dict[str, str] = {}
    allowed_messenger_senders: Dict[str, str] = {}

    signal_api_url: str = "http://127.0.0.1:8085"
    signal_number: str = ""

    gmail_imap_host: str = "imap.gmail.com"
    gmail_smtp_host: str = "smtp.gmail.com"
    gmail_user: str = ""
    gmail_app_password: str = ""
    gmail_poll_interval_sec: int = 30

    waha_api_url: str = "http://127.0.0.1:3000"
    waha_session: str = "default"
    waha_api_key: str = ""

    messenger_verify_token: str = "zmien_verify_token"
    messenger_page_access_token: str = ""
    messenger_api_version: str = "v21.0"

    # --- Proactivity and NotificationBroker ---
    proactive_owner: str = "jan"
    proactive_channel: str = "signal"  # signal | whatsapp | messenger | gmail
    proactive_recipient: str = ""
    digest_interval_sec: int = 7200    # every 2 h for non-critical alerts
    quiet_hour_start: int = 23         # night quiet hours 23:00–07:00
    quiet_hour_end: int = 7

    # --- DealsAgent (Pepper.pl) ---
    deals_agent_enabled: bool = False
    deals_interval_sec: int = 1800
    pepper_url: str = "https://www.pepper.pl/nowe"
    pepper_username: str = ""
    pepper_password: str = ""
    pepper_storage_state: str = "data/browser/pepper_state.json"
    pepper_min_score: int = 7
    user_interests_fallback: List[str] = ["elektronika", "home lab", "serwery", "narzędzia", "kawa"]

    # --- MarketAgent (stocks / ETF / crypto) ---
    market_agent_enabled: bool = False
    market_interval_sec: int = 900
    market_symbols: List[str] = ["BTCUSDT", "ETHUSDT"]  # public Binance API by default
    market_alert_threshold_pct: float = 3.5

    class Config:
        env_file = ".env"


settings = Settings()
