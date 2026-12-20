import io
import wave
from typing import AsyncGenerator
from piper import PiperVoice


class LocalPiperTTS:
    def __init__(self, model_path: str):
        self.model_path = model_path
        self._voice = None

    async def stream_chunks(self, text: str, chunk_size: int = 4096) -> AsyncGenerator[bytes, None]:
        if self._voice is None:
            self._voice = PiperVoice.load(self.model_path)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            self._voice.synthesize(text, wf)
        data = buf.getvalue()
        for i in range(0, len(data), chunk_size):
            yield data[i:i + chunk_size]
