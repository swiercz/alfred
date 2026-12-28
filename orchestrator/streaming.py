"""Streaming LLM clients (Bocian SSE + Gemini API SSE) and incremental SentenceChunker for TTS.

Streams sentences immediately to TTS (ElevenLabs / Piper) as soon as sentence boundaries arrive,
enforcing the 3-sentence voice limit and [MORE] marker on the fly.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence
from zoneinfo import ZoneInfo

log = logging.getLogger("alfred.streaming")

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "prompts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "prompts"))

import loader as prompt_loader  # noqa: E402

from .egress import EgressGuard
from .pii import PiiMapping, PolishPiiScrubber

_SENTENCE_PUNCT_RE = re.compile(r"[.!?…](?:\s+|$)")
_PL_ABBREV_RE = re.compile(
    r"(?:^|[\s(])(?:dr|prof|mgr|inż|hab|ul|al|os|pl|godz|nr|ok|np|tj|tzw|itd|itp|tel|m\.in|r|zł|tys|mln|mld|pkt|ust|art|poz|str|św|gen|ks|bp|abp)\.$",
    re.IGNORECASE,
)
_ORDINAL_OR_DATE_RE = re.compile(r"(?:^|[\s(])\d{1,2}\.$")
_CONTROL_MARKER_RE = re.compile(r"\[[A-Z_]+\]")
_SIGNAL_SEP = "---SIGNAL---"


@dataclass
class SentenceChunker:
    """Buffers streaming tokens and yields complete spoken sentences immediately for TTS.

    Also cleanly splits `---SIGNAL---` (DESIGN.md 1.1 / gemini-voice): everything after
    the separator is captured in `signal_tail` and NEVER read aloud by TTS.
    """

    max_sentences: int = 3
    _buf: str = ""
    emitted_count: int = 0
    has_more: bool = False
    stopped: bool = False
    in_signal_tail: bool = False
    signal_tail: str = ""
    chime_confirm: bool = False

    def feed(self, token: str) -> list[str]:
        """Feed a new token delta; returns 0+ complete sentences ready for TTS right now."""
        if not token:
            return []
        if self.in_signal_tail:
            self.signal_tail += token
            return []
        if self.stopped:
            return []

        self._buf += token
        if "[CHIME_CONFIRM]" in self._buf:
            self.chime_confirm = True
            self._buf = self._buf.replace("[CHIME_CONFIRM]", "")
        if "[MORE]" in self._buf:
            self.has_more = True
            self._buf = self._buf.replace("[MORE]", "")

        if _SIGNAL_SEP in self._buf:
            spoken_part, tail_part = self._buf.split(_SIGNAL_SEP, 1)
            self._buf = spoken_part
            self.in_signal_tail = True
            self.signal_tail = tail_part
            out = self._drain_sentences(flush_tail=True)
            self.stopped = True
            return out

        return self._drain_sentences(flush_tail=False)

    def _find_sentence_end(self, text: str) -> tuple[int, int] | None:
        """Return `(punct_end_idx, slice_next_idx)` for the first real sentence boundary,
        skipping Polish abbreviations (dr., ul., godz., np., ...) and ordinal/date numbers (7., 25.).
        """
        pos = 0
        while pos < len(text):
            m = _SENTENCE_PUNCT_RE.search(text, pos)
            if not m:
                return None
            punct_end = m.start() + 1
            after_idx = m.end()
            punct_char = text[m.start()]
            if punct_char == ".":
                prefix = text[:punct_end]
                # Require lookahead after dot when there is trailing whitespace (avoid splitting mid-token)
                if _PL_ABBREV_RE.search(prefix):
                    pos = after_idx
                    continue
                if _ORDINAL_OR_DATE_RE.search(prefix):
                    # Date or list ordinal like "7. stycznia" or "25. grudnia": skip if followed by lowercase/digit
                    rest = text[after_idx:]
                    if rest and (rest[0].islower() or rest[0].isdigit()):
                        pos = after_idx
                        continue
            return punct_end, after_idx
        return None

    def _drain_sentences(self, *, flush_tail: bool) -> list[str]:
        out: list[str] = []
        while self.emitted_count < self.max_sentences:
            found = self._find_sentence_end(self._buf)
            if found is None:
                break
            punct_end, after_idx = found
            # Wait for at least one char after a trailing abbreviation/ordinal dot if not flushing
            if not flush_tail and after_idx == len(self._buf) and self._buf.endswith("."):
                if _PL_ABBREV_RE.search(self._buf) or _ORDINAL_OR_DATE_RE.search(self._buf):
                    break
            sent = _CONTROL_MARKER_RE.sub("", self._buf[:punct_end]).strip()
            self._buf = self._buf[after_idx:]
            if sent:
                out.append(sent)
                self.emitted_count += 1
                if self.emitted_count >= self.max_sentences:
                    if self._buf.strip() and not self.in_signal_tail:
                        self.has_more = True
                    self.stopped = True
                    break
        if flush_tail and self.emitted_count < self.max_sentences:
            tail = _CONTROL_MARKER_RE.sub("", self._buf).strip()
            self._buf = ""
            if tail:
                out.append(tail)
                self.emitted_count += 1
        return out

    def flush(self) -> list[str]:
        """Flush any trailing partial sentence at end-of-stream."""
        if self.in_signal_tail:
            self.signal_tail = self.signal_tail.strip()
            return []
        if self.stopped:
            return []
        tail = _CONTROL_MARKER_RE.sub("", self._buf).strip()
        self._buf = ""
        if tail and self.emitted_count < self.max_sentences:
            self.emitted_count += 1
            return [tail]
        if tail:
            self.has_more = True
        return []


def stream_openai_sse(
    url: str,
    body: Mapping[str, Any],
    *,
    timeout: int = 120,
    ca_file: str | None = None,
) -> Iterator[str]:
    """Stream text token deltas from a local OpenAI-compatible llama-server SSE endpoint."""
    payload = dict(body, stream=True)
    req = urllib.request.Request(
        f"{url.rstrip('/')}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
    )
    ctx = None
    if url.startswith("https://"):
        if ca_file:
            ctx = ssl.create_default_context(cafile=ca_file)
        else:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE

    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            delta = (chunk.get("choices") or [{}])[0].get("delta") or {}
            content = delta.get("content")
            if content:
                yield content


def stream_sentences(token_iter: Iterator[str], *, max_sentences: int = 3) -> Iterator[str]:
    """Convert any token stream into a sentence stream ready for incremental TTS."""
    chunker = SentenceChunker(max_sentences=max_sentences)
    for tok in token_iter:
        for sent in chunker.feed(tok):
            yield sent
        if chunker.stopped:
            break
    for sent in chunker.flush():
        yield sent


DEFAULT_GEMINI_MODEL = "gemini-3.1-flash-lite"
DEFAULT_GEMINI_FALLBACK_MODEL = "gemini-3.5-flash-lite"

DEFAULT_GEMINI_VOICE_CHAIN: tuple[str, ...] = ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite")
DEFAULT_GEMINI_RESEARCH_CHAIN: tuple[str, ...] = (
    "gemini-3-flash-preview",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
)
DEFAULT_GEMINI_DEEP_CHAIN: tuple[str, ...] = (
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
)

_PURPOSE_TO_PROFILE: dict[str, str] = {
    "voice_answer": "voice_fast",
    "voice_fast": "voice_fast",
    "skill:gemini-voice-answer": "voice_fast",
    "research": "research",
    "skill:web-research-brief": "research",
    "mediator": "mediator",
    "skill:mediator-fact-check": "mediator",
    "receipt_ocr": "research",
    "product_classifier": "product_batch",
    "deep_async": "deep_async",
    "signal_deep": "deep_async",
    "dreaming": "deep_async",
    "skill:knowledge-consolidation": "deep_async",
    "skill:weekly-dreaming": "deep_async",
    "skill:l2-update": "deep_async",
}

_RETRY_DELAY_RE = re.compile(r'retry in (\d+(?:\.\d+)?)s|"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', re.IGNORECASE)
_THINKING_MIN_LOW_PREFIXES = ("gemini-3.8-", "gemini-4-", "gemini-helium")


def _parse_model_list(raw: str | None, default: Sequence[str]) -> tuple[str, ...]:
    if not raw or not raw.strip():
        return tuple(default)
    items: list[str] = []
    for part in raw.split(","):
        m = part.strip()
        if m and m not in items:
            items.append(m)
    return tuple(items) if items else tuple(default)


def thinking_level_for_model(model: str, requested: str | None) -> str | None:
    """Resolve a compatible Gemini `thinkingLevel` for `model`.

    Models like `gemini-3.8-flash` and `gemini-4-hydrogen` reject `MINIMAL` (HTTP 400)
    and require at least `LOW`; `gemma-*` models do not accept `thinkingConfig`.
    """
    if not requested:
        return None
    m = model.strip().lower()
    if m.startswith("gemma-"):
        return None
    lvl = requested.strip().upper()
    if lvl == "MINIMAL" and m.startswith(_THINKING_MIN_LOW_PREFIXES):
        return "LOW"
    return lvl


def _seconds_until_next_pt_midnight(now_ts: float) -> float:
    """Google AI Studio daily Free Tier quotas reset at midnight Pacific Time."""
    try:
        pt = ZoneInfo("America/Los_Angeles")
        now_dt = dt.datetime.fromtimestamp(now_ts, tz=pt)
        next_mid = (now_dt + dt.timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
        return max(300.0, min(90000.0, (next_mid - now_dt).total_seconds()))
    except Exception:
        return 43200.0


class GeminiModelRouter:
    """Tier-2 zero-latency, quota-aware Gemini model router (operates ONLY after local privacy gates).

    Selects ordered model chains by purpose (`voice_fast`, `research`, `mediator`, `deep_async`)
    and maintains a thread-safe circuit breaker so models hitting `429 PerDay`, `429 RPM`, `503`,
    `404`, or socket timeouts are skipped immediately without adding turn latency.
    """

    def __init__(
        self,
        *,
        profiles: Mapping[str, Sequence[str]] | None = None,
        clock: Callable[[], float] = time.time,
        transient_cooldown_s: float = 60.0,
        timeout_cooldown_s: float = 45.0,
        redis_client: Any = None,
        redis_prefix: str = "alfred:gemini:cooldown:",
    ) -> None:
        if profiles is None:
            voice_env = os.environ.get("GEMINI_VOICE_MODELS")
            if not voice_env:
                # Backward-compatible fallback to single GEMINI_MODEL / GEMINI_FALLBACK_MODEL env vars
                m1 = os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
                m2 = os.environ.get("GEMINI_FALLBACK_MODEL", DEFAULT_GEMINI_FALLBACK_MODEL).strip()
                voice_chain = tuple(dict.fromkeys(m for m in (m1, m2) if m))
            else:
                voice_chain = _parse_model_list(voice_env, DEFAULT_GEMINI_VOICE_CHAIN)
            research_chain = _parse_model_list(os.environ.get("GEMINI_RESEARCH_MODELS"), DEFAULT_GEMINI_RESEARCH_CHAIN)
            deep_chain = _parse_model_list(os.environ.get("GEMINI_DEEP_MODELS"), DEFAULT_GEMINI_DEEP_CHAIN)
            self.profiles: dict[str, tuple[str, ...]] = {
                "voice_fast": voice_chain,
                "research": research_chain,
                "mediator": research_chain,
                "product_batch": tuple(dict.fromkeys((*voice_chain, *research_chain))),
                "deep_async": deep_chain,
            }
        else:
            self.profiles = {k: tuple(dict.fromkeys(m.strip() for m in v if m.strip())) for k, v in profiles.items()}

        self._clock = clock
        self.transient_cooldown_s = float(transient_cooldown_s)
        self.timeout_cooldown_s = float(timeout_cooldown_s)
        self._redis = redis_client
        self._redis_prefix = redis_prefix
        self._lock = threading.Lock()
        self._blocked_until: dict[str, tuple[float, str]] = {}
        self._success_counts: dict[str, int] = {}
        self._failure_counts: dict[str, int] = {}

    def profile_for_purpose(self, purpose: str) -> str:
        key = (purpose or "").strip()
        if key in _PURPOSE_TO_PROFILE:
            return _PURPOSE_TO_PROFILE[key]
        if key in self.profiles:
            return key
        return "voice_fast"

    def is_blocked(self, model: str) -> bool:
        now = self._clock()
        with self._lock:
            entry = self._blocked_until.get(model)
            if entry is not None:
                if now < entry[0]:
                    return True
                del self._blocked_until[model]
        if self._redis is not None:
            try:
                raw = self._redis.get(f"{self._redis_prefix}{model}")
                if raw:
                    return True
            except Exception:
                pass
        return False

    def candidates(self, purpose: str = "voice_answer") -> list[str]:
        """Return currently healthy models for `purpose` in priority order."""
        profile = self.profile_for_purpose(purpose)
        chain = self.profiles.get(profile) or self.profiles.get("voice_fast") or DEFAULT_GEMINI_VOICE_CHAIN
        return [m for m in chain if not self.is_blocked(m)]

    def record_success(self, model: str) -> None:
        with self._lock:
            self._blocked_until.pop(model, None)
            self._success_counts[model] = self._success_counts.get(model, 0) + 1

    def record_failure(
        self,
        model: str,
        *,
        status_code: int | None = None,
        detail: str = "",
        is_timeout: bool = False,
    ) -> tuple[float, str]:
        """Put `model` into cooldown according to error type; returns `(cooldown_s, reason)`."""
        now = self._clock()
        cooldown_s = 0.0
        reason = "error"

        if is_timeout:
            cooldown_s = self.timeout_cooldown_s
            reason = "timeout"
        elif status_code == 404:
            cooldown_s = 86400.0
            reason = "not_found"
        elif status_code == 429:
            m = _RETRY_DELAY_RE.search(detail or "")
            parsed_delay = float(m.group(1) or m.group(2)) if m else 0.0
            if "PerDay" in (detail or "") or parsed_delay > 300.0:
                cooldown_s = parsed_delay if parsed_delay > 300.0 else _seconds_until_next_pt_midnight(now)
                reason = "daily_quota"
            else:
                cooldown_s = min(300.0, max(15.0, parsed_delay + 2.0) if parsed_delay > 0 else self.transient_cooldown_s)
                reason = "rpm_limit"
        elif status_code in (500, 502, 503, 504):
            cooldown_s = self.transient_cooldown_s
            reason = f"http_{status_code}"

        with self._lock:
            self._failure_counts[model] = self._failure_counts.get(model, 0) + 1
            if cooldown_s > 0:
                self._blocked_until[model] = (now + cooldown_s, reason)

        if cooldown_s > 0 and self._redis is not None:
            try:
                self._redis.setex(f"{self._redis_prefix}{model}", max(1, int(cooldown_s)), reason)
            except Exception:
                pass
        return cooldown_s, reason

    def snapshot(self) -> dict[str, Any]:
        """Return current router state for diagnostics and monitoring."""
        now = self._clock()
        with self._lock:
            active_blocks = {
                m: {"remaining_s": round(until - now, 1), "reason": reason}
                for m, (until, reason) in self._blocked_until.items()
                if until > now
            }
            return {
                "profiles": {k: list(v) for k, v in self.profiles.items()},
                "blocked": active_blocks,
                "success_counts": dict(self._success_counts),
                "failure_counts": dict(self._failure_counts),
            }


@dataclass
class GeminiClient:
    """Streaming Gemini API client gated by EgressGuard + PolishPiiScrubber + Tier-2 GeminiModelRouter."""

    egress: EgressGuard
    api_key: str | None = field(default_factory=lambda: os.environ.get("GEMINI_API_KEY"))
    default_model: str = field(
        default_factory=lambda: os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    )
    fallback_model: str | None = field(
        default_factory=lambda: os.environ.get("GEMINI_FALLBACK_MODEL", DEFAULT_GEMINI_FALLBACK_MODEL).strip() or None
    )
    thinking_level: str | None = field(
        default_factory=lambda: os.environ.get("GEMINI_THINKING_LEVEL", "MINIMAL").strip() or None
    )
    use_google_search: bool = field(
        default_factory=lambda: os.environ.get("GEMINI_ENABLE_SEARCH", "").strip().lower() in ("1", "true", "yes")
    )
    timeout: int = 10
    pii_scrubber: PolishPiiScrubber | None = field(default_factory=PolishPiiScrubber)
    router: GeminiModelRouter | None = None
    last_used_model: str | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        if self.router is None:
            # Build default Tier-2 router while honoring explicit default_model/fallback_model overrides
            env_default = os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
            env_fallback = os.environ.get("GEMINI_FALLBACK_MODEL", DEFAULT_GEMINI_FALLBACK_MODEL).strip() or None
            if self.default_model != env_default or self.fallback_model != env_fallback:
                custom_chain = tuple(dict.fromkeys(m for m in (self.default_model, self.fallback_model) if m))
                self.router = GeminiModelRouter(
                    profiles={
                        "voice_fast": custom_chain,
                        "research": custom_chain,
                        "mediator": custom_chain,
                        "deep_async": custom_chain,
                    }
                )
            else:
                self.router = GeminiModelRouter()

    def _resolve_candidates(self, *, purpose: str, explicit_model: str | None) -> list[str]:
        if explicit_model:
            return [explicit_model.strip()]
        assert self.router is not None
        return self.router.candidates(purpose)

    def stream_answer(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        purpose: str = "voice_answer",
        data_classes: set[str] | frozenset[str] = frozenset(),
        model: str | None = None,
        temperature: float = 0.3,
        max_output_tokens: int = 300,
        response_schema: Mapping[str, Any] | None = None,
        thinking_level: str | None = ...,  # type: ignore[assignment]
        use_google_search: bool | None = None,
        timeout: int | None = None,
    ) -> Iterator[str]:
        """Scrub Polish PII, check EgressGuard, route via GeminiModelRouter, stream SSE & deanonymize."""
        from .job_tracker import check_current_job_cancelled  # noqa: PLC0415

        check_current_job_cancelled()
        assert self.router is not None
        candidates = self._resolve_candidates(purpose=purpose, explicit_model=model)
        if not candidates:
            raise RuntimeError(f"All Gemini models for purpose={purpose!r} are currently in cooldown/exhausted")

        eff_timeout = max(5, int(timeout)) if timeout is not None else self.timeout

        mapping = PiiMapping()
        safe_user_prompt = user_prompt
        if self.pii_scrubber is not None:
            safe_user_prompt, mapping = self.pii_scrubber.anonymize(user_prompt, mapping)

        requested_thinking = self.thinking_level if thinking_level is ... else thinking_level
        enable_search = self.use_google_search if use_google_search is None else bool(use_google_search)

        def _build_encoded(target_model: str) -> bytes:
            gen_cfg: dict[str, Any] = {
                "temperature": float(temperature),
                "maxOutputTokens": int(max_output_tokens),
            }
            eff_thinking = thinking_level_for_model(target_model, requested_thinking)
            if eff_thinking:
                gen_cfg["thinkingConfig"] = {"thinkingLevel": eff_thinking}
            if response_schema is not None:
                gen_cfg["responseMimeType"] = "application/json"
                gen_cfg["responseJsonSchema"] = dict(response_schema)

            body: dict[str, Any] = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": safe_user_prompt}]}],
                "generationConfig": gen_cfg,
            }
            if enable_search:
                body["tools"] = [{"googleSearch": {}}]
            return json.dumps(body).encode("utf-8")

        primary_model = candidates[0]
        primary_encoded = _build_encoded(primary_model)

        # Mandatory EgressGuard gate BEFORE checking key or opening any network socket
        self.egress.check_and_log(
            destination="gemini",
            model=primary_model,
            purpose=purpose,
            payload_bytes=len(primary_encoded),
            data_classes=data_classes,
        )

        key = (self.api_key or "").strip()
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not configured")

        def _stream_single_model(target_model: str, payload: bytes) -> Iterator[str]:
            endpoint = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{target_model}:streamGenerateContent?alt=sse"
            )
            req = urllib.request.Request(
                endpoint,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "Accept": "text/event-stream",
                    "x-goog-api-key": key,
                },
            )
            with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
                for raw_line in resp:
                    check_current_job_cancelled()
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    for cand in chunk.get("candidates") or []:
                        for part in (cand.get("content") or {}).get("parts") or []:
                            if part.get("thought"):
                                continue
                            if part.get("text"):
                                yield part["text"]

        def _raw_tokens() -> Iterator[str]:
            assert self.router is not None
            last_err: str = "no Gemini models attempted"
            for idx, target_model in enumerate(candidates):
                payload = primary_encoded if idx == 0 else _build_encoded(target_model)
                if idx > 0:
                    # Audit failover outbound attempt too
                    self.egress.check_and_log(
                        destination="gemini",
                        model=target_model,
                        purpose=f"{purpose}:failover",
                        payload_bytes=len(payload),
                        data_classes=data_classes,
                    )
                emitted_any = False
                try:
                    for tok in _stream_single_model(target_model, payload):
                        emitted_any = True
                        yield tok
                    self.last_used_model = target_model
                    self.router.record_success(target_model)
                    return
                except TimeoutError:
                    cooldown_s, reason = self.router.record_failure(target_model, is_timeout=True)
                    last_err = f"Gemini timeout after {eff_timeout}s ({target_model})"
                    log.warning("%s -> cooldown %.0fs (%s)", last_err, cooldown_s, reason)
                    if emitted_any:
                        raise RuntimeError(last_err) from None
                except urllib.error.HTTPError as exc:
                    full_detail = exc.read().decode("utf-8", errors="replace").replace(key, "***")
                    detail = full_detail[:400]
                    last_err = f"Gemini HTTP {exc.code} ({target_model}): {detail}"
                    if exc.code in (404, 429, 500, 502, 503, 504):
                        cooldown_s, reason = self.router.record_failure(
                            target_model, status_code=exc.code, detail=full_detail
                        )
                        log.warning(
                            "Gemini %s failed HTTP %d (%s, cooldown %.0fs) -> trying next candidate",
                            target_model, exc.code, reason, cooldown_s,
                        )
                        if not emitted_any:
                            continue
                    raise RuntimeError(last_err) from None
            raise RuntimeError(last_err)

        yield from mapping.deanonymize_stream(_raw_tokens())

    def build_skill_prompts(
        self, skill_name: str, inputs: Mapping[str, Any]
    ) -> tuple[str, str, dict[str, Any] | None]:
        """Load a `model: gemini` skill from prompts/skills/ and return `(system, user, schema)`."""
        skill = prompt_loader.load_skill(skill_name)
        system = prompt_loader.load_text("system", skill.meta.get("system", "gemini-voice"))[1]
        user = prompt_loader.render(skill.prompt, inputs)
        return system, user, skill.schema

    def stream_skill(
        self,
        skill_name: str,
        inputs: Mapping[str, Any],
        *,
        data_classes: set[str] | frozenset[str] = frozenset(),
        model: str | None = None,
        use_google_search: bool | None = None,
        max_output_tokens: int | None = None,
        timeout: int | None = None,
    ) -> Iterator[str]:
        """Run a Gemini skill through PolishPiiScrubber + EgressGuard and stream deanonymized tokens."""
        skill = prompt_loader.load_skill(skill_name)
        system = prompt_loader.load_text("system", skill.meta.get("system", "gemini-voice"))[1]
        user = prompt_loader.render(skill.prompt, inputs)
        schema = skill.schema if skill.meta.get("output") == "json" else None
        out_tokens = int(max_output_tokens) if max_output_tokens is not None else int(skill.meta.get("max_tokens", 300))
        yield from self.stream_answer(
            system_prompt=system,
            user_prompt=user,
            purpose=f"skill:{skill_name}",
            data_classes=data_classes,
            model=model,
            temperature=float(skill.meta.get("temperature", 0.3)),
            max_output_tokens=out_tokens,
            response_schema=schema,
            use_google_search=use_google_search,
            timeout=timeout,
        )

    def run_skill(
        self,
        skill_name: str,
        inputs: Mapping[str, Any],
        *,
        data_classes: set[str] | frozenset[str] = frozenset(),
        model: str | None = None,
        use_google_search: bool | None = None,
        max_output_tokens: int | None = None,
        timeout: int | None = None,
    ) -> Any:
        """Execute a Gemini skill synchronously and return parsed JSON (for `output: json`) or text."""
        skill = prompt_loader.load_skill(skill_name)
        raw = "".join(
            self.stream_skill(
                skill_name,
                inputs,
                data_classes=data_classes,
                model=model,
                use_google_search=use_google_search,
                max_output_tokens=max_output_tokens,
                timeout=timeout,
            )
        ).strip()
        if skill.meta.get("output") == "json":
            cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw)
            return json.loads(cleaned)
        return raw

    def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        purpose: str = "product_classifier",
        data_classes: set[str] | frozenset[str] = frozenset(),
        model: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int = 3072,
        response_schema: Mapping[str, Any] | None = None,
        thinking_level: str | None = "MINIMAL",
        timeout: int = 35,
    ) -> tuple[dict[str, Any], str]:
        """Run a text-only structured JSON call on Gemini via EgressGuard + PolishPiiScrubber + GeminiModelRouter.

        Returns `(parsed_json_dict, used_model_name)` with automatic failover on 404/429/5xx/timeout.
        """
        from .job_tracker import check_current_job_cancelled  # noqa: PLC0415

        check_current_job_cancelled()
        assert self.router is not None
        candidates = self._resolve_candidates(purpose=purpose, explicit_model=model)
        if not candidates:
            raise RuntimeError(f"All Gemini models for purpose={purpose!r} are currently in cooldown/exhausted")

        mapping = PiiMapping()
        safe_user_prompt = user_prompt
        if self.pii_scrubber is not None:
            safe_user_prompt, mapping = self.pii_scrubber.anonymize(user_prompt, mapping)

        def _build_payload(target_model: str) -> bytes:
            gen_cfg: dict[str, Any] = {
                "temperature": float(temperature),
                "maxOutputTokens": int(max_output_tokens),
                "responseMimeType": "application/json",
            }
            eff_thinking = thinking_level_for_model(target_model, thinking_level)
            if eff_thinking:
                gen_cfg["thinkingConfig"] = {"thinkingLevel": eff_thinking}
            if response_schema is not None:
                gen_cfg["responseJsonSchema"] = dict(response_schema)
            body: dict[str, Any] = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": safe_user_prompt}]}],
                "generationConfig": gen_cfg,
            }
            return json.dumps(body).encode("utf-8")

        primary_model = candidates[0]
        primary_payload = _build_payload(primary_model)

        self.egress.check_and_log(
            destination="gemini",
            model=primary_model,
            purpose=purpose,
            payload_bytes=len(primary_payload),
            data_classes=data_classes,
        )

        key = (self.api_key or "").strip()
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not configured")

        eff_timeout = max(5, int(timeout or self.timeout or 35))
        last_err = "no Gemini models attempted"
        for idx, target_model in enumerate(candidates):
            check_current_job_cancelled()
            payload = primary_payload if idx == 0 else _build_payload(target_model)
            if idx > 0:
                self.egress.check_and_log(
                    destination="gemini",
                    model=target_model,
                    purpose=f"{purpose}:failover",
                    payload_bytes=len(payload),
                    data_classes=data_classes,
                )
            endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{target_model}:generateContent"
            req = urllib.request.Request(
                endpoint,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": key,
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
                    resp_obj = json.loads(resp.read().decode("utf-8", errors="replace"))
                parts_txt: list[str] = []
                for cand in resp_obj.get("candidates") or []:
                    for part in (cand.get("content") or {}).get("parts") or []:
                        if part.get("thought"):
                            continue
                        if part.get("text"):
                            parts_txt.append(str(part["text"]))
                raw_text = "".join(parts_txt).strip()
                cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw_text, flags=re.IGNORECASE | re.DOTALL).strip()
                parsed_obj: dict[str, Any] | None = None
                try:
                    p = json.loads(cleaned)
                    if isinstance(p, dict):
                        parsed_obj = p
                except ValueError:
                    m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
                    if m:
                        p = json.loads(m.group(0))
                        if isinstance(p, dict):
                            parsed_obj = p
                if not isinstance(parsed_obj, dict):
                    raise RuntimeError(f"Gemini ({target_model}) did not return JSON object: {raw_text[:160]!r}")
                self.last_used_model = target_model
                self.router.record_success(target_model)
                return parsed_obj, target_model
            except TimeoutError:
                cooldown_s, reason = self.router.record_failure(target_model, is_timeout=True)
                last_err = f"Gemini JSON timeout after {eff_timeout}s ({target_model})"
                log.warning("%s -> cooldown %.0fs (%s)", last_err, cooldown_s, reason)
                continue
            except urllib.error.HTTPError as exc:
                full_detail = exc.read().decode("utf-8", errors="replace").replace(key, "***")
                detail = full_detail[:400]
                last_err = f"Gemini HTTP {exc.code} ({target_model}): {detail}"
                if exc.code in (400, 404, 429, 500, 502, 503, 504):
                    if exc.code in (404, 429, 500, 502, 503, 504):
                        cooldown_s, reason = self.router.record_failure(
                            target_model, status_code=exc.code, detail=full_detail
                        )
                        log.warning(
                            "Gemini JSON %s HTTP %d (%s, cooldown %.0fs) -> trying next candidate",
                            target_model, exc.code, reason, cooldown_s,
                        )
                    continue
                raise RuntimeError(last_err) from None
        raise RuntimeError(last_err)

    def generate_json_with_image(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        image_b64: str,
        mime: str = "image/jpeg",
        purpose: str = "receipt_ocr",
        data_classes: set[str] | frozenset[str] = frozenset(),
        model: str | None = None,
        temperature: float = 0.0,
        max_output_tokens: int = 2048,
        response_schema: Mapping[str, Any] | None = None,
        timeout: int = 25,
    ) -> tuple[dict[str, Any], str]:
        """Run a multimodal (image + prompt) JSON extraction on Gemini through EgressGuard + GeminiModelRouter.

        Returns `(parsed_json_dict, used_model_name)` and fails over cleanly across candidate models
        on HTTP 404/429/5xx or timeouts.
        """
        assert self.router is not None
        candidates = self._resolve_candidates(purpose=purpose, explicit_model=model)
        if not candidates:
            raise RuntimeError(f"All Gemini models for purpose={purpose!r} are currently in cooldown/exhausted")

        clean_mime = (mime or "image/jpeg").split(";", 1)[0].strip().lower()
        clean_b64 = (image_b64 or "").strip()
        if clean_b64.startswith("data:") and "," in clean_b64:
            clean_b64 = clean_b64.split(",", 1)[1].strip()
        if not clean_b64:
            raise ValueError("Empty image_b64 for Gemini vision call")

        def _build_payload(target_model: str) -> bytes:
            gen_cfg: dict[str, Any] = {
                "temperature": float(temperature),
                "maxOutputTokens": int(max_output_tokens),
                "responseMimeType": "application/json",
            }
            eff_thinking = thinking_level_for_model(target_model, self.thinking_level)
            if eff_thinking:
                gen_cfg["thinkingConfig"] = {"thinkingLevel": eff_thinking}
            if response_schema is not None:
                gen_cfg["responseJsonSchema"] = dict(response_schema)
            body: dict[str, Any] = {
                "systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {"text": user_prompt},
                            {"inlineData": {"mimeType": clean_mime, "data": clean_b64}},
                        ],
                    }
                ],
                "generationConfig": gen_cfg,
            }
            return json.dumps(body).encode("utf-8")

        primary_model = candidates[0]
        primary_payload = _build_payload(primary_model)

        # Mandatory EgressGuard gate BEFORE key check or opening any network socket
        self.egress.check_and_log(
            destination="gemini",
            model=primary_model,
            purpose=purpose,
            payload_bytes=len(primary_payload),
            data_classes=data_classes,
        )

        key = (self.api_key or "").strip()
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not configured")

        eff_timeout = max(5, int(timeout or self.timeout or 25))
        last_err = "no Gemini models attempted"
        for idx, target_model in enumerate(candidates):
            payload = primary_payload if idx == 0 else _build_payload(target_model)
            if idx > 0:
                self.egress.check_and_log(
                    destination="gemini",
                    model=target_model,
                    purpose=f"{purpose}:failover",
                    payload_bytes=len(payload),
                    data_classes=data_classes,
                )
            endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{target_model}:generateContent"
            req = urllib.request.Request(
                endpoint,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": key,
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
                    resp_obj = json.loads(resp.read().decode("utf-8", errors="replace"))
                parts_txt: list[str] = []
                for cand in resp_obj.get("candidates") or []:
                    for part in (cand.get("content") or {}).get("parts") or []:
                        if part.get("thought"):
                            continue
                        if part.get("text"):
                            parts_txt.append(str(part["text"]))
                raw_text = "".join(parts_txt).strip()
                cleaned = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", raw_text, flags=re.IGNORECASE | re.DOTALL).strip()
                parsed_obj: dict[str, Any] | None = None
                try:
                    p = json.loads(cleaned)
                    if isinstance(p, dict):
                        parsed_obj = p
                except ValueError:
                    m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
                    if m:
                        p = json.loads(m.group(0))
                        if isinstance(p, dict):
                            parsed_obj = p
                if not isinstance(parsed_obj, dict):
                    raise RuntimeError(f"Gemini ({target_model}) did not return JSON object: {raw_text[:160]!r}")
                self.last_used_model = target_model
                self.router.record_success(target_model)
                return parsed_obj, target_model
            except TimeoutError:
                cooldown_s, reason = self.router.record_failure(target_model, is_timeout=True)
                last_err = f"Gemini vision timeout after {eff_timeout}s ({target_model})"
                log.warning("%s -> cooldown %.0fs (%s)", last_err, cooldown_s, reason)
                continue
            except urllib.error.HTTPError as exc:
                full_detail = exc.read().decode("utf-8", errors="replace").replace(key, "***")
                detail = full_detail[:400]
                last_err = f"Gemini HTTP {exc.code} ({target_model}): {detail}"
                if exc.code in (400, 404, 429, 500, 502, 503, 504):
                    if exc.code in (404, 429, 500, 502, 503, 504):
                        cooldown_s, reason = self.router.record_failure(
                            target_model, status_code=exc.code, detail=full_detail
                        )
                        log.warning(
                            "Gemini vision %s HTTP %d (%s, cooldown %.0fs) -> trying next candidate",
                            target_model, exc.code, reason, cooldown_s,
                        )
                    continue
                raise RuntimeError(last_err) from None
        raise RuntimeError(last_err)
