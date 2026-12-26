# Węzeł audio Alfreda w Dockerze (Dell Wyse / Brix / Raspberry Pi)

Kontener [wyse-audio](compose.yaml) działa w ujednoliconym modelu **Push-After-VAD**: wykonuje **lokalne wykrywanie mowy (Edge VAD)**, dzięki czemu cisza z pomieszczenia **nigdy nie opuszcza węzła** (`0 B/s` w górę podczas ciszy), a po zakończeniu wypowiedzi wysyła gotowy segment mowy WAV na **ten sam ujednolicony endpoint `AudioGateway` (`POST http://172.23.0.7:8095/v1/ingest`)**, z którego korzysta również przeglądarka w panelu admina.

## Dlaczego Push-After-VAD?
1. **100% wspólna ścieżka przetwarzania** dla mikrofonu w mieszkaniu (Wyse) i mikrofonu przeglądarki (panel admina): równoległy **Pass 1 Fast STT** (`Parakeet TDT 0.6B v3 + Whisper small PL-guard`) + **biometria głosu (`CAM++_LM`)**, a w tle **Pass 2 Accurate STT** (`faster-whisper:large-v3-turbo`) aktualizujący pamięć L1.
2. **Zero otwartych portów przychodzących na Wyse** i **zero konfiguracji IP Wyse w `.env` Newtona** — wystarczy podać `ALFRED_GATEWAY_URL` i `ALFRED_ZONE`.
3. **Cisza = 0 B/s po VPN**: lokalny **Silero VAD v5 ONNX** (`/models/silero_vad.onnx`, lub lekki fallback `AdaptiveEnergyVAD`) buforuje lokalnie `pre-roll` (300 ms) i wysyła wyłącznie zakończone wypowiedzi z `post-roll` (420 ms).
4. **Dwukierunkowy głośnik bez otwierania portów**: Wyse utrzymuje wychodzące połączenie `GET /v1/tts/stream?zone=<strefa>&node_id=<id>`, po którym Newton przesyła binarne ramki ALFA (`FRAME_TTS_PLAY`, `FRAME_TTS_STOP` barge-in, `FRAME_HEARTBEAT`).

## Uruchomienie na Dell Wyse

```bash
cd ~/git/alfred/deploy/wyse
cp .env.example .env
# Opcjonalnie skopiuj silero_vad.onnx (z /srv/models/stt/silero_vad.onnx na Newtonie) do ./models/silero_vad.onnx
mkdir -p models
docker compose up -d --build
docker compose logs -f wyse-audio
```

Po starcie sprawdź połączenie z Newtonem:

```bash
curl -s http://172.23.0.7:8095/health | python3 -m json.tool
```

W polu `connected_tts_nodes` od razu pojawi się Twój węzeł (`wyse-office`, `transport: "http_push_stream"`).
(Tryb legacy pull nadal działa dla kamer RTSP przez `ALFRED_AUDIO_SOURCES` oraz ręcznie przez `--mode pull`.)
