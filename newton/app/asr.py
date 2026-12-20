import numpy as np
from faster_whisper import WhisperModel


class DualSpeedASR:
    def __init__(self, l1_model: str = "small", l3_model: str = "large-v3", compute_type: str = "int8"):
        self.l1_model_name = l1_model
        self.l3_model_name = l3_model
        self.compute_type = compute_type
        self._l1 = None
        self._l3 = None

    def transcribe_l1(self, pcm_16k: np.ndarray, language: str = "pl") -> str:
        if self._l1 is None:
            self._l1 = WhisperModel(self.l1_model_name, device="cpu", compute_type=self.compute_type)
        segs, _ = self._l1.transcribe(pcm_16k, language=language, beam_size=1, vad_filter=True, without_timestamps=True)
        return " ".join(s.text.strip() for s in segs).strip()
