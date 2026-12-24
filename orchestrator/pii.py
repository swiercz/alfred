"""Polish PII Scrubber with reversible pseudonymization (defense-in-depth before Gemini egress).

Policy (DESIGN.md v2.96):
- Names, surnames, nicknames, and family kinship terms (e.g. Przemek, Marta, syn Romek, brat)
  are treated as public/non-secret and MAY be sent to Gemini (so `scrub_names=False` by default).
- Hard personal identifiers and contact details are ALWAYS scrubbed before cloud egress:
  checksum-validated PESEL & NIP, Polish IBAN/NRB, phone numbers, email addresses, and street addresses.
- Optional Microsoft Presidio (`presidio_analyzer`) NER augmentation (excluding `PERSON`) when installed.
- Streaming-safe `deanonymize_stream` restores `<TAG_N>` placeholders even when split across SSE chunks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Iterator, Sequence


_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_IBAN_PL_RE = re.compile(r"\b(?:PL\s*)?(?:\d{2}(?:\s*\d{4}){6})\b", re.IGNORECASE)
_PHONE_PL_RE = re.compile(
    r"(?<!\d)(?:\+?48[\s\-]?)?(?:[4-8]\d{2}[\s\-]?\d{3}[\s\-]?\d{3})(?!\d)"
)
_PESEL_CANDIDATE_RE = re.compile(r"(?<!\d)(\d{11})(?!\d)")
_NIP_CANDIDATE_RE = re.compile(r"(?<!\d)(\d{3}[\-\s]?\d{3}[\-\s]?\d{2}[\-\s]?\d{2}|\d{10})(?!\d)")
_ADDRESS_PL_RE = re.compile(
    r"\b(?:ul\.|ulica|al\.|aleja|os\.|osiedle|pl\.|plac)\s+[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż\-]+(?:\s+[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż\-]+)?\s+\d+[A-Za-z]?(?:/\d+)?(?:\s*,?\s*\d{2}-\d{3})?",
    re.UNICODE,
)
_PLACEHOLDER_RE = re.compile(r"<[A-Z][A-Z_]*_\d+>")
_PLACEHOLDER_PREFIX_RE = re.compile(r"<(?:[A-Z]+(?:_[A-Z0-9]+)*_?)?")


def is_valid_pesel(digits: str) -> bool:
    if len(digits) != 11 or not digits.isdigit():
        return False
    weights = (1, 3, 7, 9, 1, 3, 7, 9, 1, 3)
    s = sum(int(d) * w for d, w in zip(digits[:10], weights))
    check = (10 - (s % 10)) % 10
    return check == int(digits[10])


def is_valid_nip(raw: str) -> bool:
    digits = re.sub(r"\D", "", raw)
    if len(digits) != 10:
        return False
    weights = (6, 5, 7, 2, 3, 4, 5, 6, 7)
    s = sum(int(d) * w for d, w in zip(digits[:9], weights))
    rem = s % 11
    return rem != 10 and rem == int(digits[9])


DEFAULT_HOUSEHOLD_NAMES: tuple[str, ...] = (
    # Inflected Polish forms of household members
    "Przemek", "Przemka", "Przemkowi", "Przemkiem", "Przemku", "Przemysław", "Przemysława",
    "Marta", "Marty", "Marcie", "Martę", "Martą", "Marto",
    "Romek", "Romka", "Romkowi", "Romkiem", "Romku", "Roman", "Romana",
)


@dataclass
class PiiMapping:
    """Reversible per-turn mapping between original PII values and `<TYPE_N>` placeholders."""

    placeholder_to_original: dict[str, str] = field(default_factory=dict)
    original_to_placeholder: dict[str, str] = field(default_factory=dict)
    _counters: dict[str, int] = field(default_factory=dict)

    def get_or_create(self, entity_type: str, original: str) -> str:
        key = (entity_type, original)
        existing = self.original_to_placeholder.get(f"{entity_type}:{original}")
        if existing:
            return existing
        n = self._counters.get(entity_type, 0) + 1
        self._counters[entity_type] = n
        tag = f"<{entity_type}_{n}>"
        self.placeholder_to_original[tag] = original
        self.original_to_placeholder[f"{entity_type}:{original}"] = tag
        return tag

    def deanonymize(self, text: str) -> str:
        if not self.placeholder_to_original or "<" not in text:
            return text
        return _PLACEHOLDER_RE.sub(lambda m: self.placeholder_to_original.get(m.group(0), m.group(0)), text)

    def deanonymize_stream(self, token_iter: Iterable[str]) -> Iterator[str]:
        """Restore `<TAG_N>` placeholders incrementally across streaming SSE token chunks."""
        if not self.placeholder_to_original:
            yield from token_iter
            return
        buf = ""
        for tok in token_iter:
            buf += tok
            while buf:
                lt = buf.find("<")
                if lt == -1:
                    yield buf
                    buf = ""
                    break
                if lt > 0:
                    yield buf[:lt]
                    buf = buf[lt:]
                # buf now starts with '<'
                m = _PLACEHOLDER_RE.match(buf)
                if m is not None:
                    tag = m.group(0)
                    yield self.placeholder_to_original.get(tag, tag)
                    buf = buf[m.end() :]
                    continue
                # Wait for closing '>' only while buf can still become a valid placeholder
                if len(buf) <= 24 and _PLACEHOLDER_PREFIX_RE.fullmatch(buf):
                    break
                # This leading '<' is not a placeholder; flush up to the next '<' (if any)
                next_lt = buf.find("<", 1)
                if next_lt == -1:
                    yield buf
                    buf = ""
                    break
                yield buf[:next_lt]
                buf = buf[next_lt:]
        if buf:
            yield self.deanonymize(buf)


class PolishPiiScrubber:
    """Scrubs sensitive Polish identifiers (PESEL/NIP/IBAN/phone/email/address) before cloud egress.

    Names, surnames, nicknames, and kinship relations are public by default (`scrub_names=False`).
    """

    def __init__(
        self,
        *,
        scrub_names: bool = False,
        household_names: Sequence[str] = DEFAULT_HOUSEHOLD_NAMES,
        use_presidio: bool = False,
        presidio_language: str = "pl",
    ) -> None:
        self.scrub_names = scrub_names
        sorted_names = sorted({n.strip() for n in household_names if n.strip()}, key=len, reverse=True)
        self._names_re = (
            re.compile(r"\b(" + "|".join(re.escape(n) for n in sorted_names) + r")\b", re.IGNORECASE)
            if (scrub_names and sorted_names)
            else None
        )
        self._presidio = None
        self._presidio_lang = presidio_language
        if use_presidio:
            self._presidio = self._try_init_presidio(presidio_language)

    @staticmethod
    def _try_init_presidio(language: str):
        try:
            from presidio_analyzer import AnalyzerEngine  # noqa: PLC0415
            from presidio_analyzer.nlp_engine import NlpEngineProvider  # noqa: PLC0415

            cfg = {
                "nlp_engine_name": "spacy",
                "models": [{"lang_code": language, "model_name": "pl_core_news_md"}],
            }
            nlp_engine = NlpEngineProvider(nlp_configuration=cfg).create_engine()
            return AnalyzerEngine(nlp_engine=nlp_engine, supported_languages=[language])
        except Exception:
            return None

    def anonymize(self, text: str, mapping: PiiMapping | None = None) -> tuple[str, PiiMapping]:
        """Replace detected Polish PII with reversible `<TYPE_N>` placeholders."""
        m = mapping if mapping is not None else PiiMapping()
        if not text:
            return text, m

        out = text
        # 1. Structured identifiers first (most specific)
        out = _EMAIL_RE.sub(lambda match: m.get_or_create("EMAIL", match.group(0)), out)
        out = _IBAN_PL_RE.sub(lambda match: m.get_or_create("IBAN", match.group(0)), out)
        out = _ADDRESS_PL_RE.sub(lambda match: m.get_or_create("ADDRESS", match.group(0)), out)

        def _pesel_repl(match: re.Match[str]) -> str:
            val = match.group(1)
            return m.get_or_create("PESEL", val) if is_valid_pesel(val) else val

        out = _PESEL_CANDIDATE_RE.sub(_pesel_repl, out)

        def _nip_repl(match: re.Match[str]) -> str:
            val = match.group(1)
            return m.get_or_create("NIP", val) if is_valid_nip(val) else val

        out = _NIP_CANDIDATE_RE.sub(_nip_repl, out)
        out = _PHONE_PL_RE.sub(lambda match: m.get_or_create("PHONE", match.group(0)), out)

        # 2. Inflected household member names
        if self._names_re is not None:
            out = self._names_re.sub(lambda match: m.get_or_create("PERSON", match.group(0)), out)

        # 3. Optional Microsoft Presidio NER pass (when installed & enabled; skips PERSON when scrub_names=False)
        if self._presidio is not None:
            results = self._presidio.analyze(text=out, language=self._presidio_lang, score_threshold=0.65)
            # Replace from right to left so character offsets remain valid
            for res in sorted(results, key=lambda r: r.start, reverse=True):
                if not self.scrub_names and res.entity_type.upper() == "PERSON":
                    continue
                span = out[res.start : res.end]
                if not span or _PLACEHOLDER_RE.search(span):
                    continue
                tag = m.get_or_create(res.entity_type.upper(), span)
                out = out[: res.start] + tag + out[res.end :]

        return out, m
