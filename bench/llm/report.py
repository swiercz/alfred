#!/usr/bin/env python3
"""Summary of evaluate.py results:
- results/report.md — summary, results by category and the answers of all models for every task;
- results/report-blind.md — the same answers without model names (A, B, C… in random order), for blind
  rating of style and correctness; the key is in results/key.json (open it only after rating).
Summary also on screen. Usage: python3 bench/llm/report.py
"""
import glob
import json
import os
import random

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(HERE, "results")
tasks = {t["id"]: t for t in json.load(open(os.path.join(HERE, "tasks.json"), encoding="utf-8"))["tasks"]}
runs = [json.load(open(f, encoding="utf-8")) for f in sorted(glob.glob(os.path.join(RES, "*.json")))
        if os.path.basename(f) != "key.json"]
if not runs:
    raise SystemExit("No results in bench/llm/results - run evaluate.py first")


def summary(s):
    ts = s["tasks"]
    ok = sum(c["ok"] for t in ts for c in t["checks"])
    n = sum(len(t["checks"]) for t in ts)
    pt, pms = sum(t["prompt_tokens"] or 0 for t in ts), sum(t["prompt_ms"] or 0 for t in ts)
    ot, oms = sum(t["output_tokens"] or 0 for t in ts), sum(t["output_ms"] or 0 for t in ts)
    text = [t for t in ts if not t["tool_calls"] and t["output_ms"]]
    words, wms = sum(len(t["answer"].split()) for t in text), sum(t["output_ms"] for t in text)
    return {"ok": ok, "n": n, "time": sum(t["time_s"] for t in ts), "errors": sum(1 for t in ts if t["error"]),
            "pps": pt / pms * 1000 if pms else 0, "ops": ot / oms * 1000 if oms else 0,
            "wps": words / wms * 1000 if wms else 0}


def summary_table():
    w = ["| Model | Checks | Score | Request errors | Total time | Prompt (tokens/s) | Output (tokens/s) | Output (words/s) |",
         "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |"]
    for s in runs:
        p = summary(s)
        w.append(f"| {s['model']} | {p['ok']}/{p['n']} | {100 * p['ok'] / p['n']:.0f}% | {p['errors']} | {p['time'] / 60:.1f} min | "
                 f"{p['pps']:.1f} | {p['ops']:.1f} | {p['wps']:.1f} |")
    return w


def category_table():
    categories = list(dict.fromkeys(t["category"] for t in tasks.values()))
    w = ["| Category | " + " | ".join(s["model"] for s in runs) + " |", "| :--- |" + " :--- |" * len(runs)]
    for k in categories:
        cells = []
        for s in runs:
            t = [x for x in s["tasks"] if x["category"] == k]
            cells.append(f"{sum(c['ok'] for x in t for c in x['checks'])}/{sum(len(x['checks']) for x in t)}")
        w.append(f"| {k} | " + " | ".join(cells) + " |")
    return w


def answer(t):
    text = t["answer"] or ""
    if t["tool_calls"]:
        text += ("\n" if text else "") + "\n".join(
            f"[tool] {c.get('function', {}).get('name')}({c.get('function', {}).get('arguments')})" for c in t["tool_calls"])
    if t["error"]:
        text += f"\n[error] {t['error']}"
    return text.strip() or "(empty answer)"


def sections(names, blind):
    w = []
    order = sorted((s for s in runs if s["model"] in names), key=lambda s: names[s["model"]]) if blind else runs
    for i, (tid, task) in enumerate(tasks.items(), 1):
        w += [f"### {i}. {tid} ({task['category']})", "", "<details><summary>Prompt</summary>", "", "~~~text",
              task["prompt"], "~~~", "", "</details>", ""]
        for s in order:
            t = next((x for x in s["tasks"] if x["id"] == tid), None)
            if t is None:
                continue
            if blind:
                w.append(f"**{names[s['model']]}**")
            else:
                ok = sum(c["ok"] for c in t["checks"])
                w.append(f"**{s['model']}** — checks {ok}/{len(t['checks'])}, {t['time_s']} s")
            w += ["", "~~~text", answer(t), "~~~", ""]
            failed = [c["desc"] for c in t["checks"] if not c["ok"]]
            if failed and not blind:
                w += ["Failed: " + "; ".join(failed), ""]
    return w


header = ["# Local model comparison — results", "",
          f"Models: {', '.join(s['model'] for s in runs)}. Tasks: [tasks.json](../tasks.json). "
          "Total time covers prompt processing and generation for all tasks (without the prompt cache). "
          "A task with a request error counts as one failed check — results of models with errors are not "
          "comparable with the others.", ""]
report = header + ["## Summary", ""] + summary_table() + ["", "## By category", ""] + \
    category_table() + ["", "## Answers", ""] + sections({}, False)
with open(os.path.join(RES, "report.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(report) + "\n")

blind_runs = [s for s in runs if not s["model"].endswith("-grammar")]
letters = [chr(ord("A") + i) for i in range(len(blind_runs))]
random.shuffle(letters)
names = {s["model"]: f"Model {l}" for s, l in zip(blind_runs, letters)}
rating = ["## Rating (1–5)", "", "| Task | " + " | ".join(sorted(names.values())) + " |",
          "| :--- |" + " :--- |" * len(blind_runs)] + [f"| {tid} |" + " |" * len(blind_runs) for tid in tasks]
blind = ["# Local model comparison — blind rating", "",
         "Rate every answer for correctness, quality of Polish and conciseness on a 1–5 scale (table at the end). "
         "Model names are in key.json — open it only after rating. Runs with the JSON grammar are only in report.md.", ""] + \
    sections(names, True) + rating
with open(os.path.join(RES, "report-blind.md"), "w", encoding="utf-8") as f:
    f.write("\n".join(blind) + "\n")
with open(os.path.join(RES, "key.json"), "w", encoding="utf-8") as f:
    json.dump({v: k for k, v in names.items()}, f, ensure_ascii=False, indent=1)

print("\n".join(summary_table()) + "\n\n" + "\n".join(category_table()))
print(f"\nReports: {RES}/report.md, {RES}/report-blind.md (key: {RES}/key.json)")
