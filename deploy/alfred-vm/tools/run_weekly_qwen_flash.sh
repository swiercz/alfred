#!/usr/bin/env bash
# Sunday 03:30 deep 90-day dreaming runner:
# Safely swaps Bocian -> Qwen3.8-Flash-Next (profile: night), runs --weekly,
# and ALWAYS restores Bocian on exit (falls back to Gemma-4-12B if Qwen fails to load).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
COMPOSE_FILE="$REPO_ROOT/deploy/alfred-vm/compose.yaml"
QWEN_URL="${ALFRED_WEEKLY_LLM_URL:-https://172.23.0.7:8447}"
BOCIAN_URL="${BOCIAN_URL:-https://172.23.0.7:8443}"

cleanup() {
    echo "[weekly-dreaming] Restoring Bocian and stopping qwen-flash..." >&2
    docker compose -f "$COMPOSE_FILE" --profile night stop qwen-flash || true
    docker compose -f "$COMPOSE_FILE" up -d bocian || true
    for _ in $(seq 1 30); do
        if curl -kfsS "${BOCIAN_URL}/health" >/dev/null 2>&1; then
            echo "[weekly-dreaming] Bocian healthy -> warming KV cache (house-control + local-voice)..." >&2
            (cd "$REPO_ROOT" && BOCIAN_URL="$BOCIAN_URL" PYTHONDONTWRITEBYTECODE=1 \
                python3 -m orchestrator.worker --warmup-bocian) || true
            break
        fi
        sleep 2
    done
}
trap cleanup EXIT

echo "[weekly-dreaming] Stopping Bocian to free Node 1 RAM for Qwen3.8-Flash-Next..." >&2
docker compose -f "$COMPOSE_FILE" stop bocian

echo "[weekly-dreaming] Starting Qwen3.8-Flash-Next..." >&2
docker compose -f "$COMPOSE_FILE" --profile night up -d qwen-flash

ready=0
for _ in $(seq 1 200); do
    if curl -kfsS "${QWEN_URL}/health" >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 3
done

run_weekly_worker() {
    local weekly_url="$1"
    if docker image inspect alfred-orchestrator >/dev/null 2>&1; then
        local internal_url=""
        [ -n "$weekly_url" ] && internal_url="http://qwen-flash:8080"
        docker compose -f "$COMPOSE_FILE" --profile audio run --rm --no-deps \
            -e "ALFRED_WEEKLY_LLM_URL=${internal_url}" \
            orchestrator python3 -m orchestrator.worker --weekly
    else
        (cd "$REPO_ROOT" && ALFRED_WEEKLY_LLM_URL="$weekly_url" PYTHONDONTWRITEBYTECODE=1 \
            python3 -m orchestrator.worker --weekly)
    fi
}

if [ "$ready" -eq 1 ]; then
    echo "[weekly-dreaming] Qwen3.8-Flash-Next ready -> running 90-day weekly dreaming..." >&2
    run_weekly_worker "$QWEN_URL"
else
    echo "[weekly-dreaming] Qwen3.8-Flash-Next did not become ready in time -> falling back to Gemma-4-12B..." >&2
    run_weekly_worker ""
fi
