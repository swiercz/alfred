# Alfred Edge Audio Node (Dell Wyse / Raspberry Pi / Brix) with local Edge VAD (Silero VAD v5 ONNX)
# Captures microphone via ALSA, filters silence locally (0 silent PCM over VPN), and serves pull TCP (ALFA) + TTS playback.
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
    ALFRED_EDGE_HOST=0.0.0.0 \
    ALFRED_EDGE_PORT=8765 \
    ALFRED_EDGE_VAD=1 \
    ALFRED_SILERO_ONNX=/models/silero_vad.onnx

EXPOSE 8765
CMD ["python3", "-m", "audio.edge_streamer"]
