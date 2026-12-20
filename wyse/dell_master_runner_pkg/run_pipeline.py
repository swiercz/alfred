import os
import subprocess
import sys

def main() -> None:
    host = os.getenv('NEWTON_HOST', '10.10.0.10')
    port = os.getenv('NEWTON_AUDIO_PORT', '5004')
    print(f'[alfred-edge] Start pipeline -> {host}:{port}')
    for script in ('scripts/vad_capture.py', 'scripts/dedup_mixer.py', 'scripts/send_to_newton.py'):
        if os.path.exists(script):
            subprocess.run([sys.executable, script], check=False)

if __name__ == '__main__':
    main()
