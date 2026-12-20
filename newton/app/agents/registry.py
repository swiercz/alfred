import asyncio
from typing import Dict, List
from app.agents.base import BaseAgent
from app.agents.notifier import NotificationBroker


class AgentRegistry:
    """Nadzorca i harmonogram uruchamiający wszystkich zarejestrowanych agentów w tle."""

    def __init__(self, broker: NotificationBroker):
        self.broker = broker
        self.agents: Dict[str, BaseAgent] = {}

    def register(self, agent: BaseAgent):
        self.agents[agent.name] = agent

    async def _agent_loop(self, agent: BaseAgent):
        if not agent.enabled:
            return
        while True:
            try:
                alerts = await agent.run_once()
                if alerts:
                    await self.broker.submit(alerts)
            except Exception:
                pass
            await asyncio.sleep(agent.interval_sec)

    def start_all(self) -> List[asyncio.Task]:
        tasks = [asyncio.create_task(self.broker.digest_loop())]
        for agent in self.agents.values():
            if agent.enabled:
                tasks.append(asyncio.create_task(self._agent_loop(agent)))
        return tasks

    async def run_agent_now(self, name: str) -> int:
        agent = self.agents.get(name)
        if not agent:
            raise KeyError(f"Agent '{name}' not found")
        alerts = await agent.run_once()
        if alerts:
            await self.broker.submit(alerts)
        return len(alerts)
