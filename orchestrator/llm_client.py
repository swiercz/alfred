"""Local LLM client and code-enforced skill guardrails (DESIGN.md 3.3.A, 3.3.B, handover sec. 5).

Connects prompts/loader.py to local llama-server endpoints (Bocian on node 1, Gemma-4-12B on node 0)
and enforces the invariants discovered during skill testing:
- JSON skills always send server-side json_schema grammar.
- L3 facts with secret_cue always route to the vault of the speaker from `source` (Fail-Safe Private).
- L3 `source` and `secret_cue` are verified verbatim against the transcript.
- Voice answers enforce max 3 sentences and [MORE] marker handling.
- Tactful by-the-way enforces the "A tak przy okazji" prefix and <= 25 words limit.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import ssl
import sys
import threading
import urllib.request
from pathlib import Path
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "prompts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "prompts"))

import loader as prompt_loader  # noqa: E402

# Skills routed to Gemma-4-12B (NUMA node 0, 24/7): L1->L2, L2->L3, consolidation, vision OCR,
# and async background message/voice-note processing (all verified 100% x3 on Gemma).
# Bocian (NUMA node 1, 24/7) stays dedicated strictly to real-time voice, HA control, Wingman,
# by-the-way, spoken morning-briefing, and relative-date.
GEMMA_SKILLS = frozenset({
    "l2-update",
    "l2-topic-change",
    "l3-facts",
    "knowledge-consolidation",
    "receipt-reading",
    "query-routing",
    "weekly-dreaming",
    "message-digest",
    "needs-action-today",
    "voice-note",
    "sentiment-summary",
})

log = logging.getLogger("alfred.llm_client")

_SPEAKER_RE = re.compile(r"^\s*\[([^\]]+)\]\s*(.*)$", re.S)


def _normalize_quote(text: str) -> str:
    cleaned = re.sub(r"[„”\"']", "", text or "").replace("—", "-").replace("–", "-")
    return re.sub(r"\s+", " ", cleaned).strip().rstrip(".…!?,;: ").lower()


def is_verbatim_source(source: str, transcript: str) -> bool:
    """Check whether `source` ('[Name] fragment') appears verbatim on that speaker's line."""
    m = _SPEAKER_RE.match(source or "")
    if not m or not _normalize_quote(m.group(2)):
        return False
    speaker, fragment = m.group(1).strip(), _normalize_quote(m.group(2))
    return any(
        line.startswith(f"[{speaker}]") and fragment in _normalize_quote(line)
        for line in transcript.splitlines()
    )


def is_verbatim_fragment(fragment: str, transcript: str) -> bool:
    """Check whether a non-empty fragment appears verbatim anywhere in the transcript."""
    norm = _normalize_quote(fragment)
    return bool(norm) and norm in _normalize_quote(transcript)


def extract_source_speaker(source: str) -> str | None:
    """Extract speaker name from '[Name] ...'."""
    m = _SPEAKER_RE.match(source or "")
    return m.group(1).strip().lower() if m else None


def resolve_l3_fact_candidate(
    fact: Mapping[str, Any],
    transcript: str,
    *,
    vault_owners: frozenset[str] = frozenset({"przemek", "marta"}),
) -> dict[str, Any]:
    """Apply DESIGN.md 3.3.B Fail-Safe Private rules to an L3 fact candidate.

    - Verifies `source` and `secret_cue` verbatim against `transcript`.
    - Any fact with `secret_cue` (verbatim or not) is forced into `PRIVATE:<speaker_from_source>`.
    - Unverified quotes are flagged with `needs_review = True`.
    """
    out = dict(fact)
    source = str(out.get("source") or "")
    secret_cue = out.get("secret_cue")
    speaker = extract_source_speaker(source)

    source_ok = is_verbatim_source(source, transcript)
    secret_ok = secret_cue is None or is_verbatim_fragment(str(secret_cue), transcript)
    out["needs_review"] = not (source_ok and secret_ok)

    if secret_cue is not None:
        # Always route secrets/surprises to the vault of the speaker who asked for secrecy (not the target)
        if speaker in vault_owners:
            out["scope"] = f"PRIVATE:{speaker}"
        else:
            out["needs_review"] = True
            if not str(out.get("scope") or "").startswith("PRIVATE:"):
                out["scope"] = "PRIVATE:przemek"
    return out


def split_sentences(text: str) -> list[str]:
    """Split spoken answer into sentences, ignoring control markers like [MORE]."""
    cleaned = re.sub(r"\[[A-Z_]+\]", " ", text or "").strip()
    return [s for s in re.split(r"(?<=[.!?…])\s+|\n+", cleaned) if s.strip()]


def enforce_voice_limits(text: str, *, max_sentences: int = 3) -> tuple[str, bool]:
    """Trim a spoken answer to at most `max_sentences` and return `(text, has_more)`."""
    has_more = "[MORE]" in (text or "")
    sents = split_sentences(text)
    if len(sents) > max_sentences:
        sents = sents[:max_sentences]
        has_more = True
    return " ".join(sents), has_more


def validate_by_the_way(text: str | None, *, max_words: int = 25) -> str | None:
    """Validate a by-the-way sentence (must start with 'A tak przy okazji' and be <= max_words)."""
    if not text:
        return None
    cleaned = " ".join(text.strip().split())
    if not cleaned.lower().startswith("a tak przy okazji"):
        return None
    if len(cleaned.split()) > max_words:
        return None
    return cleaned


class LocalLLMClient:
    """Minimal OpenAI-compatible client for local llama-server instances with per-model locks."""

    def __init__(
        self,
        *,
        continuous_url: str | None = None,
        vision_url: str | None = None,
        weekly_url: str | None = None,
        ca_file: str | None = None,
        timeout: int | None = None,
    ) -> None:
        cont = continuous_url or os.environ.get("BOCIAN_URL") or "https://172.23.0.7:8443"
        vis = vision_url or os.environ.get("GEMMA_URL") or "https://172.23.0.7:8445"
        self.urls = {"continuous": cont.rstrip("/"), "night": vis.rstrip("/")}
        w_url = weekly_url if weekly_url is not None else os.environ.get("ALFRED_WEEKLY_LLM_URL", "")
        self.weekly_url = w_url.rstrip("/") if w_url else None
        self.ca_file = ca_file
        if timeout is None:
            try:
                timeout = int(os.environ.get("ALFRED_LOCAL_LLM_TIMEOUT", "360"))
            except ValueError:
                timeout = 360
        self.timeout = max(30, int(timeout))
        self._locks = {"continuous": threading.Lock(), "night": threading.Lock(), "weekly": threading.Lock()}

    def _ssl_context(self, url: str) -> ssl.SSLContext | None:
        if not url.startswith("https://"):
            return None
        if self.ca_file:
            return ssl.create_default_context(cafile=self.ca_file)
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def build_skill_request(
        self,
        skill_name: str,
        inputs: Mapping[str, Any],
        *,
        image_path: Path | None = None,
        image_data_url: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        extra_body: Mapping[str, Any] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Build `(model_slot, payload)` for a skill from prompts/skills/."""
        skill = prompt_loader.load_skill(skill_name)
        meta = skill.meta
        system = prompt_loader.load_text("system", meta.get("system", "local-tasks"))[1]
        if meta["output"] == "tool_calls":
            system += "\n\n" + prompt_loader.render(skill.prompt, {})
            user_text = prompt_loader.render(prompt_loader.load_text("fragments", "turn-context")[1], inputs)
        else:
            user_text = prompt_loader.render(skill.prompt, inputs)

        user_content: Any = user_text
        if image_path is not None:
            mime = "image/jpeg" if image_path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
            b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
            user_content = [
                {"type": "text", "text": user_text},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
            ]
        elif image_data_url is not None:
            user_content = [
                {"type": "text", "text": user_text},
                {"type": "image_url", "image_url": {"url": image_data_url}},
            ]

        body: dict[str, Any] = {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user_content},
            ],
            "max_tokens": int(meta.get("max_tokens", 300)),
            "temperature": float(meta.get("temperature", 0.2)),
            "top_p": 1.0,
            "top_k": 0,
            "min_p": 0.1,
        }
        if meta["output"] == "tool_calls" and tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        elif skill.schema:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": skill.name, "strict": True, "schema": skill.schema},
            }
        elif skill.grammar:
            body["grammar"] = skill.grammar

        if extra_body:
            body.update(extra_body)

        slot = "night" if (skill_name in GEMMA_SKILLS or meta.get("model") == "night") else "continuous"
        return slot, body

    def _post_chat(self, url: str, body: Mapping[str, Any], *, lock_key: str) -> dict[str, Any]:
        req = urllib.request.Request(
            f"{url}/v1/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with self._locks[lock_key]:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl_context(url)) as resp:
                return json.load(resp)

    def run_skill(
        self,
        skill_name: str,
        inputs: Mapping[str, Any],
        *,
        image_path: Path | None = None,
        image_data_url: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        extra_body: Mapping[str, Any] | None = None,
        slot_override: str | None = None,
    ) -> dict[str, Any]:
        """Send a skill request to the appropriate local llama-server endpoint.

        For `weekly-dreaming`, tries `weekly_url` (Qwen3.8-Flash-Next) first when configured
        and automatically falls back to `night` (Gemma-4-12B) if unavailable.
        """
        slot, body = self.build_skill_request(
            skill_name,
            inputs,
            image_path=image_path,
            image_data_url=image_data_url,
            tools=tools,
            extra_body=extra_body,
        )
        if slot_override and slot_override in self.urls:
            slot = slot_override
        if skill_name == "weekly-dreaming" and self.weekly_url:
            try:
                return self._post_chat(self.weekly_url, body, lock_key="weekly")
            except Exception as exc:
                log.warning("Weekly model (%s) unavailable (%s); falling back to Gemma (%s)", self.weekly_url, exc, self.urls["night"])
        return self._post_chat(self.urls[slot], body, lock_key=slot)

    def warmup_bocian_kv_cache(self, *, tools_schema: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Warm Bocian's KV cache for BOTH interactive prefixes used by TurnHandler:
        1. `house-control` (local-voice + house-control rules + HA tools schema)
        2. `local-voice` (plain voice stream without tools)
        Sending exact prefixes avoids a cold ~1068-token prefill on the first live voice turn.
        """
        results: dict[str, Any] = {}
        if tools_schema:
            _, ha_body = self.build_skill_request(
                "house-control",
                {
                    "facts": "brak",
                    "speaker": "Przemek",
                    "now": "2027-01-01 08:00",
                    "presence": "Przemek",
                    "house_mode": "SOLO_PRZEMEK",
                    "mode_rules": "",
                    "question": "Cześć.",
                },
                tools=tools_schema,
            )
            ha_body["max_tokens"] = 1
            ha_body["temperature"] = 0.0
            ha_body["cache_prompt"] = True
            ha_body["id_slot"] = 1  # Dedicated KV-cache slot 1 for HA tools schema (never evicts local-voice slot 0!)
            resp = self._post_chat(self.urls["continuous"], ha_body, lock_key="continuous")
            tm = resp.get("timings") or {}
            results["house_control"] = {"prompt_n": tm.get("prompt_n"), "cache_n": tm.get("cache_n"), "id_slot": 1}

        sys_voice = prompt_loader.load_text("system", "local-voice")[1]
        voice_body = {
            "messages": [
                {"role": "system", "content": sys_voice},
                {"role": "user", "content": "Cześć."},
            ],
            "max_tokens": 1,
            "temperature": 0.0,
            "cache_prompt": True,
            "id_slot": 0,  # Dedicated KV-cache slot 0 for local-voice system prompt
        }
        resp_v = self._post_chat(self.urls["continuous"], voice_body, lock_key="continuous")
        tm_v = resp_v.get("timings") or {}
        results["local_voice"] = {"prompt_n": tm_v.get("prompt_n"), "cache_n": tm_v.get("cache_n"), "id_slot": 0}
        return results
