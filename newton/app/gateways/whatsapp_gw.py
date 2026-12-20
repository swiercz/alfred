import httpx
from app.config import settings

class WhatsAppGateway:
    def __init__(self, orchestrator):
        self.orchestrator = orchestrator

    async def send_message(self, chat_id: str, text: str):
        headers = {"X-Api-Key": settings.waha_api_key} if settings.waha_api_key else {}
        async with httpx.AsyncClient(timeout=15.0) as client:
            await client.post(f"{settings.waha_api_url}/api/sendText", headers=headers, json={"session": settings.waha_session, "chatId": chat_id, "text": text})

    async def handle_webhook(self, payload: dict):
        msg = payload.get("payload", {})
        if msg.get("fromMe"): return {"status": "ignored"}
        sender, text = msg.get("from", ""), (msg.get("body") or "").strip()
        owner = settings.allowed_whatsapp_senders.get(sender)
        if not owner or not text: return {"status": "unauthorized"}
        res = await self.orchestrator.handle_utterance(text=text, speaker=owner, room="whatsapp")
        await self.send_message(sender, res["answer"])
        return {"status": "ok"}
