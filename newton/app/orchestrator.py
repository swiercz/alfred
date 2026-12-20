import httpx
from typing import Dict, Any, List
from google import genai
from app.config import settings
from app.memory import AlfredMemory
from app.anonymizer import LocalAnonymizer


class AlfredOrchestrator:
    SYSTEM_PROMPT = "Jesteś Alfred, prywatny domowy asystent głosowy. Odpowiadasz krótko, rzeczowo i naturalnie po polsku."

    def __init__(self, memory: AlfredMemory):
        self.memory = memory
        self.anonymizer = LocalAnonymizer()
        self.gemini_client = genai.Client(api_key=settings.gemini_api_key) if settings.gemini_api_key else None

    async def handle_utterance(self, text: str, speaker: str, room: str = "home") -> Dict[str, Any]:
        sid, is_new = await self.memory.match_or_create_session(text, speaker)
        history = await self.memory.get_history(sid)
        ctx = "\n".join(self.memory.search_vectors_acl(text, speaker, room, 4) + self.memory.search_graph_acl(speaker, 6))
        messages: List[dict] = [{"role": "system", "content": self.SYSTEM_PROMPT}]
        if ctx:
            messages.append({"role": "system", "content": f"Pamięć lokalna:\n{ctx}"})
        for t in history[-8:]:
            messages.append({"role": t["role"], "content": t["content"]})
        messages.append({"role": "user", "content": text})
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(f"{settings.bocian_url}/chat/completions", json={"model": "bocian-s-1.0", "messages": messages, "temperature": 0.4, "max_tokens": 350})
            resp.raise_for_status()
            answer = resp.json()["choices"][0]["message"]["content"].strip()
        await self.memory.append_turn(sid, "user", text)
        await self.memory.append_turn(sid, "assistant", answer)
        return {"session_id": sid, "is_new_session": is_new, "speaker": speaker, "answer": answer}
