#!/usr/bin/env python3
"""Downloads official GGUF files of the Bielik models (speakleash account on Hugging Face) in the quantization
closest to Bocian (IQ3_S): IQ3_S, then IQ3_M, IQ3_XS, Q3_K_M, Q3_K_S.

When there is no official 3-bit quantization, downloads the source file (Q8_0, then BF16/F16)
to /srv/models/bielik/zrodla/<model>/ — quantize.sh makes IQ3_S from it.

Usage:
    python3 bench/llm/download.py [minitron] [bielik45] [pl-minitron] [--list] [--quant Q4_K_M]
    --list    only shows the files found, downloads nothing
    --quant   forces a specific quantization (e.g. Q4_K_M as a reference point)
Files: /srv/models/bielik/<model>/ (bench.sh and serve.sh take them from there).
"""
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request

MODELS = {
    "minitron": "Bielik-Minitron-7B-v3.0-Instruct",
    "bielik45": "Bielik-4.5B-v3.0-Instruct",
    "pl-minitron": "Bielik-PL-Minitron-7B-v3.0-Instruct",
}
PRIORITY = ["IQ3_S", "IQ3_M", "IQ3_XS", "Q3_K_M", "Q3_K_S"]
SOURCES = ["Q8_0", "BF16", "F16"]
BIELIK_DIR = "/srv/models/bielik"
API = "https://huggingface.co/api/models"


def api(url):
    with urllib.request.urlopen(url, timeout=60) as r:
        return json.load(r)


def has_quant(file_name, k):
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(k) + r"(?![A-Za-z0-9])", file_name, re.I) is not None


def gguf_files(name):
    """All .gguf files from the official GGUF repositories of the given model: [(repo, file, size)]."""
    q = urllib.parse.urlencode({"author": "speakleash", "search": name, "limit": 100})
    repos = [m["id"] for m in api(f"{API}?{q}")
             if name.lower() in m["id"].lower() and "gguf" in m["id"].lower()]
    result = []
    for r in sorted(repos, key=len):
        for s in api(f"{API}/{r}?blobs=true").get("siblings", []):
            if s["rfilename"].endswith(".gguf"):
                result.append((r, s["rfilename"], s.get("size") or 0))
    return repos, result


def pick(files, order):
    for k in order:
        hits = [p for p in files if has_quant(p[1], k) and "mmproj" not in p[1].lower()]
        if hits:
            r = hits[0][0]  # parts of one file (00001-of-0000N) are in the same repository
            return k, [p for p in hits if p[0] == r]
    return None, []


def download(files, dest):
    hf = os.path.expanduser("~/.local/bin/hf")
    hf = hf if os.path.exists(hf) else "hf"
    os.makedirs(dest, exist_ok=True)
    subprocess.run([hf, "download", files[0][0], *[p[1] for p in files], "--local-dir", dest], check=True)


def main():
    arg = sys.argv[1:]
    list_only = "--list" in arg
    forced = None
    if "--quant" in arg:
        forced = arg[arg.index("--quant") + 1]
    models = [a for a in arg if a in MODELS] or ["minitron", "bielik45"]
    for m in models:
        name = MODELS[m]
        repos, files = gguf_files(name)
        print(f"\n== {m}: {name}")
        print("   repositories: " + (", ".join(repos) or "no official GGUF repositories"))
        for r, f, s in files:
            print(f"   {s / 1e9:6.2f} GB  {r}/{f}")
        k, chosen = pick(files, [forced] if forced else PRIORITY)
        dest = f"{BIELIK_DIR}/{m}"
        if not chosen and not forced:
            k, chosen = pick(files, SOURCES)
            dest = f"{BIELIK_DIR}/zrodla/{m}"  # "zrodla" (sources): existing directory name on the VM
            if chosen:
                print(f"   no official 3-bit quantization -> source file {k} to {dest};"
                      f" then: sh bench/llm/quantize.sh {m}")
        if not chosen:
            print("   no matching file found - paste this output into the conversation")
            continue
        size = sum(p[2] for p in chosen) / 1e9
        print(f"   chosen: {k} ({size:.2f} GB) -> {dest}")
        if not list_only:
            download(chosen, dest)


if __name__ == "__main__":
    main()
