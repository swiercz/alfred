import asyncio
import datetime
import hashlib
from typing import List, Callable, Awaitable
from app.agents.base import AgentAlert
from app.config import settings


class NotificationBroker:
    """Anti-spam broker: deduplication in Valkey, quiet hours and grouping of alerts into a digest."""

    def __init__(self, valkey, send_callback: Callable[[str], Awaitable[None]]):
        self.valkey = valkey
        self.send_callback = send_callback
        self._digest_buffer: List[AgentAlert] = []
        self._lock = asyncio.Lock()

    def _is_quiet_hours(self) -> bool:
        hour = datetime.datetime.now().hour
        start, end = settings.quiet_hour_start, settings.quiet_hour_end
        if start > end:
            return hour >= start or hour < end
        return start <= hour < end

    async def _is_duplicate(self, dedup_key: str, ttl_sec: int = 7 * 86400) -> bool:
        key = "alert_seen:" + hashlib.sha256(dedup_key.encode()).hexdigest()[:16]
        if await self.valkey.exists(key):
            return True
        await self.valkey.set(key, "1", ex=ttl_sec)
        return False

    async def submit(self, alerts: List[AgentAlert]):
        for alert in alerts:
            if await self._is_duplicate(alert.dedup_key):
                continue
            if alert.severity == "critical":
                await self.send_callback(alert.format_text())
            else:
                async with self._lock:
                    self._digest_buffer.append(alert)

    async def flush_digest(self, force: bool = False):
        if not force and self._is_quiet_hours():
            return
        async with self._lock:
            if not self._digest_buffer:
                return
            items = list(self._digest_buffer)
            self._digest_buffer.clear()

        blocks = [f"Alfred Digest ({len(items)} pozycji):"]
        for a in items:
            blocks.append("---\n" + a.format_text())
        await self.send_callback("\n".join(blocks))

    async def digest_loop(self):
        if not settings.proactive_recipient:
            return
        while True:
            await asyncio.sleep(settings.digest_interval_sec)
            try:
                await self.flush_digest()
            except Exception:
                pass
