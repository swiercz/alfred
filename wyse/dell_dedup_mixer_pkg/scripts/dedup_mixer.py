import time
from dataclasses import dataclass

@dataclass
class SpeechFrame:
    source: str
    ts_ms: int
    rms: float

class StreamDeduplicator:
    def __init__(self, window_ms: int = 350):
        self.window_ms = window_ms

    def pick_primary(self, frames: list[SpeechFrame]) -> SpeechFrame | None:
        if not frames:
            return None
        newest = max(f.ts_ms for f in frames)
        active = [f for f in frames if newest - f.ts_ms <= self.window_ms]
        return max(active, key=lambda f: f.rms) if active else None

if __name__ == '__main__':
    d = StreamDeduplicator()
    now = int(time.time() * 1000)
    winner = d.pick_primary([SpeechFrame('reolink', now, 0.12), SpeechFrame('tapo', now+40, 0.08)])
    print('Selected:', winner)
