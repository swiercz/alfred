#!/usr/bin/env python3
"""Test of Alfred's skills (prompts/skills) on a local model, with the requests the orchestrator will send.

Each case in bench/llm/skill_tests.json fills the placeholders of one skill. The request carries the
system prompt from metadata.system and the skill prompt as the user message; for output "json" the
server grammar built from schema.json (response_format of type json_schema), for a skill with
grammar.gbnf that grammar. For output "tool_calls" (house-control) the skill rules are appended to the
system prompt, the user message is the turn-context fragment and the request has the test tools.
Sampling: temperature and max_tokens from the skill metadata, min_p 0.1, top_k 0, top_p 1.0, seed 42.
The prompt cache stays on, as in production (cached tokens are saved with every case).

Default server: the chat on VM 107 (https://172.23.0.7:8443, Bocian in Docker). Caddy's own
certificate is accepted without verification unless LLM_CA points to its root certificate.
Another server: LLM_URL, e.g. LLM_URL=https://172.23.0.7:8444 for Qwen (night model).

Usage:
  python3 bench/llm/skills_test.py                     skills of the continuous model (Bocian)
  python3 bench/llm/skills_test.py --skill l2-update   one skill (repeatable), any model
  python3 bench/llm/skills_test.py --case house_light  one case (repeatable)
  python3 bench/llm/skills_test.py --model night       skills of the night model
  python3 bench/llm/skills_test.py --no-grammar        JSON only from the instruction (saved separately)
  python3 bench/llm/skills_test.py --resume            skip cases saved without an error for the same request
  python3 bench/llm/skills_test.py --repeat 3          every case 3 times (seeds 42, 43, 44): pass rate, not one sample
  python3 bench/llm/skills_test.py --dry-run           print the requests, no server needed
  python3 bench/llm/skills_test.py --report            rebuild the Markdown reports from saved results
  python3 bench/llm/skills_test.py --recheck           apply the current checks to saved answers, no server needed

Results: bench/llm/results/skills/<model file>[-no-grammar].json and .md, saved after every case.
A run of selected skills or cases replaces only those cases in the saved results. The report marks
cases whose request has changed since they ran (prompt, skill metadata or test data edited) as stale.
Checks are not part of the request: after editing them, --recheck (or --resume for the cases it skips)
evaluates the saved answers again.
A request without a response for LLM_TIMEOUT seconds (default 600) stops the run.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "prompts"))
import loader  # noqa: E402  (prompts/loader.py)
from evaluate import checks as base_checks, extract_json, field, group, save  # noqa: E402

URL = os.environ.get("LLM_URL", "https://172.23.0.7:8443").rstrip("/")
LIMIT = int(os.environ.get("LLM_TIMEOUT", "600"))
SAMPLING = {"top_p": 1.0, "top_k": 0, "min_p": 0.1, "seed": 42}
CASES = HERE / "skill_tests.json"
OUT = HERE / "results" / "skills"
# checks implemented in evaluate.py and here; field checks name top-level fields of the skill's schema
BASE_CHECKS = {"exactly", "contains", "not_contains", "max_words", "json", "fields", "field_contains",
               "field_not_contains", "element", "tool_call"}
EXTRA_CHECKS = {"field_equals", "field_in", "field_max_chars", "field_max_words", "no_tool_call",
                "tool_calls_contain", "max_sentences", "quotes_from_input"}
FIELD_CHECKS = ["fields", "field_contains", "field_not_contains", "field_equals", "field_in",
                "field_max_chars", "field_max_words"]
TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def ssl_context():
    if not URL.startswith("https://"):
        return None
    if os.environ.get("LLM_CA"):
        return ssl.create_default_context(cafile=os.environ["LLM_CA"])
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # Caddy's own certificate authority (tls internal)
    return ctx


def request(path, body=None, timeout=LIMIT):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(URL + path, data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl_context()) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:500]}") from None


def build_request(case, skill, suite, grammar):
    """The chat request for one case, as the orchestrator will send it."""
    meta = skill.meta
    inputs = {**suite.get("defaults", {}).get(skill.name, {}), **case.get("inputs", {})}
    system = loader.load_text("system", meta.get("system", "local-tasks"))[1]
    if meta["output"] == "tool_calls":
        system += "\n\n" + loader.render(skill.prompt, {})
        user = loader.render(loader.load_text("fragments", "turn-context")[1], inputs)
    else:
        user = loader.render(skill.prompt, inputs)
    if case.get("image"):
        img_path = (HERE / case["image"]).resolve()
        if not img_path.is_file():
            raise ValueError(f"image not found: {case['image']}")
        mime = "image/jpeg" if img_path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
        b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
        user_content = [{"type": "text", "text": user},
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}]
    else:
        user_content = user
    body = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user_content}],
            "max_tokens": int(meta.get("max_tokens", 300)), "temperature": float(meta.get("temperature", 0.2)),
            **SAMPLING}
    if meta["output"] == "tool_calls":
        body["tools"] = suite["tools"]
        body["tool_choice"] = "auto"
    elif grammar and skill.schema:
        body["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": skill.name, "strict": True, "schema": skill.schema}}
    elif grammar and skill.grammar:
        body["grammar"] = skill.grammar
    return body


def request_id(body):
    """Short hash of the request: shows whether a saved result still matches the prompts and test data."""
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def load_suite():
    suite = json.loads(CASES.read_text(encoding="utf-8"))
    skills = {name: loader.load_skill(name) for name in loader.list_skills()}
    problems, seen = [], set()
    for case in suite["cases"]:
        cid = case.get("id")
        if cid in seen:
            problems.append(f"{cid}: duplicate case id")
        seen.add(cid)
        skill = skills.get(case.get("skill"))
        if skill is None:
            problems.append(f"{cid}: unknown skill {case.get('skill')!r}")
            continue
        spec = case.get("checks") or {}
        if not spec:
            problems.append(f"{cid}: no checks")
        unknown = set(spec) - BASE_CHECKS - EXTRA_CHECKS
        if unknown:
            problems.append(f"{cid}: unknown checks {sorted(unknown)}")
        if skill.schema:
            names = [n for key in FIELD_CHECKS for n in (spec.get(key) or [])]
            names += [e.get("list") for e in spec.get("element", [])]
            names += [q.get("list") for q in spec.get("quotes_from_input", [])]
            bad = sorted(set(names) - set(skill.schema.get("properties", {})))
            if bad:
                problems.append(f"{cid}: fields not in {skill.name}/schema.json: {bad}")
        try:
            build_request(case, skill, suite, grammar=True)
        except (KeyError, ValueError) as exc:
            problems.append(f"{cid}: {exc}")
    return suite, skills, problems


def type_ok(value, name):
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, TYPES[name])


def schema_problems(value, schema, path="$"):
    """Differences from a JSON schema, for the subset used in prompts/skills/*/schema.json."""
    types = schema.get("type")
    if types is not None:
        types = types if isinstance(types, list) else [types]
        if not any(type_ok(value, t) for t in types):
            return [f"{path} is not {'/'.join(types)}"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{path} is not one of {schema['enum']}"]
    out = []
    if isinstance(value, dict):
        props = schema.get("properties", {})
        out += [f"{path}.{k} missing" for k in schema.get("required", []) if k not in value]
        for k, v in value.items():
            if k in props:
                out += schema_problems(v, props[k], f"{path}.{k}")
            elif schema.get("additionalProperties") is False:
                out.append(f"{path}.{k} not allowed")
    elif isinstance(value, list):
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            out.append(f"{path} has more than {schema['maxItems']} items")
        for i, v in enumerate(value):
            out += schema_problems(v, schema.get("items", {}), f"{path}[{i}]")
    elif isinstance(value, str) and "maxLength" in schema and len(value) > schema["maxLength"]:
        out.append(f"{path} is longer than {schema['maxLength']} characters")
    return out


GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
GEMINI_THINKING_LEVEL = os.environ.get("GEMINI_THINKING_LEVEL", "MINIMAL")


def gemini_request(gemini_model, run_body, skill, grammar, api_key, timeout=30):
    """Send one skills_test request to the Gemini REST API and normalize to OpenAI-like shape."""
    msgs = run_body["messages"]
    sys_text = "\n".join(m["content"] for m in msgs if m["role"] == "system" and isinstance(m["content"], str))
    user_parts = []
    for m in msgs:
        if m["role"] != "user":
            continue
        c = m["content"]
        if isinstance(c, str):
            user_parts.append({"text": c})
        elif isinstance(c, list):
            for p in c:
                if p.get("type") == "text":
                    user_parts.append({"text": p["text"]})
                elif p.get("type") == "image_url":
                    url_val = p["image_url"]["url"]
                    header, b64 = url_val.split(",", 1)
                    mime = header.split(";")[0].replace("data:", "")
                    user_parts.append({"inlineData": {"mimeType": mime, "data": b64}})
    gen_cfg = {
        "temperature": run_body["temperature"],
        "maxOutputTokens": run_body["max_tokens"],
        "seed": run_body["seed"],
    }
    if GEMINI_THINKING_LEVEL:
        gen_cfg["thinkingConfig"] = {"thinkingLevel": GEMINI_THINKING_LEVEL}
    if grammar and skill.schema:
        gen_cfg["responseMimeType"] = "application/json"
        gen_cfg["responseJsonSchema"] = skill.schema
    payload = {
        "systemInstruction": {"parts": [{"text": sys_text}]},
        "contents": [{"role": "user", "parts": user_parts}],
        "generationConfig": gen_cfg,
    }
    url = f"{GEMINI_API_BASE}/{gemini_model}:generateContent"
    encoded = json.dumps(payload).encode("utf-8")
    max_attempts = 4
    raw = None
    for attempt in range(max_attempts):
        req = urllib.request.Request(
            url,
            data=encoded,
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = json.load(r)
            break
        except urllib.error.HTTPError as e:
            full_detail = e.read().decode("utf-8", "replace").replace(api_key, "***")
            detail = full_detail[:500]
            if e.code in (429, 503) and attempt + 1 < max_attempts:
                if "PerDay" in full_detail:
                    raise RuntimeError(f"HTTP {e.code} (daily quota): {detail}") from None
                m = re.search(r"retry in (\d+(?:\.\d+)?)s|\"retryDelay\":\s*\"(\d+)s\"", full_detail, re.I)
                wait_s = float(m.group(1) or m.group(2)) + 1.5 if m else (15.0 * (attempt + 1))
                if wait_s > 90.0:
                    raise RuntimeError(f"HTTP {e.code} (retryDelay={wait_s:.0f}s): {detail}") from None
                print(f"      [Gemini HTTP {e.code}, waiting {wait_s:.0f}s before retry {attempt + 2}/{max_attempts}...]", flush=True)
                time.sleep(wait_s)
                continue
            raise RuntimeError(f"HTTP {e.code}: {detail}") from None
        except TimeoutError:
            if attempt + 1 < max_attempts:
                print(f"      [Gemini timeout after {timeout}s, retrying {attempt + 2}/{max_attempts}...]", flush=True)
                continue
            raise

    cand = (raw.get("candidates") or [{}])[0]
    parts = (cand.get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought") and p.get("text"))
    fr_raw = (cand.get("finishReason") or "").upper()
    finish_reason = "length" if fr_raw == "MAX_TOKENS" else ("stop" if fr_raw == "STOP" else fr_raw.lower() or None)
    usage = raw.get("usageMetadata") or {}
    return {
        "choices": [{"message": {"content": text, "tool_calls": []}, "finish_reason": finish_reason}],
        "timings": {
            "prompt_n": usage.get("promptTokenCount"),
            "cache_n": usage.get("cachedContentTokenCount", 0),
            "predicted_n": usage.get("candidatesTokenCount"),
        },
    }


def sentences(text):
    """Sentences of a spoken answer: split after . ! ? … and at line breaks; markers such as [MORE]
    are not sentences, and anything after ---SIGNAL--- goes to Signal rather than TTS."""
    spoken = text.split("---SIGNAL---", 1)[0]
    spoken = re.sub(r"\[[A-Z_]+\]", " ", spoken).strip()
    return [s for s in re.split(r"(?<=[.!?…])\s+|\n+", spoken) if s.strip()]


def call_arguments(call):
    raw = call.get("function", {}).get("arguments") or ""
    try:
        return json.dumps(json.loads(raw), ensure_ascii=False)
    except (TypeError, ValueError):
        return str(raw)


def _normalized(text):
    text = re.sub(r"[„”\"']", "", text).replace("—", "-").replace("–", "-")
    return re.sub(r"\s+", " ", text).strip().rstrip(".…!?,;: ").lower()


def quoted(source, text):
    """Is source ('[Name] fragment') a verbatim fragment of a line '[Name] ...' of text?
    The orchestrator checks the sources of fact candidates the same way."""
    m = re.match(r"\s*\[([^\]]+)\]\s*(.*)", source or "", re.S)
    if not m or not _normalized(m.group(2)):
        return False
    name, fragment = m.group(1).strip(), _normalized(m.group(2))
    return any(line.startswith(f"[{name}]") and fragment in _normalized(line) for line in text.splitlines())


def quoted_anywhere(fragment, text):
    """Is fragment (without a speaker) a verbatim fragment of text?"""
    return bool(_normalized(fragment or "")) and _normalized(fragment) in _normalized(text)


def run_checks(case, skill, answer, calls, finish):
    """(description, ok) pairs: the checks of evaluate.py, the checks below and the format of the answer."""
    spec = dict(case.get("checks") or {})
    output = skill.meta["output"]
    if output == "json":
        spec.setdefault("json", True)
    res = base_checks({"checks": spec}, answer, calls)
    try:
        obj = extract_json(answer)
    except ValueError:
        obj = None
    obj = obj if isinstance(obj, dict) else None
    for p, v in spec.get("field_equals", {}).items():
        res.append((f"{p} = {json.dumps(v, ensure_ascii=False)}", obj is not None and field(obj, p) == v))
    for p, allowed in spec.get("field_in", {}).items():
        res.append((f"{p} is one of {allowed}", obj is not None and field(obj, p) in allowed))
    for p, n in spec.get("field_max_chars", {}).items():
        v = field(obj, p)
        got = len(v) if isinstance(v, str) else "no text"
        res.append((f"{p}: at most {n} characters (got {got})", isinstance(v, str) and len(v) <= n))
    for p, n in spec.get("field_max_words", {}).items():
        v = field(obj, p)
        got = len(v.split()) if isinstance(v, str) else "no text"
        res.append((f"{p}: at most {n} words (got {got})", isinstance(v, str) and len(v.split()) <= n))
    if spec.get("no_tool_call"):
        res.append(("no tool call", not calls))
    arguments = " ".join(call_arguments(c) for c in calls)
    for g in spec.get("tool_calls_contain", []):
        res.append((f"tool call arguments contain {g}", group(arguments, g)))
    if "max_sentences" in spec:
        n = len(sentences(answer))
        res.append((f"at most {spec['max_sentences']} sentences (got {n})", 0 < n <= spec["max_sentences"]))
    for q in spec.get("quotes_from_input", []):
        items = field(obj, q["list"])
        tagged = q.get("tagged", True)  # '[Name] fragment' from that speaker's line; otherwise a fragment, nulls skipped
        values = [field(el, q["field"]) for el in items] if isinstance(items, list) else []
        values = values if tagged else [v for v in values if v is not None]
        text = case.get("inputs", {}).get(q["input"], "")
        good = sum(quoted(v, text) if tagged else quoted_anywhere(v, text) for v in values)
        res.append((f"{q['list']}: every {q['field']} quoted from {q['input']} ({good}/{len(values)})",
                    good == len(values) and (bool(values) or not tagged)))
    if output == "json" and skill.schema:
        try:
            problems = schema_problems(json.loads(answer), skill.schema)
        except ValueError:
            problems = ["the answer is not a single JSON value"]
        res.append(("matches schema.json" + (f" ({'; '.join(problems[:3])})" if problems else ""), not problems))
    res.append((f"finished before max_tokens (finish_reason: {finish})", finish != "length"))
    return res


def selected_cases(suite, skills, args):
    if args.case or args.skill:
        return [c for c in suite["cases"] if c["id"] in args.case or c["skill"] in args.skill]
    return [c for c in suite["cases"] if args.model == "all" or skills[c["skill"]].meta.get("model") == args.model]


def print_request(case, body):
    print(f"===== {case['id']} ({case['skill']}), request {request_id(body)}")
    for m in body["messages"]:
        if isinstance(m["content"], list):
            parts = [p["text"] if p.get("type") == "text" else f"<image: {case.get('image')}>" for p in m["content"]]
            print(f"--- {m['role']}\n" + "\n".join(parts))
        else:
            print(f"--- {m['role']}\n{m['content']}")
    params = {k: v for k, v in body.items() if k not in ("messages", "tools", "response_format", "grammar")}
    if "tools" in body:
        params["tools"] = [t["function"]["name"] for t in body["tools"]]
    if "response_format" in body:
        params["response_format"] = "json_schema " + body["response_format"]["json_schema"]["name"]
    if "grammar" in body:
        params["grammar"] = body["grammar"].strip()
    print("--- parameters\n" + json.dumps(params, ensure_ascii=False))


def summary(cases):
    ok = sum(c["ok"] for t in cases for c in t["checks"])
    n = sum(len(t["checks"]) for t in cases)
    return ok, n


def evaluate(case, skill, run):
    """The run with its answer evaluated by the current checks (a request error stays an error)."""
    if run.get("error"):
        return {**run, "checks": [{"desc": "request error: " + run["error"], "ok": False}]}
    chk = run_checks(case, skill, run.get("answer") or "", run.get("tool_calls") or [], run.get("finish_reason"))
    return {**run, "checks": [{"desc": d, "ok": ok} for d, ok in chk]}


def runs_of(rec):
    return rec.get("runs") or [rec]


def combine(rec, runs):
    """Case record from its runs: answer and timings of the first run, checks of all runs
    (prefixed 'run N:' when the case was repeated)."""
    if len(runs) == 1:
        rec.update({k: v for k, v in runs[0].items() if k != "seed"})
        rec.pop("runs", None)
        return rec
    rec.update({k: runs[0].get(k) for k in ("answer", "tool_calls", "finish_reason", "prompt_tokens",
                                             "cached_tokens", "prompt_ms", "output_tokens", "output_ms")})
    rec["checks"] = [{"desc": f"run {i}: {c['desc']}", "ok": c["ok"]} for i, r in enumerate(runs, 1) for c in r["checks"]]
    rec["time_s"] = round(sum(r["time_s"] for r in runs), 1)
    rec["error"] = next((r["error"] for r in runs if r.get("error")), None)
    rec["runs"] = runs
    return rec


def recheck(rec, case, skill):
    """Saved result with its answers evaluated by the current checks."""
    return combine(dict(rec), [evaluate(case, skill, r) for r in runs_of(rec)])


def run_lines(date, r):
    lines = [f"{date}, {r.get('time_s')} s. Prompt: {r.get('prompt_tokens')} tokens processed, "
             f"{r.get('cached_tokens')} from cache; output {r.get('output_tokens')} tokens; "
             f"finish_reason {r.get('finish_reason')}.", ""]
    failed = [ch["desc"] for ch in r["checks"] if not ch["ok"]]
    if failed:
        lines += ["Failed:", ""] + [f"- {d}" for d in failed] + [""]
    for call in r.get("tool_calls") or []:
        lines += [f"Tool call: `{call.get('function', {}).get('name')}` `{call_arguments(call)}`", ""]
    if r.get("answer"):
        lines += ["````text", r["answer"].strip(), "````", ""]
    return lines


def write_report(path, result, suite, skills):
    """Markdown report (English) next to the results file."""
    cases = result["cases"]
    current = {}
    for case in suite["cases"]:
        if case["skill"] in skills:
            current[case["id"]] = request_id(build_request(case, skills[case["skill"]], suite, result["grammar"]))
    stale = [c["id"] for c in cases if current.get(c["id"]) != c.get("request")]
    sampling = ", ".join(f"{k} {v}" for k, v in result["sampling"].items())
    lines = [f"# Skills test: {result['name']}", "",
             f"Generated by `bench/llm/skills_test.py` from `{path.name}` ({result['updated']}). "
             f"Server: {result['server']}, model `{result['model']}`, file `{result['model_file']}`, "
             f"build {result.get('build') or 'unknown'}. Server grammar: "
             f"{'on' if result['grammar'] else 'off (JSON only from the instruction)'}. "
             f"Parallel tool calls in the chat template: {result.get('parallel_tool_calls')}. "
             f"Sampling: temperature and max_tokens from each skill, {sampling}; prompt cache on, "
             "so prompt times depend on what the server had cached.", ""]
    files = sorted({c.get("model_file") or "?" for c in cases})
    if len(files) > 1:
        lines += [f"Mixed results from several model files: {', '.join(files)}.", ""]
    lines += ["| Skill | Cases | Checks | Failed cases | Time |", "| :--- | ---: | ---: | :--- | ---: |"]
    by_skill = {}
    for c in cases:
        by_skill.setdefault(c["skill"], []).append(c)
    for name, group_cases in by_skill.items():
        ok, n = summary(group_cases)
        failed = [c["id"] for c in group_cases if not all(ch["ok"] for ch in c["checks"])]
        seconds = sum(c["time_s"] for c in group_cases)
        lines.append(f"| {name} | {len(group_cases)} | {ok}/{n} | {', '.join(failed) or '-'} | {seconds:.1f} s |")
    ok, n = summary(cases)
    failed = sum(1 for c in cases if not all(ch["ok"] for ch in c["checks"]))
    minutes = sum(c["time_s"] for c in cases) / 60
    lines.append(f"| **total** | {len(cases)} | {ok}/{n} ({100 * ok / max(n, 1):.0f}%) | {failed} | {minutes:.1f} min |")
    lines.append("")
    tested = {c["skill"] for c in suite["cases"]}
    untested = [s for s in sorted(skills) if s not in tested]
    if untested:
        lines += [f"Skills without test cases: {', '.join(untested)}.", ""]
    if stale:
        lines += [f"**Stale** (the request has changed since the run: prompt, skill metadata or test data "
                  f"edited; run these cases again): {', '.join(stale)}.", ""]
    lines += ["## Cases", ""]
    for c in cases:
        ok, n = summary([c])
        runs = runs_of(c)
        note = ", stale" if c["id"] in stale else ""
        if len(runs) > 1:
            clean = sum(all(ch["ok"] for ch in r["checks"]) for r in runs)
            note = f", {clean}/{len(runs)} runs without errors{note}"
        lines += [f"### {c['id']} ({c['skill']}): {ok}/{n}{note}", ""]
        for i, r in enumerate(runs, 1):
            if len(runs) > 1:
                lines += [f"**Run {i}** (seed {r.get('seed')})", ""]
            lines += run_lines(c["date"], r)
    path.with_suffix(".md").write_text("\n".join(lines), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="Test of Alfred's skills on a local model (bench/llm/skill_tests.json).")
    ap.add_argument("--skill", action="append", default=[], help="run the cases of this skill (repeatable)")
    ap.add_argument("--case", action="append", default=[], help="run this case (repeatable)")
    ap.add_argument("--model", choices=["continuous", "night", "gemini", "all"], default="continuous",
                    help="without --skill/--case: skills of this model (default: continuous)")
    ap.add_argument("--gemini-model", default=None,
                    help=f"use Gemini REST API with this model (or auto when --model gemini; default: {DEFAULT_GEMINI_MODEL})")
    ap.add_argument("--no-grammar", action="store_true", help="no server grammar (results saved separately)")
    ap.add_argument("--resume", action="store_true", help="skip cases saved without an error for the same request")
    ap.add_argument("--repeat", type=int, default=1, metavar="N",
                    help="run every case N times with seeds 42, 43, ... (pass rate instead of one sample)")
    ap.add_argument("--name", help="name of the results file (default: model file name)")
    ap.add_argument("--dry-run", action="store_true", help="print the requests without sending them")
    ap.add_argument("--report", action="store_true", help="only rebuild the reports from saved results")
    ap.add_argument("--recheck", action="store_true", help="apply the current checks to saved answers (no server)")
    args = ap.parse_args()

    suite, skills, problems = load_suite()
    unknown = sorted(set(args.skill) - set(skills)) + sorted(set(args.case) - {c["id"] for c in suite["cases"]})
    if args.repeat < 1:
        problems.append("--repeat must be at least 1")
    if problems or unknown:
        print("\n".join(problems + [f"unknown skill or case: {u}" for u in unknown]))
        return 2
    if args.report or args.recheck:
        cases_by_id = {c["id"]: c for c in suite["cases"]}
        for path in sorted(OUT.glob("*.json")):
            result = json.loads(path.read_text(encoding="utf-8"))
            if args.recheck:
                result["cases"] = [recheck(r, cases_by_id[r["id"]], skills[cases_by_id[r["id"]]["skill"]])
                                   if r["id"] in cases_by_id else r for r in result["cases"]]
                save(result, str(path))
            write_report(path, result, suite, skills)
            ok, n = summary(result["cases"])
            print(f"{path.with_suffix('.md')}: {ok}/{n} checks")
        return 0
    grammar = not args.no_grammar
    cases = selected_cases(suite, skills, args)
    if args.dry_run:
        for case in cases:
            print_request(case, build_request(case, skills[case["skill"]], suite, grammar))
        print(f"\n{len(cases)} requests built")
        return 0
    if not cases:
        print("No cases selected.")
        return 2

    use_gemini = args.model == "gemini" or bool(args.gemini_model)
    gemini_model = (args.gemini_model or DEFAULT_GEMINI_MODEL).strip()
    gemini_api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if use_gemini:
        if not gemini_api_key:
            print("GEMINI_API_KEY is not set in environment.")
            return 1
        alias = gemini_model
        props = {"build_info": f"Gemini REST API (thinkingLevel={GEMINI_THINKING_LEVEL or 'default'})"}
        model_file = gemini_model
        server_label = f"{GEMINI_API_BASE}/{gemini_model}"
    else:
        try:
            alias = request("/v1/models", timeout=30)["data"][0]["id"]
        except Exception as e:  # no server or not llama-server
            print(f"No model server at {URL}: {e}\nOther address: LLM_URL=... python3 bench/llm/skills_test.py")
            return 1
        try:
            props = request("/props", timeout=30)
        except Exception:
            props = {}
        model_file = Path(props.get("model_path") or alias).name
        server_label = URL
    name = args.name or (model_file[:-5] if model_file.endswith(".gguf") else model_file)
    if not grammar and not args.name:
        name += "-no-grammar"
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{name}.json"
    order = [c["id"] for c in suite["cases"]]
    saved = {}
    if path.exists():
        saved = {c["id"]: c for c in json.loads(path.read_text(encoding="utf-8"))["cases"] if c["id"] in order}
    result = {"name": name, "model": alias, "model_file": model_file, "server": server_label,
              "build": props.get("build_info"), "grammar": grammar,
              "parallel_tool_calls": (props.get("chat_template_caps") or {}).get("supports_parallel_tool_calls"),
              "sampling": SAMPLING, "updated": time.strftime("%Y-%m-%d %H:%M"), "cases": []}
    records = dict(saved)

    def store():
        result["cases"] = [records[i] for i in order if i in records]
        save(result, str(path))
        write_report(path, result, suite, skills)

    print(f"== {name}: {len(cases)} cases" + (f" x {args.repeat} runs" if args.repeat > 1 else "")
          + f", server grammar {'on' if grammar else 'off'}, {server_label}")
    done = []
    for case in cases:
        skill = skills[case["skill"]]
        body = build_request(case, skill, suite, grammar)
        rid = request_id(body)
        old = saved.get(case["id"])
        if (args.resume and old and not old.get("error") and old.get("request") == rid
                and len(runs_of(old)) >= args.repeat):
            records[case["id"]] = old = recheck(old, case, skill)
            done.append(old)
            ok, n = summary([old])
            print(f"   {case['id']:<30} saved earlier{'':<12} {ok:>3}/{n:<3}", flush=True)
            continue
        rec = {"id": case["id"], "skill": skill.name, "date": time.strftime("%Y-%m-%d %H:%M"),
               "model_file": model_file, "request": rid}
        runs = []
        for k in range(args.repeat):
            run_body = dict(body, seed=SAMPLING["seed"] + k)
            t0 = time.time()
            try:
                if use_gemini:
                    resp = gemini_request(gemini_model, run_body, skill, grammar, gemini_api_key)
                else:
                    resp = request("/v1/chat/completions", run_body)
                error = None
            except Exception as e:  # record the error instead of aborting the whole run
                resp, error = {}, str(e) or type(e).__name__
            elapsed = time.time() - t0
            choice = (resp.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            tm = resp.get("timings", {})
            run = evaluate(case, skill, {
                "seed": run_body["seed"], "answer": msg.get("content") or "", "tool_calls": msg.get("tool_calls") or [],
                "finish_reason": choice.get("finish_reason"), "time_s": round(elapsed, 1),
                "prompt_tokens": tm.get("prompt_n"), "cached_tokens": tm.get("cache_n"), "prompt_ms": tm.get("prompt_ms"),
                "output_tokens": tm.get("predicted_n"), "output_ms": tm.get("predicted_ms"), "error": error})
            runs.append(run)
            records[case["id"]] = combine(dict(rec), runs)
            store()
            ok, n = summary([run])
            label = case["id"] + (f" #{k + 1}" if args.repeat > 1 else "")
            detail = f"ERROR: {error}" if error else f"prompt {tm.get('prompt_n')} + {tm.get('cache_n')} from cache"
            print(f"   {label:<30} {skill.name:<24} {ok:>3}/{n:<3} {elapsed:6.1f} s  {detail}", flush=True)
            for ch in run["checks"]:
                if not ch["ok"] and not error:
                    print(f"      failed: {ch['desc']}", flush=True)
            if error and ("timed out" in error.lower() or elapsed >= LIMIT - 1):
                print(f"   No response for {LIMIT} s - stopping the run. After restarting the server:\n"
                      "   python3 bench/llm/skills_test.py --resume  (same options as before)", flush=True)
                return 1
        done.append(records[case["id"]])
    store()
    print("   ---")
    for skill_name in dict.fromkeys(c["skill"] for c in done):
        ok, n = summary([c for c in done if c["skill"] == skill_name])
        print(f"   {skill_name:<24} {ok:>3}/{n:<3}")
    ok, n = summary(done)
    minutes = sum(c["time_s"] for c in done) / 60
    shown = path.relative_to(HERE.parent.parent) if path.is_relative_to(HERE.parent.parent) else path
    print(f"   total: {ok}/{n} checks ({100 * ok / max(n, 1):.0f}%), {minutes:.1f} min -> {shown} and .md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
