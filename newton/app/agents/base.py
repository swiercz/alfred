from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Literal
import time


Severity = Literal["info", "normal", "critical"]


@dataclass
class AgentAlert:
    agent_name: str
    owner: str
    title: str
    body: str
    dedup_key: str
    severity: Severity = "normal"
    url: str = ""
    timestamp: float = field(default_factory=time.time)

    def format_text(self) -> str:
        header = f"[{self.agent_name} | {self.severity.upper()}] {self.title}"
        parts = [header, self.body]
        if self.url:
            parts.append(self.url)
        return "\n".join(p for p in parts if p)


class BaseAgent(ABC):
    """Common contract of every proactive Alfred agent."""

    name: str = "base_agent"
    owner: str = "jan"
    interval_sec: int = 1800
    cooldown_sec: int = 3600
    priority: Literal["low", "normal", "high"] = "low"
    enabled: bool = False

    @abstractmethod
    async def run_once(self) -> List[AgentAlert]:
        """Runs one agent cycle and returns a list of alerts for the NotificationBroker."""
        raise NotImplementedError
