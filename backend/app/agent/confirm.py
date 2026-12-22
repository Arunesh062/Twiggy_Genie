"""Deterministic confirmation & rejection detectors enforced in code."""

from __future__ import annotations

import re

# Pure affirmative replies only. Anything with edits ("make it two"),
# swaps, conditions ("yes, but..."), questions, or extra items returns False.
_EXACT_CONFIRMATIONS = frozenset(
    {
        "y",
        "yes",
        "yes please",
        "yes confirm",
        "yes go ahead",
        "yes place it",
        "yes place the order",
        "yes order it",
        "yes proceed",
        "yep",
        "yeah",
        "yup",
        "sure",
        "ok",
        "okay",
        "confirm",
        "confirmed",
        "confirm order",
        "confirm the order",
        "go ahead",
        "place it",
        "place order",
        "place the order",
        "order it",
        "proceed",
        "do it",
        "haan",
        "haa",
        "han",
        "haan ji",
        "ha",
        "ji haan",
        "yes confirm high value",
        "yes i confirm",
        "i confirm",
    }
)

_EXACT_REJECTIONS = frozenset(
    {
        "n",
        "no",
        "nope",
        "nah",
        "cancel",
        "cancel it",
        "cancel order",
        "cancel the order",
        "stop",
        "wait",
        "never mind",
        "nevermind",
        "dont place",
        "dont order",
        "do not place",
        "do not order",
        "nahi",
    }
)

_PUNCT_RE = re.compile(r"[^\w\s?]+")
_SPACE_RE = re.compile(r"\s+")


def _normalize(text: str) -> str:
    # Reject questions explicitly (e.g. "yes?") by preserving '?' before stripping.
    cleaned = _PUNCT_RE.sub(" ", (text or "").strip().lower().replace("'", ""))
    return _SPACE_RE.sub(" ", cleaned).strip()


def is_explicit_confirmation(text: str) -> bool:
    """Return True only for an unambiguous affirmative confirmation with no edits."""
    norm = _normalize(text)
    if not norm or "?" in norm:
        return False
    return norm in _EXACT_CONFIRMATIONS


def is_explicit_rejection(text: str) -> bool:
    """Return True for a clear refusal/cancellation of a pending preview."""
    norm = _normalize(text)
    if not norm or "?" in norm:
        return False
    return norm in _EXACT_REJECTIONS


def looks_like_clarifying_question(text: str) -> bool:
    """Lightweight check used to track whether the assistant asked a question last turn."""
    stripped = (text or "").strip()
    return "?" in stripped and len(stripped) < 400
