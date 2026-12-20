import os
import subprocess

def build_cmd(input_wav: str, host: str, port: int) -> list[str]:
    return [
        'ffmpeg', '-hide_banner', '-loglevel', 'warning',
        '-re', '-i', input_wav, '-ac', '1', '-ar', '16000',
        '-c:a', 'pcm_s16le', '-f', 'rtp', f'rtp://{host}:{port}',
    ]

if __name__ == '__main__':
    print('Target:', os.getenv('NEWTON_HOST', '127.0.0.1'), os.getenv('NEWTON_AUDIO_PORT', '5004'))
