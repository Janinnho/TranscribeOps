"""Parakeet phrase selection shared by NeMo and sherpa-onnx."""
from .base import InvalidTranscriptionRequest

# Different decoder scoring scales. The API exposes presets, never raw weights.
NEMO_ALPHA = {"low": 0.3, "medium": 0.6, "high": 1.0}
SHERPA_SCORE = {"low": 0.75, "medium": 1.5, "high": 2.25}


def resolve_boosting(form, supported):
    """Return a preset or None. Validate before queuing either kind of job."""
    enabled = form.get("word_boosting", "false").strip().lower()
    strength = form.get("boosting_strength", "medium").strip().lower()
    if enabled not in ("true", "false"):
        raise InvalidTranscriptionRequest("word_boosting must be true or false.")
    if strength not in NEMO_ALPHA:
        raise InvalidTranscriptionRequest("boosting_strength must be low, medium or high.")
    if enabled == "false":
        if "boosting_strength" in form:
            raise InvalidTranscriptionRequest("boosting_strength requires word_boosting=true.")
        return None
    if not supported:
        raise InvalidTranscriptionRequest("This model does not support word_boosting.")
    return strength


def boost_phrases(dictionary):
    """Only plain dictionary terms are decoder hints. Keep rules for postprocessing.

    Bound the size of the per-request graph. Skip decoder control syntax
    (sherpa separators/weights, special tokens and OmegaConf interpolation).
    All entries remain available to the original correction pass.
    """
    phrases = []
    remaining = 4096
    for source, target in dictionary:
        if target is not None or any(c in source for c in "/:#<>$\n\r\x00"):
            continue
        term = " ".join(source.split())
        if not any(c.isalnum() for c in term) or len(term) > min(100, remaining):
            continue
        phrases.append(term)
        remaining -= len(term)
        if len(phrases) == 200 or remaining == 0:
            break
    return phrases
