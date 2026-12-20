#!/usr/bin/env bash
set -euo pipefail
ffprobe -v error -show_streams -select_streams a "${REOLINK_RTSP_URL:-}" || true
ffprobe -v error -show_streams -select_streams a "${TAPO_RTSP_URL:-}" || true
