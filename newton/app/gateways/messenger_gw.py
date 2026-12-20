import httpx
from app.config import settings

class MessengerGateway:
    def __init__(self, orchestrator):
        self.orchestrator = orchestrator

    async def send_message(self, psid: str, text: str):
        url = f"https://graph.facebook.com/{settings.messenger_api_version}/me/messages?access_token={settings.messenger_page_access_token}"
        async with httpx.AsyncClient(timeout=15.0) as client:
            await client.post(url, json={"recipient": {"id": psid}, "message": {"text": text}})

    async def handle_webhook(self, payload: dict):
        if payload.get("object") != "page": return {"status": "ignored"}
        for entry in payload.get("entry", []):
            for ev in entry.get("messaging", []):
                sender = (ev.get("sender") or {}).get("id", "")
                text = ((ev.get("message") or {}).get("text") or "").strip()
                owner = settings.allowed_messenger_senders.get(sender)
                if owner and text:
                    res = await self.orchestrator.handle_utterance(text=text, speaker=owner, room="messenger")
                    await self.send_message(sender, res["answer"])
        return {"status": "ok"}
