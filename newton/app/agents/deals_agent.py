import json
import os
from typing import List, Dict
import httpx
from playwright.async_api import async_playwright
from app.agents.base import BaseAgent, AgentAlert
from app.config import settings
from app.memory import AlfredMemory


class DealsAgent(BaseAgent):
    """Playwright agent that watches deals (e.g. Pepper.pl) matching the interests from GraphRAG."""

    name = "DealsAgent"

    def __init__(self, memory: AlfredMemory):
        self.memory = memory
        self.owner = settings.proactive_owner
        self.interval_sec = settings.deals_interval_sec
        self.enabled = settings.deals_agent_enabled
        os.makedirs(os.path.dirname(settings.pepper_storage_state), exist_ok=True)

    async def _ensure_logged_in(self, context, page):
        if os.path.exists(settings.pepper_storage_state):
            return
        if not settings.pepper_username or not settings.pepper_password:
            return
        await page.goto("https://www.pepper.pl/", wait_until="domcontentloaded")
        try:
            login_btn = page.locator("button:has-text('Zaloguj'), a:has-text('Zaloguj')").first
            if await login_btn.count() > 0:
                await login_btn.click()
                await page.fill("input[name='identity'], input[type='email']", settings.pepper_username)
                await page.fill("input[name='password'], input[type='password']", settings.pepper_password)
                await page.locator("button[type='submit']").first.click()
                await page.wait_for_timeout(4000)
                await context.storage_state(path=settings.pepper_storage_state)
        except Exception:
            pass

    async def _fetch_deals(self, limit: int = 15) -> List[Dict[str, str]]:
        deals: List[Dict[str, str]] = []
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            ctx_kwargs = {}
            if os.path.exists(settings.pepper_storage_state):
                ctx_kwargs["storage_state"] = settings.pepper_storage_state
            context = await browser.new_context(**ctx_kwargs)
            page = await context.new_page()
            await self._ensure_logged_in(context, page)
            await page.goto(settings.pepper_url, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(2000)

            articles = page.locator("article.thread")
            count = min(await articles.count(), limit)
            for i in range(count):
                art = articles.nth(i)
                title_loc = art.locator("a.thread-link").first
                if await title_loc.count() == 0:
                    continue
                title = (await title_loc.inner_text()).strip()
                href = await title_loc.get_attribute("href") or ""
                price_loc = art.locator(".thread-price").first
                price = (await price_loc.inner_text()).strip() if await price_loc.count() > 0 else ""
                temp_loc = art.locator(".vote-temp").first
                temp = (await temp_loc.inner_text()).strip() if await temp_loc.count() > 0 else ""
                if title and href:
                    deals.append({"title": title, "url": href, "price": price, "temp": temp})

            await context.storage_state(path=settings.pepper_storage_state)
            await browser.close()
        return deals

    async def _score_deal(self, deal: Dict[str, str], interests: str) -> Dict[str, object]:
        prompt = (
            f"Zainteresowania użytkownika:\n{interests}\n\n"
            f"Oferta: {deal['title']} | Cena: {deal['price']} | Temp: {deal['temp']}\n"
            'Oceń dopasowanie 0-10. Odpowiedz wyłącznie JSON: {"score": 0, "reason": "krótkie zdanie po polsku"}'
        )
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                f"{settings.bocian_url}/chat/completions",
                json={"model": "bocian-s-1.0", "messages": [{"role": "user", "content": prompt}], "temperature": 0.1, "max_tokens": 120},
            )
            resp.raise_for_status()
            raw = resp.json()["choices"][0]["message"]["content"].strip()
        try:
            return json.loads(raw)
        except Exception:
            return {"score": 0, "reason": ""}

    async def run_once(self) -> List[AgentAlert]:
        graph_ctx = self.memory.search_graph_acl(owner=self.owner, limit=12)
        interests = "\n".join(graph_ctx) if graph_ctx else ", ".join(settings.user_interests_fallback)
        deals = await self._fetch_deals(limit=15)
        alerts: List[AgentAlert] = []
        for deal in deals:
            verdict = await self._score_deal(deal, interests)
            score = int(verdict.get("score", 0))
            if score >= settings.pepper_min_score:
                sev = "critical" if score >= 9 else "normal"
                alerts.append(
                    AgentAlert(
                        agent_name=self.name,
                        owner=self.owner,
                        title=f"Pepper ({score}/10): {deal['title']}",
                        body=f"Cena: {deal['price']} | {deal['temp']} | {verdict.get('reason', '')}",
                        dedup_key=f"pepper:{deal['url']}",
                        severity=sev,
                        url=deal["url"],
                    )
                )
        return alerts
