"""Dual-pass Polish Speech-to-Text (fast + accurate) with pluggable backends.

Supported backends:
- `faster-whisper`: small (fast) + large-v3 / large-v3-turbo (accurate), INT8 on CPU,
  with Polish house dictionary initial_prompt and anti-hallucination filter.
- `sherpa-onnx`: Parakeet TDT 0.6B v3 INT8 (fast) + Canary-1B-v2 INT8 (accurate)
  (docs/transkrypcja.md — fast on CPU with zero silence hallucinations).
- `tinyasr`: TelegramMessenger/TinyASR (pl-cs-sk) INT4 native Rust/C library (~38 MB,
  AVX2 SIMD, explicit `lang="pl"` lock, punctuation, context biasing).
- `mock`: deterministic backend for unit and integration tests.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

SAMPLE_RATE = 16000


# Common Whisper hallucinations on Polish silence / TV noise
_HALLUCINATION_PATTERNS = (
    re.compile(r"amara\.org", re.IGNORECASE),
    re.compile(r"napisy\s+stworzone\s+przez", re.IGNORECASE),
    re.compile(r"tłumaczenie\s+i\s+korekta", re.IGNORECASE),
    re.compile(r"dziękuj[ęe]\s+za\s+(obejrzenie|uwagę|wysłuchanie)\.?$", re.IGNORECASE),
    re.compile(r"subskrybuj(\s+kanał)?", re.IGNORECASE),
    re.compile(r"^\s*[\.\,\!\?\-\u2026]+\s*$"),
)

_WAKE_RE = re.compile(
    r"^\s*(?:(?:hej|cześć|słuchaj|ej|ok|okej|halo|panie|no|o)[\s,!.:?\-]*){0,2}"
    r"alfred(?:zie|ku|a|y)?\b[\s,:\-.!?]*",
    re.IGNORECASE,
)

_VOICE_STOP_CMD_RE = re.compile(
    r"^\s*(?:stop|cisza|cicho|przestań|przestan|wystarczy|anuluj|nie\s+mów|nie\s+mow|spokój|spokoj|dzięki\s+wystarczy)\s*[\.!\?]*$",
    re.IGNORECASE,
)

_NUMBER_OR_MONEY_RE = re.compile(
    r"\b(\d+|złot|grosz|euro|dolar|procent|stopni|godzin|minut|stów|tysi[ąa]c|dwieście|trzysta|czterysta|pięćset)\w*",
    re.IGNORECASE,
)

# Polish-first language guard for multilingual ASR backends (e.g. Parakeet TDT v3 has no language="pl" lock).
# Allows Polish with occasional English loanwords/phrases while catching Cyrillic, Czech/Slovak, German,
# French, Spanish, Italian, Dutch, Nordic, or accidental English-only misrecognitions of Polish speech.
_NON_LATIN_SCRIPT_RE = re.compile(r"[\u0400-\u04FF\u0370-\u03FF\u0590-\u05FF\u0600-\u06FF\u3040-\u30FF\u4E00-\u9FFF]")
_FOREIGN_LATIN_DIACRITIC_RE = re.compile(r"[äöüßÄÖÜěščřžýáíéúůďťňľĺŕĚŠČŘŽÝÁÍÉÚŮĎŤŇàâçèêëîïôùûñãõìòøåæőűÀÂÇÈÊËÎÏÔÙÛÑÃÕÌÒØÅÆŐŰ]")
_POLISH_DIACRITIC_RE = re.compile(r"[ąćęłńóśźżĄĆĘŁŃÓŚŹŻ]")
_POLISH_BIGRAM_RE = re.compile(r"(?:cz|sz|rz|dż|dź|prz|ść|źć|\bnie\b|\bsię\b)", re.IGNORECASE)
_WORD_RE = re.compile(r"[a-ząćęłńóśźżäöüßěščřžýáíéúůàâçèêëîïôùûñ']+", re.IGNORECASE)

# Words shared verbatim between Polish and English (do not count alone as strong Polish signal)
_AMBIGUOUS_EN_PL_WORDS = frozenset({"a", "by", "do", "go", "i", "im", "ma", "my", "no", "on", "one", "pan", "ten", "to", "was"})

_POLISH_COMMON_WORDS = frozenset({
    "a", "aby", "albo", "ale", "alfred", "alfredzie", "ani", "bardzo", "bez", "będzie", "będę", "biuro", "biurze",
    "bo", "brak", "by", "być", "był", "była", "było", "były", "chcę", "chce", "chcesz", "chyba", "ci", "cię", "co",
    "coś", "czas", "czacie", "czat", "czego", "czemu", "czy", "czym", "dalej", "daj", "dla", "dlaczego", "do", "dobry",
    "dobrze", "dodaj", "dom", "domu", "dopisz", "dziecka", "dziecko", "dzień", "dzięki", "dzisiaj", "dziś", "gdy",
    "gdzie", "go", "godzina", "godziny", "hej", "i", "ich", "ile", "im", "inny", "ja", "jak", "jaka", "jaką", "jaki",
    "jakie", "jako", "ją", "je", "jeden", "jedna", "jedno", "jego", "jej", "jest", "jestem", "jesteś", "jeszcze",
    "jeśli", "jeżeli", "już", "jutro", "kalendarz", "kalendarzu", "kiedy", "kiedyś", "kilka", "kogo", "komu", "kto",
    "ktoś", "który", "która", "które", "kuchni", "kuchnia", "kup", "kupić", "lampa", "lampę", "leki", "lepiej", "lista",
    "listy", "lub", "ma", "mają", "mam", "mamy", "marta", "marty", "masz", "mi", "miał", "miała", "mieliśmy", "mnie",
    "może", "możesz", "mój", "moja", "moje", "mów", "mówił", "mówiła", "mu", "muszę", "my", "na", "nad", "nam", "nas",
    "nasz", "nasza", "nasze", "naszej", "nawet", "nic", "nie", "niech", "niego", "niej", "nim", "niż", "no", "o", "od",
    "odhacz", "okej", "okno", "on", "ona", "one", "oni", "ono", "opuść", "oraz", "ostatnio", "otwórz", "pan", "pani",
    "pamiętasz", "pisał", "pisała", "po", "pod", "podaj", "podkręć", "podnieś", "pogoda", "pokaż", "pokoju", "polecasz",
    "polecisz", "pomóż", "powiedz", "prezent", "proszę", "prywatny", "przecież", "przed", "przedszkolu", "przemek",
    "przemka", "przez", "przy", "przyciemnij", "przypomnij", "pytanie", "rachunki", "raz", "razem", "rolety", "romek",
    "romka", "romkowi", "rozbrój", "rozjaśnij", "rozmawialiśmy", "rozmowę", "rozmowy", "salon", "salonie", "sam", "są",
    "sejf", "sejfie", "się", "skąd", "skasuj", "słuchaj", "sobie", "sprawdź", "stopni", "stopnie", "sypialni", "sypialnia",
    "szachy", "światło", "tak", "taki", "takie", "tam", "tego", "tej", "telewizor", "temat", "temu", "ten", "teraz",
    "też", "to", "tobie", "trochę", "tryb", "tu", "tutaj", "twój", "twoja", "ty", "tylko", "tym", "u", "uczulenie",
    "urodziny", "ustaliliśmy", "ustaw", "w", "wam", "was", "wcześniej", "wczoraj", "według", "wiadomości", "wiadomość",
    "więc", "wiem", "wiesz", "włącz", "woda", "wtedy", "wszystko", "wyłącz", "wyślij", "z", "za", "zakupów", "zakupy",
    "zamknij", "zamek", "zapal", "zapisz", "zapomnij", "zawsze", "ze", "zgaś", "zrób", "żeby", "że",
})

_OTHER_EU_STOPWORDS = frozenset({
    # German
    "ich", "und", "der", "die", "das", "ist", "nicht", "ein", "eine", "einen", "wir", "ihr", "auf", "mit", "für",
    "oder", "aber", "auch", "noch", "war", "haben", "sein", "bitte", "licht", "danke", "guten", "wie", "was", "wo",
    # French
    "je", "vous", "nous", "les", "des", "une", "pas", "que", "dans", "pour", "avec", "mais", "sur", "c'est", "merci",
    "bonjour", "suis", "sont", "très", "bien", "lumière",
    # Spanish / Italian
    "los", "las", "por", "pero", "como", "para", "esto", "gracias", "hola", "sono", "della", "che", "grazie", "ciao",
    # Czech / Slovak
    "jsou", "jsem", "není", "proč", "když", "proto", "který", "může", "být", "prosím", "světlo", "děkuji",
    # Dutch
    "het", "een", "van", "niet", "voor", "maar", "zijn", "dank",
})

_ENGLISH_STOPWORDS = frozenset({
    "the", "is", "are", "was", "were", "am", "have", "has", "had", "will", "would", "could", "should", "can", "did",
    "does", "don't", "doesn't", "didn't", "won't", "can't", "i'm", "you're", "it's", "that's", "there", "their",
    "they", "this", "that", "these", "those", "with", "from", "about", "into", "your", "our", "his", "her", "its",
    "what", "where", "when", "why", "who", "how", "which", "please", "thank", "thanks", "you", "and", "but", "not",
    "for", "very", "much", "good", "hello", "yeah", "yes", "okay", "turn", "switch", "light", "lights", "weather",
})


def detect_non_polish_language(text: str) -> tuple[bool, str]:
    """Detect when a multilingual ASR model (like Parakeet v3) drifted out of Polish into another language.

    Permits Polish sentences with occasional English loanwords or technical terms (e.g. "Sprawdź Docker w Home Assistant"),
    while flagging Cyrillic/non-Latin scripts, foreign European diacritics, non-Polish European stop words, or
    accidental English-only flips so `PolishGuardedSTTBackend` can immediately re-transcribe with `language="pl"`.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return False, "empty"
    if _NON_LATIN_SCRIPT_RE.search(cleaned):
        return True, "non_latin_script"
    if _FOREIGN_LATIN_DIACRITIC_RE.search(cleaned):
        return True, "foreign_diacritics"

    words = [w.lower() for w in _WORD_RE.findall(cleaned)]
    if not words:
        return False, "no_words"

    has_pl_diacritic = bool(_POLISH_DIACRITIC_RE.search(cleaned))
    pl_strong_hits = sum(1 for w in words if w in _POLISH_COMMON_WORDS and w not in _AMBIGUOUS_EN_PL_WORDS)
    pl_bigram_hits = len(_POLISH_BIGRAM_RE.findall(cleaned))
    eu_hits = sum(1 for w in words if w in _OTHER_EU_STOPWORDS)
    en_hits = sum(1 for w in words if w in _ENGLISH_STOPWORDS)

    # Clear Polish structure (Polish diacritics or >=2 unambiguous Polish words) -> accept (even with English loanwords!)
    if has_pl_diacritic or pl_strong_hits >= 2:
        if eu_hits >= 3 and pl_strong_hits == 0:
            return True, "other_eu_language"
        return False, "polish_ok"

    # Zero Polish diacritics & <=1 strong Polish word: check if output drifted to another EU language or pure English
    if eu_hits >= 2 and pl_strong_hits == 0:
        return True, "other_eu_language"
    if eu_hits >= 1 and len(words) <= 4 and pl_strong_hits == 0 and pl_bigram_hits == 0:
        return True, "short_other_eu"
    if en_hits >= 2 and pl_strong_hits == 0 and pl_bigram_hits == 0:
        return True, "english_only_drift"
    if en_hits >= 3 and en_hits > (pl_strong_hits * 2):
        return True, "english_dominant_drift"
    if len(words) >= 3 and pl_strong_hits == 0 and pl_bigram_hits == 0 and en_hits >= 1:
        return True, "no_polish_markers"
    return False, "ok"


def is_hallucination(text: str) -> bool:
    cleaned = (text or "").strip()
    if len(cleaned) < 2:
        return True
    return any(pat.search(cleaned) for pat in _HALLUCINATION_PATTERNS)


@dataclass(frozen=True)
class WakeParseResult:
    """Structured result of wake-word & voice-command parsing for continuous home listening."""

    is_wake: bool
    wake_only: bool
    is_stop: bool
    command: str
    raw_text: str


def parse_wake_utterance(text: str, *, local_wake: bool = False) -> WakeParseResult:
    """Parse an utterance for wake word ('Alfred'), standalone wake ('Alfred?'), and voice stop/barge-in."""
    cleaned = " ".join((text or "").split()).strip()
    if not cleaned:
        return WakeParseResult(is_wake=bool(local_wake), wake_only=bool(local_wake), is_stop=False, command="", raw_text="")
    m = _WAKE_RE.match(cleaned)
    if m:
        rem = cleaned[m.end() :].strip()
        rem_alnum = re.sub(r"[\s\.\,\!\?\-–—:;\"'„”]+", "", rem)
        if not rem_alnum:
            return WakeParseResult(is_wake=True, wake_only=True, is_stop=False, command="", raw_text=cleaned)
        return WakeParseResult(
            is_wake=True,
            wake_only=False,
            is_stop=bool(_VOICE_STOP_CMD_RE.match(rem)),
            command=rem,
            raw_text=cleaned,
        )
    if local_wake:
        rem_alnum = re.sub(r"[\s\.\,\!\?\-–—:;\"'„”]+", "", cleaned)
        return WakeParseResult(
            is_wake=True,
            wake_only=not bool(rem_alnum),
            is_stop=bool(_VOICE_STOP_CMD_RE.match(cleaned)),
            command=cleaned if rem_alnum else "",
            raw_text=cleaned,
        )
    return WakeParseResult(
        is_wake=False,
        wake_only=False,
        is_stop=bool(_VOICE_STOP_CMD_RE.match(cleaned)),
        command=cleaned,
        raw_text=cleaned,
    )


def detect_wake_word(text: str, *, local_wake: bool = False) -> tuple[bool, str]:
    """Return (is_wake, stripped_command_text)."""
    res = parse_wake_utterance(text, local_wake=local_wake)
    return res.is_wake, (res.command or res.raw_text)


class PolishHouseDictionary:
    """Household vocabulary for STT prompting and light post-STT canonicalization (F26)."""

    DEFAULT_TERMS = (
        "Alfred",
        "Przemek",
        "Marta",
        "Romek",
        "salon",
        "kuchnia",
        "biuro",
        "sypialnia",
        "przedpokój",
        "rolety",
        "klimatyzacja",
        "światło",
        "żyrandol",
        "Home Assistant",
        "WhatsApp",
        "Messenger",
        "Signal",
        "Docker",
        "Wi-Fi",
        "Bluetooth",
        "Spotify",
        "YouTube",
        "Denon",
        "Nuki",
        "Maple Bear",
        "Biedronka",
        "Lidl",
        "Żabka",
    )

    DEFAULT_FIXES = (
        (re.compile(r"\b(?:alfret|alfręd|alferd)\b", re.IGNORECASE), "Alfred"),
        (re.compile(r"\bpszemek\b", re.IGNORECASE), "Przemek"),
        (re.compile(r"\bromek\b", re.IGNORECASE), "Romek"),
        (re.compile(r"\b(?:łocap|łotsap|wotsap)(ie|a|em|u)?\b", re.IGNORECASE), lambda m: "WhatsApp" + (m.group(1) or "")),
        (re.compile(r"\bmesendżer(ze|a|em|owi)?\b", re.IGNORECASE), lambda m: "Messenger" + (m.group(1) or "")),
    )

    def __init__(
        self,
        terms: Sequence[str] = DEFAULT_TERMS,
        fixes: Sequence[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]]] = DEFAULT_FIXES,
    ) -> None:
        self.terms = tuple(terms)
        self.fixes = tuple(fixes)

    def initial_prompt(self) -> str:
        """Short Polish-first prompt biasing Whisper toward Polish with occasional English loanwords."""
        return (
            "Rozmowa domowa po polsku z możliwymi sporadycznymi zapożyczeniami lub krótkimi wstawkami po angielsku. "
            "Imiona i nazwy: " + ", ".join(self.terms) + "."
        )

    def normalize(self, text: str) -> str:
        out = " ".join((text or "").split())
        # Strip stray leading dialogue/list dashes produced by ASR (e.g. "- Opowiedz coś..." -> "Opowiedz coś..."),
        # while preserving negative numbers like "-5 stopni".
        out = re.sub(r"^[\-–—•*]+\s+(?=[^\d])", "", out)
        # Collapse accidental immediate stutter repeats of short Polish prepositions/conjunctions (e.g. "o o" -> "o")
        out = re.sub(r"\b(a|i|o|w|z|u|do|na|po|ze|co)\s+\1\b", r"\1", out, flags=re.IGNORECASE)
        for pat, repl in self.fixes:
            out = pat.sub(repl, out)
        return out


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    model: str
    confidence: float  # 0.0..1.0
    latency_ms: float
    is_hallucination: bool = False


class STTBackend(Protocol):
    model_name: str

    def transcribe(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult: ...


class MockSTTBackend:
    """Deterministic STT backend for tests."""

    def __init__(
        self,
        model_name: str,
        fn: Callable[[bytes], tuple[str, float]] | None = None,
    ) -> None:
        self.model_name = model_name
        self._fn = fn or (lambda _pcm: ("Przykładowa wypowiedź po polsku.", 0.92))
        self.calls: int = 0

    def transcribe(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult:
        t0 = time.monotonic()
        self.calls += 1
        text, conf = self._fn(pcm16)
        elapsed = (time.monotonic() - t0) * 1000.0
        return TranscriptionResult(
            text=text,
            model=self.model_name,
            confidence=conf,
            latency_ms=elapsed,
            is_hallucination=is_hallucination(text),
        )


class PolishGuardedSTTBackend:
    """Fast multilingual STT (Parakeet ~0.4s) guarded by an automatic Polish-locked Whisper fallback.

    On standard Polish speech (including Polish with English loanwords/phrases), returns Parakeet's
    ~400 ms output immediately. Whenever Parakeet drifts into another language (Cyrillic, Czech/Slovak,
    German, French, Spanish, or accidental English-only hallucination) or returns empty on audible speech,
    re-transcribes immediately with `fallback` (`FasterWhisperBackend` locked to `language="pl"`).
    """

    def __init__(
        self,
        *,
        primary: STTBackend,
        fallback: STTBackend | None = None,
        fallback_factory: Callable[[], STTBackend | None] | None = None,
        dictionary: PolishHouseDictionary | None = None,
    ) -> None:
        self.primary = primary
        self._fallback = fallback
        self._fallback_factory = fallback_factory
        self.dictionary = dictionary or PolishHouseDictionary()
        self.model_name = f"{primary.model_name}+pl-guard"

    def _get_fallback(self) -> STTBackend | None:
        if self._fallback is None and self._fallback_factory is not None:
            self._fallback = self._fallback_factory()
        return self._fallback

    def transcribe(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult:
        res = self.primary.transcribe(pcm16, language=language or "pl")
        if language and language.lower() != "pl":
            return res

        wrong_lang, reason = detect_non_polish_language(res.text)
        empty_on_audio = (not res.text.strip() or res.is_hallucination) and len(pcm16) >= SAMPLE_RATE  # >= 0.5 s audio
        if not wrong_lang and not empty_on_audio:
            return res

        fb = self._get_fallback()
        if fb is None:
            return res

        fb_res = fb.transcribe(pcm16, language="pl")
        cleaned = self.dictionary.normalize(fb_res.text)
        tag = reason if wrong_lang else "empty_rescue"
        return TranscriptionResult(
            text=cleaned,
            model=f"{fb_res.model} (pl-guard:{tag})",
            confidence=fb_res.confidence,
            latency_ms=res.latency_ms + fb_res.latency_ms,
            is_hallucination=fb_res.is_hallucination or is_hallucination(cleaned),
        )


def parse_cpu_list(spec: str) -> set[int]:
    """Parse Linux cpuset syntax like '10-11', '12,13,14,15', or '0-4,16' into a set of CPU IDs."""
    out: set[int] = set()
    for part in (spec or "").split(","):
        p = part.strip()
        if not p:
            continue
        if "-" in p:
            a, b = p.split("-", 1)
            lo, hi = int(a.strip()), int(b.strip())
            if lo <= hi:
                out.update(range(lo, hi + 1))
        else:
            out.add(int(p))
    return out


def apply_thread_cpu_affinity(spec: str) -> list[int]:
    """Pin the calling OS thread (and any worker threads it subsequently spawns) to `spec` CPUs.

    Safely intersects with the container's allowed cpuset so tests/non-Linux hosts never fail.
    """
    want = parse_cpu_list(spec)
    if not want or not hasattr(os, "sched_setaffinity") or not hasattr(os, "sched_getaffinity"):
        return []
    try:
        allowed = set(os.sched_getaffinity(0))
        eff = sorted(want & allowed)
        if eff:
            os.sched_setaffinity(0, set(eff))
            return eff
    except OSError:
        pass
    return []


class FasterWhisperBackend:
    """CPU INT8 faster-whisper backend tuned for Polish accuracy, low hallucinations, and 30s batch packing."""

    def __init__(
        self,
        model_size_or_path: str = "small",
        *,
        compute_type: str = "int8",
        cpu_threads: int = 4,
        beam_size: int = 1,
        download_root: str | None = None,
        dictionary: PolishHouseDictionary | None = None,
    ) -> None:
        from faster_whisper import WhisperModel  # noqa: PLC0415
        import numpy as np  # noqa: PLC0415

        self._np = np
        self.model_name = f"faster-whisper:{model_size_or_path}"
        self.beam_size = beam_size
        self.dictionary = dictionary or PolishHouseDictionary()
        self._model = WhisperModel(
            model_size_or_path,
            device="cpu",
            compute_type=compute_type,
            cpu_threads=cpu_threads,
            download_root=download_root or os.environ.get("ALFRED_STT_MODELS_DIR", "/srv/models/stt"),
        )

    def transcribe(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult:
        t0 = time.monotonic()
        audio = self._np.frombuffer(pcm16, dtype=self._np.int16).astype(self._np.float32) / 32768.0
        # Audio from Edge/Browser VAD is already segmented (1-15s): skip redundant Silero VAD & timestamps
        # on short clips, keeping internal vad_filter only for long (>25s) unsegmented voice notes.
        use_vad = len(audio) > SAMPLE_RATE * 25
        segments, _info = self._model.transcribe(
            audio,
            language=language or "pl",
            task="transcribe",
            beam_size=self.beam_size,
            vad_filter=use_vad,
            vad_parameters={"min_silence_duration_ms": 350} if use_vad else None,
            without_timestamps=not use_vad,
            no_speech_threshold=0.6,
            compression_ratio_threshold=2.2,
            log_prob_threshold=-1.0,
            condition_on_previous_text=False,
            initial_prompt=self.dictionary.initial_prompt(),
        )
        texts: list[str] = []
        logprobs: list[float] = []
        for seg in segments:
            t = (seg.text or "").strip()
            if t and not is_hallucination(t):
                texts.append(t)
                if getattr(seg, "avg_logprob", None) is not None:
                    logprobs.append(float(seg.avg_logprob))

        raw_text = self.dictionary.normalize(" ".join(texts))
        if logprobs:
            avg_lp = sum(logprobs) / len(logprobs)
            conf = max(0.0, min(1.0, 1.0 + avg_lp / 1.5))
        else:
            conf = 0.0
        elapsed = (time.monotonic() - t0) * 1000.0
        return TranscriptionResult(
            text=raw_text,
            model=self.model_name,
            confidence=conf,
            latency_ms=elapsed,
            is_hallucination=is_hallucination(raw_text),
        )

    def transcribe_batch(
        self,
        pcm_list: Sequence[bytes],
        *,
        language: str = "pl",
        gap_s: float = 0.80,
    ) -> list[TranscriptionResult]:
        """Pack multiple short post-VAD utterances into ONE 30 s Whisper encoder window (4x-6x faster on CPU!).

        Because Whisper always pads inputs < 30 s to 30.0 s in its encoder, concatenating N queued
        utterances with `gap_s` silence separators and splitting back via `word_timestamps=True`
        amortizes the 32-layer encoder across all N utterances while also giving Whisper real
        conversational context (eliminating short-clip hallucinations).
        """
        if not pcm_list:
            return []
        if len(pcm_list) == 1:
            return [self.transcribe(pcm_list[0], language=language)]

        t0 = time.monotonic()
        np = self._np
        gap_samples = int(SAMPLE_RATE * gap_s)
        gap_arr = np.zeros(gap_samples, dtype=np.float32)

        chunks: list[object] = []
        spans: list[tuple[float, float]] = []
        cur = 0.0
        for idx, pcm in enumerate(pcm_list):
            arr = np.frombuffer(pcm[: len(pcm) - (len(pcm) % 2)], dtype=np.int16).astype(np.float32) / 32768.0
            dur = len(arr) / float(SAMPLE_RATE)
            spans.append((cur, cur + dur))
            chunks.append(arr)
            cur += dur
            if idx < len(pcm_list) - 1:
                chunks.append(gap_arr)
                cur += gap_s

        packed = np.concatenate(chunks)
        segments, _info = self._model.transcribe(
            packed,
            language=language or "pl",
            task="transcribe",
            beam_size=self.beam_size,
            vad_filter=False,
            word_timestamps=True,
            no_speech_threshold=0.6,
            compression_ratio_threshold=2.2,
            log_prob_threshold=-1.0,
            condition_on_previous_text=False,
            initial_prompt=self.dictionary.initial_prompt(),
        )

        buckets: list[list[str]] = [[] for _ in pcm_list]
        lp_buckets: list[list[float]] = [[] for _ in pcm_list]

        def _assign_span(mid_t: float) -> int:
            best_i = 0
            best_dist = float("inf")
            for i, (s0, s1) in enumerate(spans):
                if s0 <= mid_t <= s1:
                    return i
                d = min(abs(mid_t - s0), abs(mid_t - s1))
                if d < best_dist:
                    best_dist = d
                    best_i = i
            return best_i

        for seg in segments:
            seg_lp = getattr(seg, "avg_logprob", None)
            words = getattr(seg, "words", None) or []
            if words:
                for w in words:
                    wt = getattr(w, "word", "") or ""
                    if not wt.strip():
                        continue
                    w_start = float(getattr(w, "start", seg.start))
                    w_end = float(getattr(w, "end", seg.end))
                    bi = _assign_span(0.5 * (w_start + w_end))
                    buckets[bi].append(wt)
                    if seg_lp is not None:
                        lp_buckets[bi].append(float(seg_lp))
            else:
                st = (seg.text or "").strip()
                if st and not is_hallucination(st):
                    bi = _assign_span(0.5 * (float(seg.start) + float(seg.end)))
                    buckets[bi].append(" " + st)
                    if seg_lp is not None:
                        lp_buckets[bi].append(float(seg_lp))

        total_ms = (time.monotonic() - t0) * 1000.0
        amort_ms = total_ms / max(1, len(pcm_list))
        out: list[TranscriptionResult] = []
        for i in range(len(pcm_list)):
            joined = "".join(buckets[i]).strip()
            cleaned = self.dictionary.normalize(joined)
            lps = lp_buckets[i]
            conf = max(0.0, min(1.0, 1.0 + (sum(lps) / len(lps)) / 1.5)) if lps else 0.0
            out.append(
                TranscriptionResult(
                    text=cleaned,
                    model=self.model_name,
                    confidence=conf,
                    latency_ms=amort_ms,
                    is_hallucination=is_hallucination(cleaned),
                )
            )
        return out


class SherpaOnnxBackend:
    """CPU INT8 sherpa-onnx backend (Parakeet TDT 0.6B v3 / Canary-1B-v2, docs/transkrypcja.md)."""

    def __init__(
        self,
        *,
        model_name: str,
        model_dir: str,
        model_type: str = "transducer",
        num_threads: int = 4,
        dictionary: PolishHouseDictionary | None = None,
    ) -> None:
        import numpy as np  # noqa: PLC0415
        import sherpa_onnx  # noqa: PLC0415

        self._np = np
        self.model_name = f"sherpa-onnx:{model_name}"
        self.dictionary = dictionary or PolishHouseDictionary()

        if model_type == "nemo_canary":
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_nemo_canary(
                encoder=os.path.join(model_dir, "encoder.int8.onnx"),
                decoder=os.path.join(model_dir, "decoder.int8.onnx"),
                tokens=os.path.join(model_dir, "tokens.txt"),
                src_lang="pl",
                tgt_lang="pl",
                num_threads=num_threads,
            )
        else:
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=os.path.join(model_dir, "encoder.int8.onnx"),
                decoder=os.path.join(model_dir, "decoder.int8.onnx"),
                joiner=os.path.join(model_dir, "joiner.int8.onnx"),
                tokens=os.path.join(model_dir, "tokens.txt"),
                model_type="nemo_transducer",
                num_threads=num_threads,
            )

    def transcribe(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult:
        t0 = time.monotonic()
        audio = self._np.frombuffer(pcm16, dtype=self._np.int16).astype(self._np.float32) / 32768.0
        stream = self._recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, audio)
        self._recognizer.decode_stream(stream)
        text = self.dictionary.normalize(stream.result.text or "")
        elapsed = (time.monotonic() - t0) * 1000.0
        # Transducers don't hallucinate on silence; baseline confidence 0.85 when non-empty
        conf = 0.85 if text else 0.0
        return TranscriptionResult(
            text=text,
            model=self.model_name,
            confidence=conf,
            latency_ms=elapsed,
            is_hallucination=is_hallucination(text),
        )


def _join_tinyasr_words(words: Sequence[Mapping[str, Any]]) -> str:
    """Join TinyASR JSON word tokens (`{"text", "start", "end", "join"?}`) into clean Polish text."""
    parts: list[str] = []
    for w in words:
        tok = str(w.get("text") or "")
        if not tok:
            continue
        if tok in ("\n", "\n\n"):
            if parts:
                parts.append(" ")
            continue
        if w.get("join") and parts:
            parts.append(tok)
        elif not parts:
            parts.append(tok)
        else:
            parts.append(" " + tok)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


class TinyAsrBackend:
    """TelegramMessenger/TinyASR native INT4 CPU backend via ctypes (`libtinyasr.so`).

    Loads a packed `.tzf` INT4 Zipformer/Zapformer model (e.g. `pl-cs-sk.tzf`, ~38 MB),
    Silero VAD ONNX, and optional `tinypar.tpar` directly via `tinyasr_load_file()`.
    Enforces a single explicit language code (default `"pl"` so `pl-cs-sk` never drifts
    into Czech or Slovak) and passes Alfred's Polish house vocabulary via context biasing.
    """

    def __init__(
        self,
        *,
        model_name: str = "tinyasr-pl-cs-sk",
        model_dir: str,
        tzf_filename: str = "pl-cs-sk.tzf",
        vad_filename: str = "silero_vad.onnx",
        lib_filename: str = "libtinyasr.so",
        para_filename: str = "tinypar.tpar",
        num_threads: int = 2,
        beam_size: int = 4,
        default_language: str = "pl",
        dictionary: PolishHouseDictionary | None = None,
    ) -> None:
        import numpy as np  # noqa: PLC0415

        self._np = np
        self.model_name = f"tinyasr:{model_name}"
        self.model_dir = str(model_dir)
        self.default_language = (default_language or "pl").strip().lower() or "pl"
        self.beam_size = max(1, min(int(beam_size or 4), 8))
        self.num_threads = max(1, min(int(num_threads or 2), 8))
        self.dictionary = dictionary or PolishHouseDictionary()
        self._lock = threading.Lock()
        self._models_ptr = None
        self._lib = None

        lib_path = os.path.join(model_dir, lib_filename)
        tzf_path = os.path.join(model_dir, tzf_filename)
        vad_path = os.path.join(model_dir, vad_filename)
        if not os.path.isfile(vad_path):
            parent_vad = os.path.join(os.path.dirname(os.path.abspath(model_dir)), "silero_vad.onnx")
            if os.path.isfile(parent_vad):
                vad_path = parent_vad
        if not os.path.isfile(lib_path):
            raise FileNotFoundError(f"TinyASR native library not found: {lib_path}")
        if not os.path.isfile(tzf_path):
            raise FileNotFoundError(f"TinyASR model file not found: {tzf_path}")
        if not os.path.isfile(vad_path):
            raise FileNotFoundError(f"TinyASR Silero VAD file not found: {vad_path}")

        lib = ctypes.CDLL(lib_path)
        self._configure_ctypes(lib)
        self._lib = lib

        err_buf = ctypes.create_string_buffer(512)
        m_ptr = lib.tinyasr_load_file(
            tzf_path.encode("utf-8"),
            vad_path.encode("utf-8"),
            err_buf,
            len(err_buf),
        )
        if not m_ptr:
            reason = err_buf.value.decode("utf-8", errors="replace") or "unknown load error"
            raise RuntimeError(f"tinyasr_load_file failed ({tzf_path}): {reason}")
        self._models_ptr = m_ptr

        lib.tinyasr_set_threads(m_ptr, ctypes.c_uint32(self.num_threads))

        para_path = os.path.join(model_dir, para_filename)
        if os.path.isfile(para_path):
            err_p = ctypes.create_string_buffer(256)
            lib.tinyasr_set_para_file(m_ptr, para_path.encode("utf-8"), err_p, len(err_p))

        # Precompute context biasing string from PolishHouseDictionary terms (excluding generic prompt prose)
        terms = list(getattr(self.dictionary, "extra_terms", ()) or ())
        base_terms = ["Alfred", "Przemek", "Marta", "Romek", "Home Assistant", "Signal", "WhatsApp", "Messenger"]
        merged_terms = list(dict.fromkeys([*base_terms, *terms]))
        self._context_title = ", ".join(merged_terms).encode("utf-8")

    @staticmethod
    def _configure_ctypes(lib: ctypes.CDLL) -> None:
        lib.tinyasr_version.argtypes = []
        lib.tinyasr_version.restype = ctypes.c_uint32

        lib.tinyasr_load_file.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t]
        lib.tinyasr_load_file.restype = ctypes.c_void_p

        lib.tinyasr_set_para_file.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t]
        lib.tinyasr_set_para_file.restype = ctypes.c_int

        lib.tinyasr_free.argtypes = [ctypes.c_void_p]
        lib.tinyasr_free.restype = None

        lib.tinyasr_set_threads.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        lib.tinyasr_set_threads.restype = None

        lib.tinyasr_file_new.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_uint32,
            ctypes.c_char_p,
            ctypes.c_size_t,
        ]
        lib.tinyasr_file_new.restype = ctypes.c_void_p

        lib.tinyasr_file_set_context.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_float,
        ]
        lib.tinyasr_file_set_context.restype = None

        lib.tinyasr_file_push.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float), ctypes.c_size_t]
        lib.tinyasr_file_push.restype = None

        lib.tinyasr_file_finish.argtypes = [ctypes.c_void_p]
        lib.tinyasr_file_finish.restype = None

        lib.tinyasr_file_next.argtypes = [ctypes.c_void_p]
        lib.tinyasr_file_next.restype = ctypes.c_char_p

        lib.tinyasr_file_free.argtypes = [ctypes.c_void_p]
        lib.tinyasr_file_free.restype = None

    def close(self) -> None:
        with self._lock:
            if self._models_ptr and self._lib is not None:
                try:
                    self._lib.tinyasr_free(self._models_ptr)
                except Exception:
                    pass
                self._models_ptr = None

    def __del__(self) -> None:
        self.close()

    def _resolve_lang(self, language: str | None) -> str:
        raw = (language or self.default_language or "pl").strip().lower()
        if raw in ("pl", "cs", "sk"):
            return raw
        return self.default_language

    def transcribe(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult:
        t0 = time.monotonic()
        n_bytes = len(pcm16) - (len(pcm16) % 2)
        if n_bytes <= 0 or not self._models_ptr or self._lib is None:
            return TranscriptionResult(text="", model=self.model_name, confidence=0.0, latency_ms=0.0)

        np = self._np
        raw_audio = np.frombuffer(pcm16[:n_bytes], dtype=np.int16).astype(np.float32) / 32768.0
        # Pad with 200 ms leading + 300 ms trailing silence so TinyASR's internal Silero VAD
        # cleanly opens & closes speech boundaries even on tight post-VAD clips.
        pad_pre = np.zeros(int(SAMPLE_RATE * 0.20), dtype=np.float32)
        pad_post = np.zeros(int(SAMPLE_RATE * 0.30), dtype=np.float32)
        audio = np.ascontiguousarray(np.concatenate([pad_pre, raw_audio, pad_post]), dtype=np.float32)

        lang_b = self._resolve_lang(language).encode("utf-8")
        all_words: list[dict[str, Any]] = []

        with self._lock:
            if not self._models_ptr:
                return TranscriptionResult(text="", model=self.model_name, confidence=0.0, latency_ms=0.0)
            lib = self._lib
            err_buf = ctypes.create_string_buffer(512)
            f_ptr = lib.tinyasr_file_new(
                self._models_ptr,
                lang_b,
                ctypes.c_uint32(self.beam_size),
                err_buf,
                len(err_buf),
            )
            if not f_ptr:
                reason = err_buf.value.decode("utf-8", errors="replace") or "tinyasr_file_new failed"
                raise RuntimeError(f"TinyASR init error (lang={lang_b.decode()}): {reason}")
            try:
                if self._context_title:
                    lib.tinyasr_file_set_context(f_ptr, self._context_title, None, None, ctypes.c_float(1.5))

                # Push in 2-second chunks (32000 float32 samples) and drain ready JSON pieces
                chunk_size = SAMPLE_RATE * 2
                total = len(audio)
                for offset in range(0, total, chunk_size):
                    chunk = np.ascontiguousarray(audio[offset : offset + chunk_size], dtype=np.float32)
                    c_ptr = chunk.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
                    lib.tinyasr_file_push(f_ptr, c_ptr, ctypes.c_size_t(len(chunk)))
                    while True:
                        raw_json = lib.tinyasr_file_next(f_ptr)
                        if not raw_json:
                            break
                        piece = json.loads(raw_json.decode("utf-8", errors="replace"))
                        if isinstance(piece, list):
                            all_words.extend(w for w in piece if isinstance(w, dict))

                lib.tinyasr_file_finish(f_ptr)
                while True:
                    raw_json = lib.tinyasr_file_next(f_ptr)
                    if not raw_json:
                        break
                    piece = json.loads(raw_json.decode("utf-8", errors="replace"))
                    if isinstance(piece, list):
                        all_words.extend(w for w in piece if isinstance(w, dict))
            finally:
                lib.tinyasr_file_free(f_ptr)

        text = self.dictionary.normalize(_join_tinyasr_words(all_words))
        elapsed = (time.monotonic() - t0) * 1000.0
        conf = 0.86 if text else 0.0
        return TranscriptionResult(
            text=text,
            model=self.model_name,
            confidence=conf,
            latency_ms=elapsed,
            is_hallucination=is_hallucination(text),
        )


@dataclass(frozen=True)
class DualPassPolicy:
    """Decides when an utterance should be queued for the accurate 2nd-pass STT model."""

    mode: str = "always"  # "always" (max Polish accuracy in background) | "selective"
    min_refine_ms: int = 800
    confidence_threshold: float = 0.80

    def should_refine(
        self,
        fast_result: TranscriptionResult,
        *,
        duration_ms: int,
        is_wake: bool = False,
    ) -> bool:
        if fast_result.is_hallucination or not fast_result.text.strip():
            return False
        if self.mode == "always":
            return duration_ms >= self.min_refine_ms
        if is_wake and fast_result.confidence < 0.90:
            return True
        if fast_result.confidence < self.confidence_threshold:
            return True
        if _NUMBER_OR_MONEY_RE.search(fast_result.text):
            return True
        return False


class DualPassTranscriber:
    """Coordinates fast (immediate) and accurate (background refinement) STT backends."""

    def __init__(
        self,
        *,
        fast: STTBackend,
        accurate: STTBackend | None = None,
        policy: DualPassPolicy | None = None,
        dictionary: PolishHouseDictionary | None = None,
    ) -> None:
        self.fast = fast
        self.accurate = accurate
        self.policy = policy or DualPassPolicy()
        self.dictionary = dictionary or PolishHouseDictionary()

    def transcribe_fast(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult:
        res = self.fast.transcribe(pcm16, language=language)
        cleaned = self.dictionary.normalize(res.text)
        return TranscriptionResult(
            text=cleaned,
            model=res.model,
            confidence=res.confidence,
            latency_ms=res.latency_ms,
            is_hallucination=res.is_hallucination or is_hallucination(cleaned),
        )

    def transcribe_accurate(self, pcm16: bytes, *, language: str = "pl") -> TranscriptionResult | None:
        if self.accurate is None:
            return None
        res = self.accurate.transcribe(pcm16, language=language)
        cleaned = self.dictionary.normalize(res.text)
        return TranscriptionResult(
            text=cleaned,
            model=res.model,
            confidence=res.confidence,
            latency_ms=res.latency_ms,
            is_hallucination=res.is_hallucination or is_hallucination(cleaned),
        )

    def transcribe_accurate_batch(
        self,
        pcm_list: Sequence[bytes],
        *,
        language: str = "pl",
    ) -> list[TranscriptionResult | None]:
        if self.accurate is None:
            return [None for _ in pcm_list]
        batch_fn = getattr(self.accurate, "transcribe_batch", None)
        if callable(batch_fn) and len(pcm_list) > 1:
            raw_list = batch_fn(pcm_list, language=language)
            out: list[TranscriptionResult | None] = []
            for res in raw_list:
                cleaned = self.dictionary.normalize(res.text)
                out.append(
                    TranscriptionResult(
                        text=cleaned,
                        model=res.model,
                        confidence=res.confidence,
                        latency_ms=res.latency_ms,
                        is_hallucination=res.is_hallucination or is_hallucination(cleaned),
                    )
                )
            return out
        return [self.transcribe_accurate(pcm, language=language) for pcm in pcm_list]


# ---------------------------------------------------------------------------
# Global STT Model Catalog, Local Disk Discovery & Config Normalization
# ---------------------------------------------------------------------------

STT_MODELS_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "id": "parakeet-guarded",
        "label": "Parakeet TDT 0.6B v3 + Strażnik PL (zalecany Pass 1)",
        "engine": "hybrid",
        "supports_pass1": True,
        "supports_pass2": False,
        "wer_pl": "~7,3% FLEURS + asekuracja PL",
        "speed_hint": "~0,2–0,4 s / polecenie (CPU INT8)",
        "notes": "Zero halucynacji na ciszy, PL + wstawki EN, automatyczny fallback na Whisper-small PL gdy wykryje obcy język.",
    },
    {
        "id": "parakeet-tdt-0.6b-v3",
        "label": "NVIDIA Parakeet TDT 0.6B v3 (INT8, sherpa-onnx)",
        "engine": "sherpa-onnx",
        "supports_pass1": True,
        "supports_pass2": True,
        "wer_pl": "~7,3% FLEURS",
        "speed_hint": "~0,2–0,4 s (CPU INT8)",
        "notes": "25 języków UE (PL + EN w jednym modelu), interpunkcja, zero zmyśleń na ciszy/TV.",
    },
    {
        "id": "canary-1b-v2",
        "label": "NVIDIA Canary-1B-v2 (INT8, sherpa-onnx — zalecany Pass 2)",
        "engine": "sherpa-onnx",
        "supports_pass1": True,
        "supports_pass2": True,
        "wer_pl": "~6,6% FLEURS",
        "speed_hint": "~1,0–1,5 s (bez 30 s paddingu)",
        "notes": "Najwyższa lokalna jakość dla polskiego + świetny code-switching PL/EN.",
    },
    {
        "id": "tinyasr-pl-cs-sk",
        "label": "Telegram TinyASR (pl-cs-sk, INT4 AVX2, język='pl')",
        "engine": "tinyasr",
        "supports_pass1": True,
        "supports_pass2": True,
        "wer_pl": "7,0% FLEURS / 6,0% CV17",
        "speed_hint": "~0,05–0,25 s (INT4, ~45 MB RAM)",
        "notes": "Ultralekki model INT4 (38 MB na dysku, natywny Rust/SIMD AVX2) z twardą blokadą języka polskiego, interpunkcją i biasingiem nazw domowych.",
    },
    {
        "id": "small",
        "label": "Faster-Whisper small (INT8, blokada language='pl')",
        "engine": "faster-whisper",
        "supports_pass1": True,
        "supports_pass2": True,
        "wer_pl": "~11–14% FLEURS",
        "speed_hint": "~0,7–1,4 s (stałe okno 30 s)",
        "notes": "Wymuszony język polski (CTranslate2 INT8), dobry jako zapasowy strażnik.",
    },
    {
        "id": "large-v3-turbo",
        "label": "Faster-Whisper large-v3-turbo (INT8, blokada language='pl')",
        "engine": "faster-whisper",
        "supports_pass1": True,
        "supports_pass2": True,
        "wer_pl": "~8,9% FLEURS",
        "speed_hint": "~2,5–5,0 s (stałe okno 30 s)",
        "notes": "Duży model Whisper z twardą blokadą języka polskiego.",
    },
    {
        "id": "medium",
        "label": "Faster-Whisper medium (INT8, language='pl' — do pobrania)",
        "engine": "faster-whisper",
        "supports_pass1": True,
        "supports_pass2": True,
        "wer_pl": "~10% FLEURS",
        "speed_hint": "~2,0–3,5 s (stałe okno 30 s)",
        "notes": "Pośredni model Whisper (pobierany automatycznie z HF przy pierwszym użyciu).",
    },
    {
        "id": "none",
        "label": "Wyłączony (tylko 1-biegowe STT — najniższe zużycie CPU)",
        "engine": "none",
        "supports_pass1": False,
        "supports_pass2": True,
        "wer_pl": "—",
        "speed_hint": "0 ms",
        "notes": "Wyłącza drugie przejście korekty w tle.",
    },
)

VALID_STT_BACKENDS: tuple[str, ...] = ("hybrid", "sherpa-onnx", "faster-whisper", "tinyasr")
VALID_STT_PASS1_MODELS: tuple[str, ...] = (
    "parakeet-guarded",
    "parakeet-tdt-0.6b-v3",
    "canary-1b-v2",
    "tinyasr-pl-cs-sk",
    "small",
    "large-v3-turbo",
    "medium",
)
VALID_STT_PASS2_MODELS: tuple[str, ...] = (
    "canary-1b-v2",
    "tinyasr-pl-cs-sk",
    "large-v3-turbo",
    "parakeet-tdt-0.6b-v3",
    "small",
    "medium",
    "none",
)
VALID_STT_GUARD_MODES: tuple[str, ...] = ("guarded", "canary", "parakeet", "tinyasr", "whisper-small", "whisper-turbo")
VALID_STT_REFINE_MODES: tuple[str, ...] = ("always", "selective")


def _dir_size_mb(path: Path) -> float:
    if not path.is_dir():
        return 0.0
    total = 0
    seen_inodes: set[tuple[int, int]] = set()
    try:
        for f in path.rglob("*"):
            try:
                if not f.is_file():
                    continue
                st = f.stat()  # follow symlinks (HuggingFace cache links into shared blobs/)
                key = (st.st_dev, st.st_ino)
                if key in seen_inodes:
                    continue
                seen_inodes.add(key)
                total += st.st_size
            except OSError:
                continue
    except OSError:
        return 0.0
    return round(total / (1024 * 1024), 1)


def discover_stt_models(models_dir: str | Path = "/models/stt") -> list[dict[str, Any]]:
    """Inspect local `/models/stt` and return full catalog of supported STT models with install status & size."""
    root = Path(models_dir)
    parakeet_dir = root / "parakeet-tdt-0.6b-v3"
    parakeet_ok = parakeet_dir.is_dir() and all(
        (parakeet_dir / f).is_file() for f in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")
    )
    canary_dir = root / "canary-1b-v2"
    canary_ok = canary_dir.is_dir() and all(
        (canary_dir / f).is_file() for f in ("encoder.int8.onnx", "decoder.int8.onnx", "tokens.txt")
    )
    tinyasr_dir = root / "tinyasr-pl-cs-sk"
    tinyasr_ok = (
        tinyasr_dir.is_dir()
        and (tinyasr_dir / "pl-cs-sk.tzf").is_file()
        and (tinyasr_dir / "libtinyasr.so").is_file()
        and ((tinyasr_dir / "silero_vad.onnx").is_file() or (root / "silero_vad.onnx").is_file())
    )

    def _whisper_cache_dir(size_id: str) -> Path | None:
        patterns = {
            "small": ("models--Systran--faster-whisper-small", "small"),
            "medium": ("models--Systran--faster-whisper-medium", "medium"),
            "large-v3-turbo": (
                "models--mobiuslabsgmbh--faster-whisper-large-v3-turbo",
                "models--Systran--faster-whisper-large-v3-turbo",
                "large-v3-turbo",
            ),
        }.get(size_id, (size_id,))
        for pat in patterns:
            cand = root / pat
            if cand.is_dir():
                return cand
        return None

    small_dir = _whisper_cache_dir("small")
    turbo_dir = _whisper_cache_dir("large-v3-turbo")
    medium_dir = _whisper_cache_dir("medium")

    out: list[dict[str, Any]] = []
    for item in STT_MODELS_CATALOG:
        mid = item["id"]
        installed = False
        size_mb = 0.0
        if mid == "parakeet-guarded":
            installed = parakeet_ok
            size_mb = round(_dir_size_mb(parakeet_dir) + (_dir_size_mb(small_dir) if small_dir else 0.0), 1)
        elif mid == "parakeet-tdt-0.6b-v3":
            installed = parakeet_ok
            size_mb = _dir_size_mb(parakeet_dir)
        elif mid == "canary-1b-v2":
            installed = canary_ok
            size_mb = _dir_size_mb(canary_dir)
        elif mid == "tinyasr-pl-cs-sk":
            installed = tinyasr_ok
            size_mb = _dir_size_mb(tinyasr_dir)
        elif mid == "small":
            installed = small_dir is not None
            size_mb = _dir_size_mb(small_dir) if small_dir else 0.0
        elif mid == "large-v3-turbo":
            installed = turbo_dir is not None
            size_mb = _dir_size_mb(turbo_dir) if turbo_dir else 0.0
        elif mid == "medium":
            installed = medium_dir is not None
            size_mb = _dir_size_mb(medium_dir) if medium_dir else 0.0
        elif mid == "none":
            installed = True
            size_mb = 0.0
        out.append({**item, "installed": installed, "size_mb": size_mb})
    return out


def normalize_stt_config(raw: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Normalize Alfred's global dual-pass STT configuration with full backward compatibility."""
    src = dict(raw or {})
    backend = str(src.get("backend") or os.environ.get("ALFRED_STT_BACKEND") or "hybrid").strip().lower()
    if backend not in VALID_STT_BACKENDS:
        backend = "hybrid"

    raw_fast = str(src.get("fast_model") or os.environ.get("ALFRED_STT_FAST_MODEL") or "small").strip()
    raw_fast_low = raw_fast.lower()
    # Explicit pass1_model overrides backend+fast_model cleanly when saved from the new STT UI
    pass1_in = str(src.get("pass1_model") or "").strip().lower()
    if pass1_in in VALID_STT_PASS1_MODELS:
        pass1_model = pass1_in
        if pass1_model == "parakeet-guarded":
            backend = "hybrid"
            fast_model = "small"
        elif pass1_model in ("parakeet-tdt-0.6b-v3", "canary-1b-v2"):
            backend = "sherpa-onnx"
            fast_model = pass1_model
        elif pass1_model == "tinyasr-pl-cs-sk":
            backend = "tinyasr"
            fast_model = "tinyasr-pl-cs-sk"
        else:
            backend = "faster-whisper"
            fast_model = pass1_model
    else:
        if backend == "hybrid":
            if raw_fast_low in ("parakeet-tdt-0.6b-v3", "canary-1b-v2", "parakeet-guarded", "tinyasr-pl-cs-sk"):
                pass1_model = raw_fast_low
                fast_model = raw_fast_low
            else:
                pass1_model = "parakeet-guarded"
                fast_model = raw_fast or "small"
        elif backend == "sherpa-onnx":
            pass1_model = "canary-1b-v2" if raw_fast_low.startswith("canary") else "parakeet-tdt-0.6b-v3"
            fast_model = pass1_model
        elif backend == "tinyasr":
            pass1_model = "tinyasr-pl-cs-sk"
            fast_model = "tinyasr-pl-cs-sk"
        else:
            pass1_model = raw_fast_low if raw_fast_low in VALID_STT_PASS1_MODELS else "small"
            fast_model = pass1_model

    raw_acc = str(src.get("accurate_model") or src.get("pass2_model") or os.environ.get("ALFRED_STT_ACCURATE_MODEL") or "canary-1b-v2").strip().lower()
    if raw_acc in ("off", "disabled", "0", ""):
        raw_acc = "none"
    if raw_acc.startswith(("sherpa-onnx:", "tinyasr:")):
        raw_acc = raw_acc.split(":", 1)[1].strip()
    accurate_model = raw_acc if raw_acc in VALID_STT_PASS2_MODELS else "canary-1b-v2"

    refine_mode = str(src.get("refine_mode") or os.environ.get("ALFRED_STT_REFINE_MODE") or "always").strip().lower()
    if refine_mode not in VALID_STT_REFINE_MODES:
        refine_mode = "always"

    guard_mode = str(src.get("guard_mode") or os.environ.get("ALFRED_STT_GUARD_MODE") or "guarded").strip().lower()
    if guard_mode not in VALID_STT_GUARD_MODES:
        guard_mode = "guarded"

    def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
        try:
            return max(lo, min(hi, int(val)))
        except (TypeError, ValueError):
            return default

    fast_threads = _clamp_int(src.get("fast_threads") if "fast_threads" in src else os.environ.get("ALFRED_STT_FAST_THREADS"), 2, 1, 8)
    accurate_threads = _clamp_int(src.get("accurate_threads") if "accurate_threads" in src else os.environ.get("ALFRED_STT_ACCURATE_THREADS"), 4, 1, 8)
    accurate_beam = _clamp_int(src.get("accurate_beam") if "accurate_beam" in src else os.environ.get("ALFRED_STT_ACCURATE_BEAM"), 2, 1, 5)

    return {
        "backend": backend,
        "pass1_model": pass1_model,
        "fast_model": fast_model,
        "pass2_model": accurate_model,
        "accurate_model": accurate_model,
        "refine_mode": refine_mode,
        "guard_mode": guard_mode,
        "fast_threads": fast_threads,
        "accurate_threads": accurate_threads,
        "accurate_beam": accurate_beam,
        "fast_cpus": str(src.get("fast_cpus") or os.environ.get("ALFRED_STT_FAST_CPUS") or "").strip(),
        "accurate_cpus": str(src.get("accurate_cpus") or os.environ.get("ALFRED_STT_ACCURATE_CPUS") or "").strip(),
    }
