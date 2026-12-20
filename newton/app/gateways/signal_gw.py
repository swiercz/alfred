import asyncio, json, httpx, websockets
from app.config import settings

class SignalGateway:
    def __init__(self, orchestrator):
        self.orchestrator = orchestrator
        ws_base = settings.signal_api_url.replace("http://", "ws://").replace("https://", "wss://")
        self.ws_url = f"{ws_base}/v1/receive/{settings.signal_number}"

    async def send_message(self, recipient: str, text: str):
        async with httpx.AsyncClient(timeout=15.0) as client:
            await client.post(f"{settings.signal_api_url}/v2/send", json={"message": text, "number": settings.signal_number, "recipients": [recipient]})

    async def listen_loop(self):
        if not settings.signal_number: return
        while True:
            try:
                async with websockets.connect(self.ws_url) as ws:
                    async for raw in ws:
                        ev = json.loads(raw).get("envelope", {})
                        sender = ev.get("source")
                        text = ((ev.get("dataMessage") or {}).get("message") or "").strip()
                        owner = settings.allowed_signal_senders.get(sender) if sender else None
                        if owner and text:
                            res = await self.orchestrator.handle_utterance(text=text, speaker=owner, room="signal")
                            await self.send_message(sender, res["answer"])
            except Exception:
                await asyncio.sleep(5)
