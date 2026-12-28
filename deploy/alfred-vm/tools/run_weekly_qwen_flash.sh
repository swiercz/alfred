#!/usr/bin/env sh
# Sunday 03:30 deep 90-day dreaming runner (100% Docker — works from host or inside weekly-scheduler container):
# Safely swaps Bocian -> Qwen3.8-Flash-Next (profile: night), runs --weekly inside alfred-orchestrator,
# and ALWAYS restores Bocian + warms its KV cache on exit (falls back to Gemma-4-12B if Qwen fails to load).
set -eu

REPO_ROOT="${HOST_REPO_ROOT:-$(cd "$(dirname "$0")/../../.." && pwd)}"
COMPOSE_FILE="$REPO_ROOT/deploy/alfred-vm/compose.yaml"

check_container_healthy() {
    local name="$1"
    [ "$(docker inspect -f '{{.State.Health.Status}}' "$name" 2>/dev/null || echo starting)" = "healthy" ]
}

cleanup() {
    echo "[weekly-dreaming] Restoring Bocian and stopping qwen-flash..." >&2
    docker compose -f "$COMPOSE_FILE" --profile night stop qwen-flash || true
    docker compose -f "$COMPOSE_FILE" up -d bocian || true
    for _ in $(seq 1 30); do
        if check_container_healthy "alfred-bocian-1"; then
            echo "[weekly-dreaming] Bocian healthy -> warming KV cache inside alfred-orchestrator..." >&2
            docker compose -f "$COMPOSE_FILE" run --rm --no-deps \
                orchestrator python3 -m orchestrator.worker --warmup-bocian || true
            break
        fi
        sleep 2
    done
}
trap cleanup EXIT

# Non-overlapping single-flight guard: NEVER stop Bocian or start a duplicate weekly dreaming if one is already running!
# When invoked manually from admin_server.py (which already holds the Redis schedule lock), DREAMING_SKIP_LOCK=1 skips re-checking.
if [ "${DREAMING_SKIP_LOCK:-0}" != "1" ]; then
    existing_owner="$(docker exec alfred-redis-1 redis-cli GET alfred:sched:lock:weekly 2>/dev/null || true)"
    if [ -n "$existing_owner" ]; then
        echo "[weekly-dreaming] Skipping: previous weekly dreaming is still running (owner=$existing_owner)." >&2
        trap - EXIT
        exit 0
    fi
fi

echo "[weekly-dreaming] Stopping Bocian to free Node 1 RAM for Qwen3.8-Flash-Next..." >&2
docker compose -f "$COMPOSE_FILE" stop bocian

echo "[weekly-dreaming] Starting Qwen3.8-Flash-Next..." >&2
docker compose -f "$COMPOSE_FILE" --profile night up -d qwen-flash

ready=0
for _ in $(seq 1 200); do
    if check_container_healthy "alfred-qwen-flash-1"; then
        ready=1
        break
    fi
    sleep 3
done

run_weekly_worker() {
    local internal_url="$1"
    if [ -n "${DREAMING_ACTION:-}" ]; then
        docker compose -f "$COMPOSE_FILE" run --rm --no-deps \
            -e "ALFRED_WEEKLY_LLM_URL=${internal_url}" \
            -e "DREAMING_ACTION=${DREAMING_ACTION}" \
            -e "DREAMING_ENGINE=${DREAMING_ENGINE:-qwen-flash}" \
            -e "DREAMING_DATE_FROM=${DREAMING_DATE_FROM:-}" \
            -e "DREAMING_DATE_TO=${DREAMING_DATE_TO:-}" \
            -e "DREAMING_LOOKBACK_DAYS=${DREAMING_LOOKBACK_DAYS:-}" \
            -e "DREAMING_ALL_TIME=${DREAMING_ALL_TIME:-0}" \
            -e "DREAMING_ONLY_PENDING=${DREAMING_ONLY_PENDING:-0}" \
            -e "DREAMING_FORCE=${DREAMING_FORCE:-0}" \
            -e "DREAMING_MAX_BATCHES=${DREAMING_MAX_BATCHES:-16}" \
            -e "DREAMING_INCLUDE_CHATS=${DREAMING_INCLUDE_CHATS:-1}" \
            -e "DREAMING_ZONE=${DREAMING_ZONE:-}" \
            orchestrator python3 -m orchestrator.worker --manual-dreaming
    else
        docker compose -f "$COMPOSE_FILE" run --rm --no-deps \
            -e "ALFRED_WEEKLY_LLM_URL=${internal_url}" \
            orchestrator python3 -m orchestrator.worker --weekly
    fi
}

if [ "$ready" -eq 1 ]; then
    echo "[weekly-dreaming] Qwen3.8-Flash-Next ready -> running dreaming (${DREAMING_ACTION:-weekly})..." >&2
    run_weekly_worker "http://qwen-flash:8080"
else
    echo "[weekly-dreaming] Qwen3.8-Flash-Next did not become ready in time -> falling back to Gemma-4-12B..." >&2
    run_weekly_worker ""
fi
