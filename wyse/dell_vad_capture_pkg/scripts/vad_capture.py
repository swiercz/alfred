import os
import numpy as np

def is_speech_energy_fallback(pcm_16k: np.ndarray, threshold: float = 0.02) -> bool:
    if pcm_16k.size == 0:
        return False
    return float(np.sqrt(np.mean(pcm_16k ** 2))) >= threshold

if __name__ == '__main__':
    print('Silero VAD capture worker ready; threshold=', os.getenv('VAD_THRESHOLD', '0.5'))
