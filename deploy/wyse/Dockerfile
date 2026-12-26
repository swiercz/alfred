# Alfred Edge Audio Node (Dell Wyse / Raspberry Pi / Brix) with local Edge VAD (Silero VAD v5 ONNX)
# Push-After-VAD model: filters silence 100% locally (0 bytes/s uplink during silence), pushes speech WAV
# to Newton AudioGateway (`POST /v1/ingest`) and receives speaker TTS downlink (`GET /v1/tts/stream`).
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        alsa-utils \
        libgomp1 \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
        numpy \
        onnxruntime

WORKDIR /app
COPY audio/ /app/audio/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ALFRED_EDGE_MODE=push \
    ALFRED_GATEWAY_URL=http://172.23.0.7:8095 \
    ALFRED_EDGE_VAD=1 \
    ALFRED_SILERO_ONNX=/models/silero_vad.onnx

CMD ["python3", "-m", "audio.edge_streamer"]
