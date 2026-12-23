"""Query router backed by AdaptiveQueryClassifier (<0.5 ms, continuously trainable by Gemma)."""

from __future__ import annotations

from .classifier import AdaptiveQueryClassifier, RouteDecision, RouteTarget

_DEFAULT_CLASSIFIER = AdaptiveQueryClassifier()


def get_default_classifier() -> AdaptiveQueryClassifier:
    return _DEFAULT_CLASSIFIER


def classify_query(
    text: str,
    *,
    private_mode: bool = False,
    cloud_available: bool = True,
    classifier: AdaptiveQueryClassifier | None = None,
) -> RouteDecision:
    """Classify an incoming command/question in <0.5 ms using the adaptive local classifier."""
    clf = classifier or _DEFAULT_CLASSIFIER
    return clf.classify(text, private_mode=private_mode, cloud_available=cloud_available)


__all__ = ["AdaptiveQueryClassifier", "RouteDecision", "RouteTarget", "classify_query", "get_default_classifier"]
