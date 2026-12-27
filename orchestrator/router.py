"""Query router backed by AdaptiveQueryClassifier (<0.5 ms, continuously trainable by Gemma)."""

from __future__ import annotations

from typing import Sequence

from .classifier import (
    AdaptiveQueryClassifier,
    NeedsPastL2Detector,
    PastRecallDecision,
    RouteDecision,
    RouteTarget,
    agenda_horizon_days,
    has_explicit_chat_cue,
    is_daily_agenda_query,
    needs_chat_archive_lookup,
)

_DEFAULT_CLASSIFIER = AdaptiveQueryClassifier()
_DEFAULT_PAST_L2_DETECTOR = NeedsPastL2Detector()


def get_default_classifier() -> AdaptiveQueryClassifier:
    return _DEFAULT_CLASSIFIER


def set_default_classifier(clf: AdaptiveQueryClassifier) -> None:
    global _DEFAULT_CLASSIFIER
    _DEFAULT_CLASSIFIER = clf


def get_default_past_l2_detector() -> NeedsPastL2Detector:
    return _DEFAULT_PAST_L2_DETECTOR


def needs_past_l2(
    text: str,
    *,
    detector: NeedsPastL2Detector | None = None,
    query_embedding: Sequence[float] | None = None,
) -> PastRecallDecision:
    """Return whether `text` semantically asks about past conversations/threads (zero extra latency)."""
    det = detector or _DEFAULT_PAST_L2_DETECTOR
    return det.detect(text, query_embedding=query_embedding)


def classify_query(
    text: str,
    *,
    private_mode: bool = False,
    cloud_available: bool = True,
    classifier: AdaptiveQueryClassifier | None = None,
    query_embedding: Sequence[float] | None = None,
) -> RouteDecision:
    """Classify an incoming command/question in <0.5 ms using the hybrid semantic+lexical classifier."""
    clf = classifier or _DEFAULT_CLASSIFIER
    return clf.classify(
        text,
        private_mode=private_mode,
        cloud_available=cloud_available,
        query_embedding=query_embedding,
    )


__all__ = [
    "AdaptiveQueryClassifier",
    "NeedsPastL2Detector",
    "PastRecallDecision",
    "RouteDecision",
    "RouteTarget",
    "agenda_horizon_days",
    "classify_query",
    "get_default_classifier",
    "get_default_past_l2_detector",
    "has_explicit_chat_cue",
    "is_daily_agenda_query",
    "needs_chat_archive_lookup",
    "needs_past_l2",
]
