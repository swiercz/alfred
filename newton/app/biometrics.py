import os
import numpy as np
import torch
from typing import Optional, Tuple


class VoiceBiometricGate:
    def __init__(self, voiceprints_path: str, threshold: float = 0.72):
        self.voiceprints_path = voiceprints_path
        self.threshold = threshold
        self.profiles: dict[str, np.ndarray] = {}
        self._inference = None
        if os.path.exists(voiceprints_path):
            data = np.load(voiceprints_path)
            self.profiles = {k: data[k] for k in data.files}

    def _load_model(self):
        if self._inference is None:
            from pyannote.audio import Model, Inference
            self._inference = Inference(Model.from_pretrained("pyannote/embedding"), window="whole")

    def verify(self, pcm_16k: np.ndarray, sample_rate: int = 16000) -> Tuple[bool, Optional[str], float]:
        if not self.profiles:
            return False, None, 0.0
        self._load_model()
        waveform = torch.from_numpy(pcm_16k.astype(np.float32)).unsqueeze(0)
        emb = np.asarray(self._inference({"waveform": waveform, "sample_rate": sample_rate}), dtype=np.float32).flatten()
        emb /= (np.linalg.norm(emb) + 1e-9)
        best_speaker, best_score = None, -1.0
        for name, ref in self.profiles.items():
            s = float(np.dot(emb, ref))
            if s > best_score:
                best_speaker, best_score = name, s
        return (best_score >= self.threshold, best_speaker if best_score >= self.threshold else None, best_score)
