"""Streaming LLM clients (Bocian SSE + Gemini API SSE) and incremental SentenceChunker for TTS.

Streams sentences immediately to TTS (ElevenLabs / Piper) as soon as sentence boundaries arrive,
enforcing the 3-sentence voice limit and [MORE] marker on the fly.
"""

from __future__ import annotations

import json
import os
import re
import ssl
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT / "prompts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "prompts"))

import loader as prompt_loader  # noqa: E402

from .egress import EgressGuard
from .pii import PiiMapping, PolishPiiScrubber

_SENTENCE_END_RE = re.compile(r"(.*?[.!?…])(?:\s+|$)", re.S)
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

    def _drain_sentences(self, *, flush_tail: bool) -> list[str]:
        out: list[str] = []
        while self.emitted_count < self.max_sentences:
            m = _SENTENCE_END_RE.match(self._buf)
            if not m:
                break
            sent = _CONTROL_MARKER_RE.sub("", m.group(1)).strip()
            self._buf = self._buf[m.end():]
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


@dataclass
class GeminiClient:
    """Streaming Gemini API client gated by EgressGuard + reversible Polish PII scrubbing."""

    egress: EgressGuard
    api_key: str | None = field(default_factory=lambda: os.environ.get("GEMINI_API_KEY"))
    default_model: str = "gemini-2.5-flash"
    timeout: int = 60
    pii_scrubber: PolishPiiScrubber | None = field(default_factory=PolishPiiScrubber)

    def stream_answer(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        purpose: str = "voice_answer",
        data_classes: set[str] | frozenset[str] = frozenset(),
        model: str | None = None,
    ) -> Iterator[str]:
        """Scrub Polish PII, check EgressGuard, stream from Gemini SSE, and deanonymize on the fly."""
        chosen_model = model or self.default_model
        mapping = PiiMapping()
        safe_user_prompt = user_prompt
        if self.pii_scrubber is not None:
            safe_user_prompt, mapping = self.pii_scrubber.anonymize(user_prompt, mapping)

        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": safe_user_prompt}]}],
            "generationConfig": {"temperature": 0.3, "maxOutputTokens": 300},
        }
        encoded = json.dumps(body).encode("utf-8")

        # Mandatory EgressGuard gate BEFORE checking key or opening any network socket
        self.egress.check_and_log(
            destination="gemini",
            model=chosen_model,
            purpose=purpose,
            payload_bytes=len(encoded),
            data_classes=data_classes,
        )

        if not self.api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")

        def _raw_tokens() -> Iterator[str]:
            endpoint = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{chosen_model}:streamGenerateContent?alt=sse&key={self.api_key}"
            )
            req = urllib.request.Request(
                endpoint,
                data=encoded,
                headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
            )
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                for raw_line in resp:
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
                            if part.get("text"):
                                yield part["text"]

        yield from mapping.deanonymize_stream(_raw_tokens())

    def build_skill_prompts(self, skill_name: str, inputs: Mapping[str, Any]) -> tuple[str, str, dict[str, Any] | None]:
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
    ) -> Iterator[str]:
        """Run a Gemini skill through PolishPiiScrubber + EgressGuard and stream deanonymized tokens."""
        system, user, _schema = self.build_skill_prompts(skill_name, inputs)
        yield from self.stream_answer(
            system_prompt=system,
            user_prompt=user,
            purpose=f"skill:{skill_name}",
            data_classes=data_classes,
            model=model,
        )
