# AudioGateway + Dual-Pass Polish STT (faster-whisper + sherpa-onnx + Silero VAD + ffmpeg)
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        libgomp1 \
        libsndfile1 \
        numactl \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
        numpy \
        onnxruntime \
        tokenizers \
        faster-whisper \
        sherpa-onnx \
        piper-tts \
        supertonic \
        pokka-tts \
        wilga \
        redis \
        psycopg2-binary

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ALFRED_STT_MODELS_DIR=/models/stt

CMD ["python3", "-m", "audio.run_gateway"]
