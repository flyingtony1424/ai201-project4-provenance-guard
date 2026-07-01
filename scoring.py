"""Confidence scoring and transparency labels — see planning.md Sections 2-3."""

BURSTINESS_WEIGHT = 0.35
LLM_WEIGHT = 0.65

LIKELY_AI_THRESHOLD = 0.70
LIKELY_HUMAN_THRESHOLD = 0.30

LABEL_TEXT = {
    "likely_ai": (
        "Likely AI-Generated (confidence: {pct}%). Both of our automated "
        "signals — writing-pattern regularity and a language-model review "
        "— indicate this text closely resembles AI-generated writing. "
        "This is an automated assessment, not a certainty. If you believe "
        "this is incorrect, you can appeal this result."
    ),
    "uncertain": (
        "Uncertain — Mixed Signals (confidence: {pct}%). Our signals "
        "disagree or fall in a middle range, and we cannot confidently "
        "classify this text as AI-generated or human-written. Treat this "
        "result as inconclusive."
    ),
    "likely_human": (
        "Likely Human-Written (confidence: {pct}%). Our automated signals "
        "found writing patterns consistent with human authorship — "
        "natural variation in sentence structure and no strong AI markers "
        "detected. This is an automated assessment and may still be wrong."
    ),
}

DEGRADED_SUFFIX = (
    " Note: our language-model signal was unavailable for this check, so "
    "this assessment relies on a single, weaker signal — treat it with "
    "extra caution."
)


def combine_scores(burstiness_score, llm_score):
    """Weighted combination of the two signals into a single 0-1 confidence.

    If llm_score is None (Groq call failed), falls back to burstiness_score
    alone per planning.md's degraded-signal behavior.
    """
    if llm_score is None:
        return max(0.0, min(1.0, burstiness_score))

    combined = BURSTINESS_WEIGHT * burstiness_score + LLM_WEIGHT * llm_score
    return max(0.0, min(1.0, combined))


def attribution_for_score(confidence):
    """Map a confidence score to one of the three tiers."""
    if confidence >= LIKELY_AI_THRESHOLD:
        return "likely_ai"
    if confidence < LIKELY_HUMAN_THRESHOLD:
        return "likely_human"
    return "uncertain"


def label_for_score(confidence, degraded=False, low_text_volume=False):
    """Return (attribution, label_text) for a given confidence score."""
    attribution = attribution_for_score(confidence)
    if low_text_volume:
        attribution = "uncertain"

    pct = round(confidence * 100)
    label_text = LABEL_TEXT[attribution].format(pct=pct)
    if degraded:
        label_text += DEGRADED_SUFFIX
    return attribution, label_text
