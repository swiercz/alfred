# Uwaga o NDI vs Newton

NDI to protokół IP (głównie wideo+audio) używany w środowiskach produkcyjnych (np. NewTek/vMix).
Do przesyłania samego, już odfiltrowanego przez Silero VAD i zdeduplikowanego strumienia mowy do serwera Newton lepiej używać lekkiego transportu audio (RTP/PCM, WebSocket lub WireGuard).
