import asyncio
from contextlib import asynccontextmanager
import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request, Query, HTTPException
from fastapi.responses import PlainTextResponse
from app.config import settings
from app.biometrics import VoiceBiometricGate
from app.asr import DualSpeedASR
from app.tts import LocalPiperTTS
from app.memory import AlfredMemory
from app.orchestrator import AlfredOrchestrator
from app.gateways.signal_gw import SignalGateway
from app.gateways.gmail_gw import GmailGateway
from app.gateways.whatsapp_gw import WhatsAppGateway
from app.gateways.messenger_gw import MessengerGateway
from app.agents.notifier import NotificationBroker
from app.agents.registry import AgentRegistry
from app.agents.deals_agent import DealsAgent
from app.agents.market_agent import MarketAgent

biometrics = VoiceBiometricGate(settings.voiceprints_path, settings.speaker_threshold)
asr = DualSpeedASR(settings.whisper_l1_model, settings.whisper_l3_model, settings.whisper_compute_type)
tts = LocalPiperTTS(settings.piper_model_path)
memory = AlfredMemory(
    settings.embed_model, settings.qdrant_url, settings.qdrant_collection,
    settings.neo4j_uri, settings.neo4j_user, settings.neo4j_password,
    settings.valkey_url, settings.session_ttl_days, settings.session_sim_threshold,
)
orchestrator = AlfredOrchestrator(memory)

signal_gw = SignalGateway(orchestrator)
gmail_gw = GmailGateway(orchestrator)
whatsapp_gw = WhatsAppGateway(orchestrator)
messenger_gw = MessengerGateway(orchestrator)


async def send_proactive(message: str):
    ch, rcpt = settings.proactive_channel.lower(), settings.proactive_recipient
    if not rcpt:
        return
    if ch == "signal":
        await signal_gw.send_message(rcpt, message)
    elif ch == "whatsapp":
        await whatsapp_gw.send_message(rcpt, message)
    elif ch == "messenger":
        await messenger_gw.send_message(rcpt, message)
    elif ch == "gmail":
        await asyncio.to_thread(gmail_gw._send_reply, rcpt, "Alfred: Alert", message)


broker = NotificationBroker(memory.valkey, send_proactive)
registry = AgentRegistry(broker)
registry.register(DealsAgent(memory))
registry.register(MarketAgent())


@asynccontextmanager
async def lifespan(app: FastAPI):
    tasks = [
        asyncio.create_task(signal_gw.listen_loop()),
        asyncio.create_task(gmail_gw.poll_loop()),
        *registry.start_all(),
    ]
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()


app = FastAPI(title="Alfred Core Server v5 (Newton)", lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "ok", "agents": list(registry.agents.keys())}


@app.post("/agents/{agent_name}/run")
async def run_agent(agent_name: str):
    try:
        count = await registry.run_agent_now(agent_name)
        return {"status": "ok", "agent": agent_name, "alerts_submitted": count}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.post("/agents/digest/flush")
async def flush_digest():
    await broker.flush_digest(force=True)
    return {"status": "flushed"}


@app.websocket("/ws/audio/{room}")
async def audio_stream(websocket: WebSocket, room: str):
    await websocket.accept()
    try:
        while True:
            raw = await websocket.receive_bytes()
            pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            ok, speaker, _ = biometrics.verify(pcm, settings.sample_rate)
            if not ok or not speaker:
                continue
            text = asr.transcribe_l1(pcm, "pl")
            if not text:
                continue
            res = await orchestrator.handle_utterance(text=text, speaker=speaker, room=room)
            async for chunk in tts.stream_chunks(res["answer"]):
                await websocket.send_bytes(chunk)
    except WebSocketDisconnect:
        pass


@app.post("/webhooks/whatsapp")
async def whatsapp_webhook(request: Request):
    return await whatsapp_gw.handle_webhook(await request.json())


@app.get("/webhooks/messenger")
async def messenger_verify(
    hub_mode: str = Query(None, alias="hub.mode"),
    hub_token: str = Query(None, alias="hub.verify_token"),
    hub_challenge: str = Query(None, alias="hub.challenge"),
):
    if hub_mode == "subscribe" and hub_token == settings.messenger_verify_token:
        return PlainTextResponse(hub_challenge or "")
    raise HTTPException(status_code=403, detail="Invalid verify token")


@app.post("/webhooks/messenger")
async def messenger_webhook(request: Request):
    return await messenger_gw.handle_webhook(await request.json())
