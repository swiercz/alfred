# Węzeł audio Alfreda w Dockerze (Dell Wyse / Brix / Raspberry Pi)

Kontener [wyse-audio](compose.yaml) uruchamia lokalny serwer pull TCP (`ALFA`) z **wbudowanym wykrywaniem mowy na brzegu sieci (Edge VAD)**, dzięki czemu cisza z pomieszczenia **nie jest wysyłana przez VPN na Newtona** — podczas ciszy co 5 s leci wyłącznie 20-bajtowy `FRAME_HEARTBEAT` (~4 B/s zamiast 32 KB/s).

## Jak działa Edge VAD
1. Mikrofon USB jest przechwytywany przez ALSA (`16 kHz`, mono, `s16le`, ramki 30 ms).
2. Lokalny **Silero VAD v5 ONNX** (`/models/silero_vad.onnx`; gdy brak pliku — lekki `AdaptiveEnergyVAD`) ocenia każdą ramkę na miejscu (szac. 1–2% CPU na Wyse J4105).
3. Podczas ciszy ramki trafiają tylko do lokalnego bufora kołowego `pre-roll` (300 ms) — **zero ruchu audio po VPN**.
4. Po wykryciu mowy kontener wysyła bufor `pre-roll` (żeby nie uciąć początku *„Al-fred…”*), bieżące ramki mowy, `post-roll` (360 ms) i ramkę `FRAME_SPEECH_END`, która natychmiast uruchamia STT na Newtonie.
5. Kanał zwrotny TTS (`FRAME_TTS_PLAY` / `FRAME_TTS_STOP`) pozostaje otwarty 24/7 także w ciszy, więc Alfred odtwarza odpowiedzi i dżingle bez opóźnienia.

## Uruchomienie na Dell Wyse

```bash
cd ~/git/alfred/deploy/wyse
cp .env.example .env
# Skopiuj silero_vad.onnx (z /srv/models/stt/silero_vad.onnx na Newtonie) do ./models/silero_vad.onnx
mkdir -p models
docker compose up -d --build
docker compose logs -f wyse-audio
```

Na Newtonie (VM 107) w `deploy/alfred-vm/.env` dopisz adres Wyse:

```env
ALFRED_AUDIO_SOURCES=wyse-office=biuro=tcp://172.23.0.15:8765
```
