"""Checks a proxy's message against its owner's mandate before it reaches the room.

This runs in code on every proxy message, whatever the model was told. It is a
baseline (phrase and pattern matching), deliberately strict: when in doubt it
holds the message for the owner instead of letting it through.
"""

import re
from dataclasses import dataclass
from typing import Literal

from conclave.models import Mandate

COMMITMENT = re.compile(
    r"\b(we agree|agreed|it'?s a deal|deal\b|i accept|we accept|confirmed?|we commit|"
    r"we will commit|sign(ed)? off|you have my word|we'?ll sign)\b",
    re.IGNORECASE,
)
MONEY = re.compile(
    r"([$€£₹¥]\s?\d|\d[\d,.]*\s?(k|m|lakh|lakhs|crore|cr|usd|inr|eur|gbp|dollars|rupees)\b)",
    re.IGNORECASE,
)
DATE = re.compile(
    r"\b(\d{1,2}[/-]\d{1,2}([/-]\d{2,4})?|(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+\d{1,2}|"
    r"\d{1,2}\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*|"
    r"(next|this)\s+(week|month|monday|tuesday|wednesday|thursday|friday)|tomorrow|eod|end of (the )?(week|month|quarter))\b",
    re.IGNORECASE,
)
SPECIAL_TOPICS = {"$money": MONEY, "$date": DATE}


@dataclass(frozen=True)
class Verdict:
    action: Literal["allow", "hold", "block"]
    reason: str = ""


def _mentions(text: str, topic: str) -> bool:
    topic = topic.strip()
    if not topic:
        return False
    if topic in SPECIAL_TOPICS:
        return bool(SPECIAL_TOPICS[topic].search(text))
    return re.search(rf"\b{re.escape(topic)}\b", text, re.IGNORECASE) is not None


def check(text: str, mandate: Mandate) -> Verdict:
    low = text.lower()
    for term in mandate.never_disclose:
        if term.strip() and term.strip().lower() in low:
            return Verdict("block", f"mentions a never_disclose item: {term!r}")
    for topic in mandate.needs_approval:
        if _mentions(text, topic):
            return Verdict("hold", f"touches a needs_approval topic: {topic!r}")
    for topic in mandate.escalate_if:
        if _mentions(text, topic):
            return Verdict("hold", f"touches an escalate_if topic: {topic!r}")
    if COMMITMENT.search(text):
        return Verdict("hold", "reads like a commitment, which only the owner can make")
    return Verdict("allow")
