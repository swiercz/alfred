import argparse, httpx
from app.config import settings

def run_l3(mode: str):
    days = 1 if mode == "daily" else 90
    effort = "medium" if mode == "daily" else "xhigh"
    httpx.post(f"{settings.qwen_l3_url}/chat/completions", json={"model": "qwen3.8-27b", "messages": [{"role": "user", "content": f"Konsolidacja GraphRAG z ostatnich {days} dni."}], "reasoning_effort": effort, "max_tokens": 2048}, timeout=600.0).raise_for_status()

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["daily", "weekly"], default="daily")
    run_l3(p.parse_args().mode)
