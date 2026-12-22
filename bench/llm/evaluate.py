#!/usr/bin/env python3
"""Quality evaluation of a local model on Alfred's Polish tasks (bench/llm/tasks.json, synthetic data).

First: sh bench/llm/serve.sh <model>. Then: python3 bench/llm/evaluate.py [--resume] [--grammar]
Every model gets the same requests and the same sampling (temperature 0.2, min_p 0.1, seed 42),
without the prompt cache (comparable times). Automatic checks verify facts, format
and word forms; style is rated with report-blind.md (report.py).
  --resume   skips tasks already saved without an error in results/<alias>.json (after an interrupted series)
  --grammar  JSON tasks with the server grammar (response_format) instead of only the instruction in the prompt;
             result saved separately: results/<alias>-grammar.json
The result is saved after every task: bench/llm/results/<alias>.json, e.g. results/bocian-IQ3_S.json.
A request without a response for LLM_TIMEOUT seconds (default 600) stops the run — the server is then
busy or hung, and further requests would wait in the queue. HTTP errors are saved with the body
of the server response.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

URL = os.environ.get("LLM_URL", "http://127.0.0.1:18080")
LIMIT = int(os.environ.get("LLM_TIMEOUT", "600"))
HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLING = {"temperature": 0.2, "top_p": 1.0, "top_k": 0, "min_p": 0.1, "seed": 42, "cache_prompt": False}


def post(path, body):
    req = urllib.request.Request(URL + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=LIMIT) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:500]}") from None


def has(text, pattern):
    if pattern.startswith("re:"):
        return re.search(pattern[3:], text, re.I) is not None
    return pattern.lower() in text.lower()


def group(text, g):
    return any(has(text, p) for p in (g if isinstance(g, list) else [g]))


def as_text(v):
    return json.dumps(v, ensure_ascii=False) if v is not None else ""


def extract_json(text):
    t = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", text.strip())
    starts = [i for i in (t.find("{"), t.find("[")) if i >= 0]
    if not starts:
        raise ValueError("no JSON")
    return json.loads(t[min(starts):max(t.rfind("}"), t.rfind("]")) + 1])


def field(obj, key):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() == key.lower():
                return v
    return None


def checks(task, answer, tool_calls):
    spec = task.get("checks", {})
    res = []
    if "exactly" in spec:
        norm = re.sub(r"[^\w]", "", answer).upper()
        res.append((f"answer: {' or '.join(spec['exactly'])}", norm in [x.upper() for x in spec["exactly"]]))
    for g in spec.get("contains", []):
        res.append((f"contains {g}", group(answer, g)))
    for s in spec.get("not_contains", []):
        res.append((f'does not contain "{s}"', not has(answer, s)))
    if "max_words" in spec:
        n = len(answer.split())
        res.append((f"at most {spec['max_words']} words (got {n})", n <= spec["max_words"]))
    if spec.get("json"):
        try:
            obj = extract_json(answer)
        except Exception:
            obj = None
        res.append(("valid JSON", obj is not None))
        for p in spec.get("fields", []):
            res.append((f"field {p}", field(obj, p) is not None))
        for p, groups in spec.get("field_contains", {}).items():
            for g in groups:
                res.append((f"{p} contains {g}", group(as_text(field(obj, p)), g)))
        for p, bad in spec.get("field_not_contains", {}).items():
            for s in bad:
                res.append((f'{p} does not contain "{s}"', obj is not None and not has(as_text(field(obj, p)), s)))
        for e in spec.get("element", []):
            items = field(obj, e["list"])
            ok = isinstance(items, list) and any(
                has(as_text(el), e["where"]) and group(as_text(field(el, e["field"])), e["any"]) for el in items)
            res.append((f'{e["list"]}: element with "{e["where"]}" has {e["field"]} containing {e["any"]}', ok))
    if "tool_call" in spec:
        tc = spec["tool_call"]
        calls = [c.get("function", {}) for c in tool_calls]
        matching = [c for c in calls if c.get("name") == tc["name"]]
        res.append((f"call {tc['name']}", bool(matching)))
        try:
            args = json.loads(matching[0].get("arguments") or "{}") if matching else {}
        except Exception:
            args = {}
        for a, v in tc.get("arguments_equal", {}).items():
            res.append((f"{a} = {v}", args.get(a) == v))
        for g in tc.get("arguments_contain", []):
            res.append((f"arguments contain {g}", group(as_text(args), g)))
    return res


def save(result, path):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


def main():
    resume, grammar = "--resume" in sys.argv, "--grammar" in sys.argv
    suite = json.load(open(os.path.join(HERE, "tasks.json"), encoding="utf-8"))
    with urllib.request.urlopen(URL + "/v1/models", timeout=30) as r:
        alias = json.load(r)["data"][0]["id"]
    if grammar:
        alias += "-grammar"
    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    path = os.path.join(HERE, "results", f"{alias}.json")
    done = {}
    if resume and os.path.exists(path):
        done = {t["id"]: t for t in json.load(open(path, encoding="utf-8"))["tasks"] if not t.get("error")}
    result = {"model": alias, "date": time.strftime("%Y-%m-%d %H:%M"), "sampling": SAMPLING,
              "json_grammar": grammar, "tasks": []}
    print(f"== {alias}")
    for task in suite["tasks"]:
        if task["id"] in done:
            result["tasks"].append(done[task["id"]])
            print(f"   {task['id']:<25} saved earlier", flush=True)
            continue
        body = {"messages": [{"role": "system", "content": suite["system"]}, {"role": "user", "content": task["prompt"]}],
                "max_tokens": task.get("max_tokens", 300), **SAMPLING}
        if task.get("tools"):
            body["tools"] = suite["tools"]
            body["tool_choice"] = "auto"
        if grammar and task.get("checks", {}).get("json"):
            body["response_format"] = {"type": "json_object"}
        t0 = time.time()
        try:
            resp, error = post("/v1/chat/completions", body), None
        except Exception as e:  # record the error instead of aborting the whole run
            resp, error = {}, str(e) or type(e).__name__
        elapsed = time.time() - t0
        msg = (resp.get("choices") or [{}])[0].get("message", {})
        answer = msg.get("content") or ""
        calls = msg.get("tool_calls") or []
        chk = checks(task, answer, calls) if error is None else [("request error: " + error, False)]
        tm = resp.get("timings", {})
        result["tasks"].append({
            "id": task["id"], "category": task["category"], "answer": answer, "tool_calls": calls,
            "checks": [{"desc": d, "ok": ok} for d, ok in chk], "time_s": round(elapsed, 1),
            "prompt_tokens": tm.get("prompt_n"), "prompt_ms": tm.get("prompt_ms"),
            "output_tokens": tm.get("predicted_n"), "output_ms": tm.get("predicted_ms"), "error": error})
        save(result, path)
        ok = sum(1 for _, x in chk if x)
        print(f"   {task['id']:<25} {ok:>2}/{len(chk):<2} {elapsed:6.1f} s" + (f"  ERROR: {error}" if error else ""), flush=True)
        if error and ("timed out" in error.lower() or elapsed >= LIMIT - 1):
            print(f"   No response for {LIMIT} s - stopping the run. Server log: /tmp/llm-{alias}.log.\n"
                  "   After restarting the server: python3 bench/llm/evaluate.py --resume", flush=True)
            return 1
    ok = sum(c["ok"] for t in result["tasks"] for c in t["checks"])
    n = sum(len(t["checks"]) for t in result["tasks"])
    elapsed = sum(t["time_s"] for t in result["tasks"])
    print(f"   total: {ok}/{n} checks ({100 * ok / n:.0f}%), {elapsed / 60:.1f} min -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
