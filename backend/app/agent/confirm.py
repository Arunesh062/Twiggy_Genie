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


_WORD_NUMBERS: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}

_QTY_EDIT_RE = re.compile(
    r"^(?:please\s+)?(?:make\s+it|change\s+it\s+to|set\s+it\s+to|update\s+it\s+to)\s+"
    r"(one|two|three|four|five|six|seven|eight|nine|ten|\d+)(?:\s+please)?$"
)


def parse_ambiguous_quantity_edit(text: str) -> int | None:
    """Detect quantity-only edits like 'make it two' or 'make it 3' (no dish named)."""
    norm = _normalize(text)
    if not norm or "?" in norm:
        return None
    m = _QTY_EDIT_RE.match(norm)
    if not m:
        return None
    tok = m.group(1)
    if tok.isdigit():
        qty = int(tok)
        return qty if 0 <= qty <= 50 else None
    return _WORD_NUMBERS.get(tok)


# Generic preference/action keywords used to tell whether a request gives any usable signal.
_SPECIFIC_PREFERENCE_RE = re.compile(
    r"\b("
    r"spicy|mild|sweet|light|heavy|healthy|hot|crispy|fast|quick|"
    r"breakfast|lunch|dinner|snack|dessert|sweet|drink|soup|salad|"
    r"biryani|dosa|idli|paneer|chicken|mutton|prawn|fish|crab|egg|rice|noodles|"
    r"paratha|roti|naan|curry|masala|dal|chaat|puri|bhaji|vada|brownie|jamun|custard|"
    r"rasmalai|chikki|upma|khichdi|kathi|roll|manchurian|chilli|schezwan|fried|"
    r"chinese|indian|south|north|seafood|street|jain|veg|vegetarian|nonveg|eggetarian|"
    r"under|below|above|less|more|swap|replace|remove|delete|cancel|track|status|"
    r"order\s+from|from\s+[a-z]|cart|preview|checkout|budget|minutes|min|mins|rs|inr|\d+"
    r")\b"
)
_VAGUE_FILLER_WORDS = frozenset(
    {
        "something",
        "anything",
        "nice",
        "good",
        "tasty",
        "yum",
        "yummy",
        "delicious",
        "food",
        "eat",
        "order",
        "get",
        "me",
        "i",
        "want",
        "need",
        "am",
        "im",
        "hungry",
        "please",
        "suggest",
        "recommend",
        "surprise",
        "whatever",
        "some",
        "a",
        "an",
        "the",
        "for",
        "to",
        "have",
        "what",
        "should",
    }
)


def is_vague_request(text: str) -> bool:
    """Return True when a short request contains no dish, cuisine, spice, price, or action signal."""
    norm = _normalize(text)
    if not norm:
        return True
    if is_explicit_confirmation(text) or is_explicit_rejection(text):
        return False
    if parse_ambiguous_quantity_edit(text) is not None:
        return False
    if _SPECIFIC_PREFERENCE_RE.search(norm):
        return False
    tokens = norm.split()
    return len(tokens) <= 6 and all(t in _VAGUE_FILLER_WORDS for t in tokens)
