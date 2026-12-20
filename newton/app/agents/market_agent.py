import httpx
from typing import List
from app.agents.base import BaseAgent, AgentAlert
from app.config import settings


class MarketAgent(BaseAgent):
    """Agent giełdowy / krypto monitorujący zmiany 24h powyżej progu procentowego (bez porad inwestycyjnych)."""

    name = "MarketAgent"

    def __init__(self):
        self.owner = settings.proactive_owner
        self.interval_sec = settings.market_interval_sec
        self.enabled = settings.market_agent_enabled
        self.priority = "normal"

    async def run_once(self) -> List[AgentAlert]:
        alerts: List[AgentAlert] = []
        async with httpx.AsyncClient(timeout=15.0) as client:
            for symbol in settings.market_symbols:
                resp = await client.get(
                    "https://api.binance.com/api/v3/ticker/24hr",
                    params={"symbol": symbol},
                )
                if resp.status_code != 200:
                    continue
                data = resp.json()
                pct = float(data.get("priceChangePercent", 0.0))
                last_price = data.get("lastPrice", "")
                if abs(pct) >= settings.market_alert_threshold_pct:
                    direction = "wzrost" if pct > 0 else "spadek"
                    sev = "critical" if abs(pct) >= settings.market_alert_threshold_pct * 2 else "normal"
                    bucket = f"{int(pct)}"
                    alerts.append(
                        AgentAlert(
                            agent_name=self.name,
                            owner=self.owner,
                            title=f"{symbol}: {direction} {pct:+.2f}% (24h)",
                            body=f"Aktualna cena: {last_price}. Informacja rynkowa (nie jest poradą inwestycyjną).",
                            dedup_key=f"market:{symbol}:{bucket}",
                            severity=sev,
                        )
                    )
        return alerts
